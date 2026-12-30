
import asyncio
import hashlib
import json
import re
import time
from . import audit, authz, bm25 as bm25_mod, citations, db, redaction
from . import notes as note_mod
from . import graph_context as gc
from .config import get_settings
from .providers import (llm_chat, rerank, ProviderError, estimate_tokens,
                        estimate_messages_tokens, context_window_tokens, context_budget_chars)
from .vectorstore import vector_search
from . import graph as kg

from . import prompts
from .prompts import get_prompt

SYSTEM_PROMPT = prompts.SYSTEM_PROMPT
WEB_SYSTEM_PROMPT = prompts.WEB_SYSTEM_PROMPT
NATURAL_SYSTEM_PROMPT = prompts.NATURAL_SYSTEM_PROMPT


async def rewrite_query(query: str, history: list):

    recent = [
        h for h in (history or [])
        if h.get("role") in ("user", "assistant") and (h.get("content") or "").strip()
    ]
    if not recent:
        return query, None
    lines = []
    for h in recent[-6:]:
        role = "用户" if h["role"] == "user" else "助手"
        lines.append(f"{role}：{h['content'][:300]}")
    try:
        text, usage = await llm_chat(
            [{
                "role": "user",
                "content": redaction.redact_for_prompt(
                    get_prompt("rewrite").format(history="\n".join(lines), query=query), web=True
                ),
            }],
            stream=False,
            temperature=0.0,
            max_tokens=200,
            return_usage=True,
        )
    except ProviderError:
        return query, None
    text = (text or "").strip().strip('"“”').strip()

    if not text or len(text) > 200 or text.count("\n") > 2:
        return query, usage
    return text, usage


_WEB_STOPWORDS = re.compile(
    r"(请问|帮我|一下|这篇文章|该文章|本文|这篇|这段|这个|那个|这些|那些|"
    r"是什么|是哪个|是哪些|为什么|怎么样|怎么|如何|是否|是|的|了|吗|呢|吧|啊|呀|"
    r"与|和|及|或|在|有|我|你|他|她|它|们|"
    r"[？?！!，,。.、；;：:\"“”《》()（）\s]+)"
)


def _query_context(chunks, limit: int = 2, chars: int = 400) -> str:

    parts = []
    for c in chunks or []:
        if c.get("source") == "web":
            continue
        text = (c.get("text") or "").strip()
        if text:
            parts.append(text[:chars])
        if len(parts) >= limit:
            break
    return "\n".join(parts)


def _history_context(history, limit: int = 4, chars: int = 240) -> str:

    lines = []
    for h in (history or [])[-limit:]:
        if not isinstance(h, dict) or h.get("role") not in ("user", "assistant"):
            continue
        c = (h.get("content") or "").strip()
        if not c:
            continue
        who = "用户" if h["role"] == "user" else "助手"
        lines.append(f"{who}：{c[:chars]}")
    return "\n".join(lines)


def _clean_search_query(text: str) -> str:

    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    line = line.strip().strip('"“”『』「」`').strip()
    line = re.sub(r"^(搜索查询|查询|关键词)[:：]\s*", "", line)
    line = re.sub(r"\s+", " ", line).strip()
    if not line or len(line) > 80:
        return ""
    if any(w in line for w in ("抱歉", "无法", "不能", "作为AI")):
        return ""
    return line


def _fallback_web_query(question: str, chunks, history=None) -> str:

    q = _WEB_STOPWORDS.sub(" ", question or "")
    q = re.sub(r"\s+", " ", q).strip() or (question or "").strip()
    title = ""
    if re.search(r"(这篇文章|该文章|本文|这篇|这段|它|上面|刚才)", question or ""):
        for line in _query_context(chunks, limit=1, chars=300).splitlines():
            s = line.strip()
            if (2 <= len(s) <= 20 and not re.search(r"[，。！？!?：:；;]", s)
                    and "引用" not in s and "思考" not in s):
                title = s
                break
        if not title:
            for h in reversed(history or []):
                if not isinstance(h, dict) or h.get("role") != "user":
                    continue
                prev = _WEB_STOPWORDS.sub(" ", (h.get("content") or "")).strip()
                if prev:
                    title = " ".join(prev.split()[:6])[:30]
                    break
    if title and title not in q:
        q = f"{title} {q}".strip()
    return (q or (question or "").strip())[:80]


async def build_web_query(query: str, chunks, history=None) -> tuple:

    ctx = _query_context(chunks)
    hist = _history_context(history)
    if not ctx and not hist:
        return _fallback_web_query(query, chunks, history), None
    prompt = redaction.redact_for_prompt(
        get_prompt("web_query").format(
            query=query,
            context=ctx or "（无本地检索资料）",
            history=hist or "（无历史对话）",
        ), web=True,
    )
    try:
        text, usage = await asyncio.wait_for(
            llm_chat(
                [{"role": "user", "content": prompt}],
                stream=False,
                temperature=0.0,
                max_tokens=200,
                return_usage=True,
            ),
            timeout=15,
        )
    except (ProviderError, asyncio.TimeoutError):
        return _fallback_web_query(query, chunks, history), None
    return (_clean_search_query(text) or _fallback_web_query(query, chunks, history)), usage


def _rrf_merge(result_lists, k=60, weights=None):

    scores = {}
    meta = {}
    ws = list(weights) if weights else [1.0] * len(result_lists)
    for wi, results in enumerate(zip(result_lists, ws)):
        items, w = results
        for rank, item in enumerate(items):
            cid = item.get("chunk_id")
            if cid is None:
                continue
            scores[cid] = scores.get(cid, 0.0) + float(w) / (k + rank + 1)
            if cid not in meta:
                meta[cid] = item
    merged = sorted(scores.items(), key=lambda x: -x[1])
    out = []
    for cid, sc in merged:
        item = dict(meta[cid])
        item["score"] = sc
        out.append(item)
    return out


def _log_retrieval(query: str, mode: str, scope, chunks: list, *,
                   rerank_docs=None, latency_ms: int = 0, rerank_failed: bool = False):
    """每次检索落 retrieval_logs，不保存查询原文（仅 sha256 前缀）。"""
    try:
        p = authz.current_principal()
        ids = sorted(scope.kb_ids) if scope is not None else []
        kb_id = ids[0] if len(ids) == 1 else None
        query_hash = hashlib.sha256((query or "").encode("utf-8")).hexdigest()[:24]
        top = list(chunks or [])[:5]
        with db.write_lock:
            conn = db.get_conn()
            conn.execute(
                "INSERT INTO retrieval_logs(ts,user_id,kb_id,mode,query_hash,top_docs,"
                "top_scores,rerank_docs,latency_ms,trace_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (time.time(), p.user_id if p else None, kb_id, mode, query_hash,
                 json.dumps([c.get("doc_id") for c in top]),
                 json.dumps([round(float(c.get("score", 0) or 0), 4) for c in top]),
                 json.dumps(rerank_docs or []),
                 max(0, int(latency_ms)), audit.get_trace_id() or audit.ensure_trace_id()),
            )
            conn.commit()
    except Exception:
        pass


def _add_usage(dst: dict, src: dict | None):

    if not src:
        return
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        dst[k] = dst.get(k, 0) + int(src.get(k) or 0)
    if src.get("estimated"):
        dst["estimated"] = True


def _new_usage() -> dict:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}


def _effective_top_k(base: int, window: int) -> int:

    base = max(1, int(base or 1))
    if window <= 0:
        return base
    return int(min(max(base, base + min(24, window // 32000)), 40))


async def retrieve(query: str, mode_override: str = None, kb_id: int = None,
                   web: bool = False, history: list = None, scope=None):

    t0 = time.perf_counter()
    s = authz.narrow_scope(scope, kb_id)
    cfg = get_settings()
    from . import policy
    policy.egress_check(policy.max_sensitivity_for_scope(s), web=bool(web), cfg=cfg)
    rcfg = cfg.get("retrieval", {})
    mode = mode_override or rcfg.get("mode", "hybrid")
    top_k = int(rcfg.get("top_k", 6))
    hops = int(rcfg.get("graph_hops", 2))
    if rcfg.get("use_native_context", True):

        top_k = _effective_top_k(top_k, context_window_tokens(cfg.get("llm") or {}))

    bm25_on = bool(rcfg.get("bm25_enabled", True)) and not bm25_mod.degraded()
    cand_k = max(1, int(rcfg.get("candidate_k", 15)))
    bm25_k = max(1, int(rcfg.get("bm25_k", 20)))
    rr = cfg.get("rerank", {})
    rr_cand_k = max(1, int(rr.get("candidate_k", 20)))
    w = dict(rcfg.get("rrf_weights") or {})
    w_vec, w_bm, w_graph = float(w.get("vector", 1.0)), float(w.get("bm25", 1.0)), float(w.get("graph", 1.0))
    fetch_k = max(top_k * 3, cand_k, rr_cand_k) if bm25_on else top_k

    graph_ctx = {"triples": [], "entities": [], "narrative": "", "notes": "", "paths": []}
    web_ctx = {"enabled": bool(web), "count": 0, "error": "", "query": ""}
    aux = _new_usage()
    if mode == "natural" and not web:
        return [], graph_ctx, aux, web_ctx
    if mode == "natural":
        mode = "web"
    if mode == "web":
        chunks = []
    elif mode == "bm25":
        chunks = await asyncio.to_thread(bm25_mod.bm25_search, query, top_k, s)
    elif mode == "vector":
        vec_hits, _, u = await vector_search(query, top_k=top_k, scope=s)
        _add_usage(aux, u)
        chunks = vec_hits
    elif mode == "graph":
        g = await kg.graph_search(query, hops=hops, top_k=top_k, scope=s)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": await asyncio.to_thread(
                gc.render_subgraph_brief, g.get("edges") or [], g.get("node_ids") or [], scope=s
            ),
            "paths": [], "notes": "",
        }
        chunks = g["chunks"]
    elif mode == "graph_read":

        vec_hits, _, u = await vector_search(query, top_k=fetch_k, scope=s)
        _add_usage(aux, u)
        if bm25_on and rcfg.get("graph_read_use_bm25", True):
            bm_hits = await asyncio.to_thread(bm25_mod.bm25_search, query, bm25_k, s)
            vec_hits = _rrf_merge([vec_hits, bm_hits], weights=[w_vec, w_bm])[:fetch_k]
        g = await gc.read_graph(query, hops=hops, max_chunks=top_k + 2, scope=s)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": g.get("narrative") or "",
            "paths": g.get("paths") or [], "notes": "",
        }
        chunks = _rrf_merge([vec_hits, g.get("chunks") or []], weights=[1.0, w_graph])[: top_k + 2]
    elif mode == "insights":
        g = await kg.graph_insights(query, hops=hops, top_k=top_k, scope=s)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": "", "paths": [], "notes": "",
        }
        chunks = g["chunks"]
    else:
        vec_hits, _, u = await vector_search(query, top_k=fetch_k, scope=s)
        _add_usage(aux, u)
        g = await kg.graph_search(query, hops=hops, top_k=fetch_k, scope=s)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": await asyncio.to_thread(
                gc.render_subgraph_brief, g.get("edges") or [], g.get("node_ids") or [], scope=s
            ),
            "paths": [], "notes": "",
        }
        lists, weights = [vec_hits, g["chunks"]], [w_vec, w_graph]
        if bm25_on:
            lists.append(await asyncio.to_thread(bm25_mod.bm25_search, query, bm25_k, s))
            weights.append(w_bm)
        chunks = _rrf_merge(lists, weights=weights)[:max(cand_k, rr_cand_k) if bm25_on else top_k + 3]


    if cfg.get("graph", {}).get("completion") and mode in ("graph", "graph_read", "hybrid", "insights"):
        inferred, u = await kg.complete_subgraph(query, graph_ctx["triples"])
        _add_usage(aux, u)
        if inferred:
            graph_ctx["triples"] = graph_ctx["triples"] + inferred


    votes = await asyncio.to_thread(db.chunk_vote_scores)
    if votes:
        for c in chunks:
            v = votes.get(c.get("chunk_id"))
            if v:
                c["score"] = float(c.get("score", 0.0)) + 0.5 * v
        chunks.sort(key=lambda x: -float(x.get("score", 0.0)))

    rerank_failed = False
    rerank_docs = None
    if rr.get("enabled") and rr.get("model") and len(chunks) > 1:
        pool = chunks[:rr_cand_k]
        try:
            ranked = await rerank(query, [c["text"] for c in pool], top_k=max(top_k, len(pool)))
            if ranked:
                by_idx = {i: sc for i, sc in ranked}
                enriched = []
                for i, c in enumerate(pool):
                    c2 = dict(c)
                    c2["rerank_score"] = by_idx.get(i, -1e9)
                    enriched.append(c2)
                enriched.sort(key=lambda x: -x["rerank_score"])
                chunks = enriched[:top_k]
                rerank_docs = [c.get("doc_id") for c in chunks[:3]]
            else:
                chunks = pool[:top_k]
        except ProviderError as e:
            rerank_failed = True
            audit.audit_event("rerank.failed", decision="allow", result="error",
                              error=str(e)[:300], tool="rag.retrieve", params={"mode": mode})
            chunks = pool[:top_k]
    else:
        chunks = chunks[:top_k]

    _log_retrieval(query, mode, s, chunks, rerank_docs=rerank_docs,
                   latency_ms=round((time.perf_counter() - t0) * 1000),
                   rerank_failed=rerank_failed)




    if web:
        from . import websearch
        web_query, wq_usage = await build_web_query(query, chunks, history)
        _add_usage(aux, wq_usage)
        web_query = redaction.redact_for_prompt(web_query, web=True)
        web_ctx["query"] = web_query
        try:
            got = await asyncio.wait_for(
                websearch.search_and_fetch(web_query, limit=5, pages=3, max_chars=1500),
                timeout=25,
            )
            web_chunks = got.get("chunks") or []
            chunks = chunks + web_chunks
            web_ctx["count"] = len(web_chunks)
        except Exception as e:
            web_ctx["error"] = (str(e).strip() or type(e).__name__)[:200]



    if mode != "web":
        graph_ctx["notes"] = await asyncio.to_thread(
            note_mod.context_for_chunks, chunks, scope=s
        )
    if redaction.enabled():
        policies = [redaction.policy_for_kb(k) for k in (s.kb_ids or [])]
        chunks = redaction.redact_chunks(chunks, policies)
        graph_ctx = redaction.redact_graph_ctx(graph_ctx, policies)
        if web_ctx.get("error"):
            web_ctx["error"] = redaction.redact_for_prompt(web_ctx["error"], web=True)
    return chunks, graph_ctx, aux, web_ctx


def build_context(chunks, graph_ctx, max_chars=6000, *, return_used=False):

    parts = []
    narrative = (graph_ctx or {}).get("narrative") or ""
    used_chars = 0
    if narrative:
        n = narrative[:1800]
        parts.append(n)
        used_chars += len(n)

    used = []
    web_count = sum(1 for c in (chunks or []) if c.get("source") == "web")
    reserve = min(max_chars // 2, web_count * 1600)
    number = 0
    for i, c in enumerate(chunks or [], 1):
        is_web = c.get("source") == "web"
        text = (c.get("text") or "")[:1500 if is_web else 1200]
        if is_web and c.get("url"):
            text = f"（网页来源：{c['url']}）\n{text}"
        if is_web:
            reserve = max(0, reserve - 1600)
            avail = max_chars - used_chars
        else:
            avail = max_chars - used_chars - reserve
        if avail <= 0:
            if is_web:
                break
            if not return_used:
                parts.append(f"[{i}] （该段因上下文篇幅限制未纳入）")
            continue
        sent_text = text[:avail]
        if not sent_text:
            continue
        number += 1
        parts.append(f"[{number}] {sent_text}")
        used_chars += len(f"[{number}] {sent_text}")
        if return_used:
            used.append({"n": number, "chunk": c, "sent_text": sent_text})
    ctx = "\n\n".join(parts)
    if (graph_ctx or {}).get("triples"):
        trip = "\n".join(f"- {t}" for t in graph_ctx["triples"][:40])
        header = "【知识图谱提示（仅作线索，结论须另标原文编号）】" if return_used \
            else "【知识图谱三元组（文档中抽取的事实）】"
        ctx += f"\n\n{header}\n{trip}"
    if (graph_ctx or {}).get("notes"):
        ctx += "\n\n" + graph_ctx["notes"][:2000]
    return (ctx, used) if return_used else ctx


def _quote_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _ref_doc_names(chunks) -> dict:
    conn = db.get_conn()
    doc_ids = set()
    for c in chunks:
        v = c.get("doc_id")
        if c.get("source") != "web" and v is not None:
            try:
                doc_ids.add(int(v))
            except (TypeError, ValueError):
                pass
    names = {}
    if doc_ids:
        for part in db.in_batches(sorted(doc_ids)):
            marks = ",".join("?" * len(part))
            for r in conn.execute(
                f"SELECT id, filename FROM documents WHERE id IN ({marks})", tuple(part)
            ).fetchall():
                names[r["id"]] = r["filename"]
    return names


def refs_payload(chunks_or_used, graph_ctx=None, *, from_used: bool = False):
    """from_used=True 时严格按 used 契约生成，text 与模型所见逐字一致。"""
    conn = db.get_conn()
    if from_used:
        used = chunks_or_used or []
        names = _ref_doc_names([u["chunk"] for u in used])
        refs = []
        for u in used:
            c = u["chunk"]
            sent_text = u["sent_text"]
            doc_id = c.get("doc_id")
            key = None
            if doc_id is not None:
                try:
                    key = int(doc_id)
                except (TypeError, ValueError):
                    pass
            if c.get("source") == "web":
                doc = c.get("title") or c.get("url") or "网页"
            elif key is not None:
                doc = names.get(key, f"文档#{doc_id}")
            else:
                doc = "图谱洞察"
            cid = c.get("chunk_id")
            row = None
            if cid is not None and c.get("source") != "web":
                row = conn.execute(
                    "SELECT char_start,char_end,page_no FROM chunks WHERE id=?", (cid,)
                ).fetchone()
            refs.append({
                "n": u["n"],
                "doc": doc,
                "doc_id": key,
                "score": round(float(c.get("score", 0)), 4),
                "text": sent_text,
                "quote_sha256": _quote_hash(sent_text),
                "char_start": row["char_start"] if row and row["char_start"] >= 0 else -1,
                "char_end": row["char_end"] if row and row["char_end"] >= 0 else -1,
                "page_no": row["page_no"] if row else None,
                "chunk_id": cid,
                "url": c.get("url"),
                "source": c.get("source"),
            })
        return refs

    # 兼容旧调用（retrieve-preview / 旧单测）
    chunks = chunks_or_used or []
    names = _ref_doc_names(chunks)
    refs = []
    for i, c in enumerate(chunks, 1):
        doc_id = c.get("doc_id")
        key = None
        if doc_id is not None:
            try:
                key = int(doc_id)
            except (TypeError, ValueError):
                pass
        if c.get("source") == "web":
            doc = c.get("title") or c.get("url") or "网页"
        elif key is not None:
            doc = names.get(key, f"文档#{doc_id}")
        else:
            doc = "图谱洞察"
        text = c["text"][:600]
        cid = c.get("chunk_id")
        row = None
        if cid is not None and c.get("source") != "web":
            row = conn.execute(
                "SELECT char_start,char_end,page_no FROM chunks WHERE id=?", (cid,)
            ).fetchone()
        refs.append({
            "n": i,
            "doc": doc,
            "doc_id": key,
            "score": round(float(c.get("score", 0)), 4),
            "text": text,
            "quote_sha256": _quote_hash(text),
            "char_start": row["char_start"] if row and row["char_start"] >= 0 else -1,
            "char_end": row["char_end"] if row and row["char_end"] >= 0 else -1,
            "page_no": row["page_no"] if row else None,
            "chunk_id": cid,
            "url": c.get("url"),
            "source": c.get("source"),
        })
    return refs


def _refs_and_context(chunks, graph_ctx, max_chars, *, from_used: bool = False):
    if from_used:
        ctx, used = build_context(chunks, graph_ctx, max_chars=max_chars, return_used=True)
        return refs_payload(used, from_used=True), ctx, used
    return refs_payload(chunks, graph_ctx), build_context(chunks, graph_ctx, max_chars=max_chars), None


def _compose_stats(model_name: str, messages, answer_text: str, usage: dict | None,
                   t0: float, ttft_ms) -> dict:

    if usage:
        p = int(usage.get("prompt_tokens") or 0)
        c = int(usage.get("completion_tokens") or 0)
        rt = int(usage.get("reasoning_tokens") or 0)
        est = bool(usage.get("estimated"))
    else:
        p, c, est = estimate_messages_tokens(messages), estimate_tokens(answer_text), True
        rt = 0
    now = time.perf_counter()
    latency_ms = round((now - t0) * 1000)
    gen_ms = None if ttft_ms is None else max(1, latency_ms - ttft_ms)
    tps = None
    if gen_ms and c > 0:




        body = c - rt if 0 < rt < c else estimate_tokens(answer_text)
        if body > 0:
            tps = round(body / (gen_ms / 1000), 1)
    return {
        "model": model_name,
        "prompt_tokens": p,
        "completion_tokens": c,
        "reasoning_tokens": rt,
        "total_tokens": p + c,
        "estimated": est,
        "ttft_ms": ttft_ms,
        "gen_ms": gen_ms,
        "latency_ms": latency_ms,
        "tps": tps,
    }


def _clean_answer(answer: str, report: dict, valid_nums: set) -> str:
    """移除未引用与未通过的句子，仅保留有效引用的事实句。"""
    bad = set(report.get("uncited_sentences") or [])
    bad.update(u["sentence"] for u in (report.get("unsupported") or []))
    out = []
    for c in citations.split_claims(answer):
        if c.exempt or not c.cites or any(n not in valid_nums for n in c.cites):
            continue
        if c.sentence in bad:
            continue
        out.append(c.sentence)
    return "\n".join(out).strip()


def _extractive_fallback(used: list[dict]) -> str:
    if not used:
        return "（没有可用原文片段）"
    parts = [f"[{u['n']}] {u['sent_text'][:400]}。" for u in used[:3]]
    return "根据资料：" + " ".join(parts) + "（以上为原文摘录，未生成推断内容）"


async def answer_stream_events(query: str, history: list, mode_override: str = None,
                              kb_id: int = None, web: bool = False, reasoning: str = None,
                              scope=None):

    from . import authz, policy
    s = authz.narrow_scope(scope, kb_id)
    cfg = get_settings()
    try:
        policy.egress_check(policy.max_sensitivity_for_scope(s), web=bool(web), cfg=cfg)
    except policy.EgressBlocked as e:
        yield {"event": "error", "data": {"message": str(e)}}
        yield {"event": "done", "data": {}}
        return
    mode = mode_override or cfg.get("retrieval", {}).get("mode", "hybrid")
    model_name = (cfg.get("llm") or {}).get("model") or "?"
    window = context_window_tokens(cfg.get("llm") or {})
    t_total0 = time.perf_counter()



    if mode == "natural" and not web:
        yield {
            "event": "meta",
            "data": {
                "mode": mode,
                "refs": [],
                "graph_entities": [],
                "graph_triples": [],
                "graph_narrative": "",
                "graph_paths": [],
                "notes": "",
                "search_query": None,
                "citation_contract": 2,
                "citation_mode": "none",
            },
        }
        messages = [{"role": "system", "content": get_prompt("natural")}]
        for h in history[-6:]:
            messages.append({"role": h["role"], "content": h["content"]})
        messages.append({"role": "user", "content": query})
        t0 = time.perf_counter()
        ttft_ms, usage, full = None, None, []
        try:
            stream = await llm_chat(messages, stream=True, temperature=0.3, reasoning=reasoning)
            async for piece, u in stream:

                if ttft_ms is None and piece:
                    ttft_ms = round((time.perf_counter() - t0) * 1000)
                if u:
                    usage = u
                full.append(piece)
                yield {"event": "delta", "data": {"text": piece}}
        except ProviderError as e:
            yield {"event": "error", "data": {"message": f"LLM 调用失败：{e}"}}
            return
        stats = _compose_stats(model_name, messages, "".join(full), usage, t0, ttft_ms)
        stats["context_window"] = window
        yield {"event": "stats", "data": stats}
        yield {"event": "done", "data": {}}
        return


    effective_mode = "web" if mode == "natural" else mode


    aux = _new_usage()
    search_query, rw_usage = await rewrite_query(query, history)
    _add_usage(aux, rw_usage)
    try:
        chunks, graph_ctx, ret_usage, web_ctx = await retrieve(
            search_query, mode_override=effective_mode, scope=s, web=web,
            history=history,
        )
        _add_usage(aux, ret_usage)
    except ProviderError as e:
        yield {"event": "error", "data": {"message": f"检索失败：{e}"}}
        return



    max_ctx = context_budget_chars(cfg, web=any(c.get("source") == "web" for c in chunks))
    refs, ctx, used = await asyncio.to_thread(
        _refs_and_context, chunks, graph_ctx, max_ctx, from_used=True
    )
    cite_cfg = cfg.get("citations", {}) or {}
    citation_mode = str(cite_cfg.get("mode") or "warn").lower()
    if citation_mode not in ("off", "warn", "enforce", "strict_stream"):
        citation_mode = "warn"
    min_support = float(cite_cfg.get("min_lexical_support") or citations.LEXICAL_THRESHOLD)
    judge = citations.llm_judge if cite_cfg.get("judge") == "llm" else None
    meta = {
        "mode": effective_mode,
        "refs": refs,
        "graph_entities": graph_ctx.get("entities", []),
        "graph_triples": graph_ctx.get("triples", [])[:20],
        "graph_narrative": (graph_ctx.get("narrative") or "")[:1600],
        "graph_paths": [p.get("text") for p in (graph_ctx.get("paths") or [])][:6],
        "notes": (graph_ctx.get("notes") or "")[:1200],
        "search_query": (redaction.redact_for_prompt(search_query, web=True)
                         if search_query and search_query != query else None),
        "web": web_ctx,
        "citation_contract": 2,
        "citation_mode": citation_mode,
    }

    # 拒答闸门：最高相关分低于阈值且无图谱证据时不调用生成模型
    abstain_min = (cfg.get("retrieval", {}) or {}).get("abstain_min_score")
    if abstain_min is not None and chunks and effective_mode != "web":
        max_score = max(float(c.get("score", 0) or 0) for c in chunks)
        if max_score < float(abstain_min) and not graph_ctx.get("triples") and not graph_ctx.get("narrative"):
            msg = "知识库中暂无与该问题相关的信息。请先上传文档，或尝试更换检索模式 / 关键词。"
            meta["abstained"] = True
            meta["abstain_reason"] = "low_relevance"
            yield {"event": "meta", "data": meta}
            yield {"event": "delta", "data": {"text": msg}}
            audit.audit_event("citation.abstain", decision="allow", result="ok",
                              tool="rag.answer", params={"reason": "low_relevance",
                                                         "threshold": float(abstain_min),
                                                         "max_score": round(max_score, 4),
                                                         "chunks": len(chunks)})
            yield {"event": "stats", "data": {
                "model": model_name, "prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "aux_tokens": aux["total_tokens"],
                "context_window": window,
                "estimated": aux["estimated"], "ttft_ms": None, "gen_ms": None,
                "tps": None, "latency_ms": round((time.perf_counter() - t_total0) * 1000),
            }}
            yield {"event": "done", "data": {}}
            return

    yield {"event": "meta", "data": meta}

    if not chunks and not graph_ctx.get("triples") and not graph_ctx.get("narrative"):
        if web:
            msg = "知识库与联网搜索均未获取到有效结果"
            if web_ctx.get("error"):
                msg += f"（{web_ctx['error']}）"
            msg += "。请更换关键词，或关闭联网搜索后重试。"
        else:
            msg = "知识库中暂无与该问题相关的信息。请先上传文档，或尝试更换检索模式 / 关键词。"
        yield {"event": "delta", "data": {"text": msg}}

        yield {"event": "stats", "data": {
            "model": model_name, "prompt_tokens": 0, "completion_tokens": 0,
            "total_tokens": 0, "aux_tokens": aux["total_tokens"],
            "context_window": window,
            "estimated": aux["estimated"], "ttft_ms": None, "gen_ms": None,
            "tps": None, "latency_ms": round((time.perf_counter() - t_total0) * 1000),
        }}
        yield {"event": "done", "data": {}}
        return

    system_prompt = get_prompt("web") if effective_mode == "web" else get_prompt("system")
    messages = [{"role": "system", "content": system_prompt}]
    for h in history[-6:]:
        messages.append({
            "role": h["role"],
            "content": redaction.redact_for_prompt(h["content"], web=True),
        })

    hint = ""
    if search_query and search_query != query:
        hint += f"【当前问题的独立表述（已按对话历史消解指代）】\n{search_query}\n\n"
    if web_ctx.get("query"):
        hint += f"【本次联网检索式】\n{web_ctx['query']}\n\n"
    hint = redaction.redact_for_prompt(hint, web=True)
    safe_query = redaction.redact_for_prompt(query, web=True)
    messages.append({
        "role": "user",
        "content": f"{hint}【参考资料】\n{ctx}\n\n【用户问题】\n{safe_query}",
    })

    t0 = time.perf_counter()
    ttft_ms, usage, full = None, None, []
    strict = citation_mode == "strict_stream"
    try:
        stream = await llm_chat(messages, stream=True, temperature=0.3, reasoning=reasoning)
        async for piece, u in stream:

            if ttft_ms is None and piece:
                ttft_ms = round((time.perf_counter() - t0) * 1000)
            if u:
                usage = u
            full.append(piece)
            if not strict and piece:
                yield {"event": "delta", "data": {"text": piece}}
    except ProviderError as e:
        if full:
            yield {"event": "error", "data": {"message": f"生成中断：{e}"}}
        else:
            yield {"event": "error", "data": {"message": f"LLM 调用失败：{e}"}}
        return

    final_text = "".join(full)
    if not final_text.strip():
        final_text = "（未收到回答正文：模型流式响应为空。可在「模型设置」调大生成上限与续写轮数，或调小引用条数后重试。）"
        yield {"event": "delta", "data": {"text": final_text}}

    report = None
    if citation_mode != "off" and refs:
        report = await citations.verify(
            final_text, refs, judge=judge,
            min_lexical_support=min_support, mode=citation_mode,
        )
        if citation_mode in ("enforce", "strict_stream") and not report["passed"]:
            valid_nums = {int(r["n"]) for r in refs}
            cleaned = _clean_answer(final_text, report, valid_nums)
            if cleaned and citations._CITE_RE.search(cleaned):
                final_text = cleaned
            else:
                final_text = _extractive_fallback(used)
            report = await citations.verify(
                final_text, refs, judge=None,
                min_lexical_support=min_support, mode=citation_mode,
            )
            report["replaced"] = True
        if strict:
            yield {"event": "citation_report", "data": report}
            for c in citations.split_claims(final_text):
                yield {"event": "delta", "data": {"text": c.sentence}}
        else:
            if citation_mode == "enforce" and report.get("replaced"):
                yield {"event": "citation_report", "data": report}
                yield {"event": "replace", "data": {"text": final_text}}
            elif citation_mode != "off":
                yield {"event": "citation_report", "data": report}
    elif strict:
        for c in citations.split_claims(final_text):
            yield {"event": "delta", "data": {"text": c.sentence}}

    stats = _compose_stats(model_name, messages, final_text, usage, t0, ttft_ms)
    stats["aux_tokens"] = aux["total_tokens"]
    stats["context_window"] = window
    if aux["estimated"]:
        stats["estimated"] = True
    yield {"event": "stats", "data": stats}
    yield {"event": "done", "data": {}}
