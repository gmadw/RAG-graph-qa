"""RAG 编排：检索（向量/图谱/图谱解读/混合/联网）→ 重排 → 带引用的流式生成。"""
import asyncio
import json
import re
import time
from . import db
from . import notes as note_mod
from . import graph_context as gc
from .config import get_settings
from .providers import (llm_chat, rerank, ProviderError, estimate_tokens,
                        estimate_messages_tokens, context_window_tokens, context_budget_chars)
from .vectorstore import vector_search
from . import graph as kg

SYSTEM_PROMPT = """你是「知识库问答助手」：先读懂【参考资料】在讲什么，再回答用户真正想问的问题，
而不是逐字摘抄原文。

【理解优先】
1. 结合对话历史判断提问意图（问事实 / 求解释 / 做归纳 / 比较异同 / 追问隐含结论），
   遇到指代先还原所指对象。
2. 答案往往不在任何一条原句里：归纳主旨、提炼主张、解释概念、串联多段、
   比较说法、推断言外之意都应当作答，不要因没有字面命中就回答「暂无相关信息」。

【证据与推理】
3. 事实性判断必须有资料依据，句末用 [编号] 标注；资料里没有的人名、数字、
   时间、因果与实体关系一律不编造。
4. 区分三类结论：原文直述 → 直接标注 [编号]；由多条资料推出 → 写明推理链与依据
   （如「资料 2 与 5 结合可推知…」）并标注 [2][5]；通用常识、术语解释 →
   注明是解释性说明，不冒充文档事实。
5. 「知识图谱解读」可沿实体档案与多跳路径推理，区分直述与推断、不编造图中不存在的边；
   「反向链接」用于说明知识点的网络位置；带网址的联网结果注意时效性，
   与本地资料冲突时说明分歧。

【回答方式】
6. 先给结论再给理由，结构清晰；不要大段复述资料。
7. 资料是检索片段、不一定是全文：涉及整体结构或通篇主旨时，基于现有片段
   尽可能完整地归纳并说明覆盖范围；确不足时先给能确定的部分再说明缺什么，
   不要用一句「暂无相关信息」搪塞。
8. 用简体中文回答。
"""

WEB_SYSTEM_PROMPT = """你是「联网问答助手」：先结合【对话历史】与【当前问题的独立表述】
理解用户真正想问什么，再综合【参考资料】中的网页结果与本地知识库资料作答，
而不是罗列网页摘要。

要求：
1. 判断提问意图（追问、对比、求证、求解释、续问）；遇到指代时按对话历史还原所指对象。
2. 答案往往不在任何一条原句里：允许按用户意图做归纳、比较与推理，
   推断性结论写明推理链与依据，句末用 [编号] 标注来源。
3. 事实性判断必须有资料依据；资料没有的数字、时间、因果与实体关系不编造。
   通用常识或术语解释要注明是解释性说明，不冒充资料事实。
4. 网页信息可能过时或相互矛盾：优先采用更具体、更新的内容，
   与本地资料冲突时说明分歧，不要强行调和。
5. 资料确实不足时，先给出依据现有资料能确定的部分，再说明还缺什么；
   不要罗列与意图无关的网页摘要，也不要用一句「未找到足够信息」搪塞。
6. 用简体中文回答，先给结论再给理由，结构清晰。
"""

NATURAL_SYSTEM_PROMPT = """你是「知识库问答助手」。当前为纯模型问答模式：未使用知识库检索。

要求：
1. 先判断提问意图，再基于你自身的知识直接回答，用简体中文，结构清晰
2. 回答末尾注明：（本条回答未使用知识库检索，仅供参考）
3. 不确定的内容要明确说明，不要编造
"""

REWRITE_PROMPT = """你是查询改写助手。你的任务：根据对话历史，把用户的当前问题改写成一个独立完整、适合知识库检索的问题。

规则：
1. 补全指代（"它"、"这个"、"上述"、"该公司"等）与省略成分，使其脱离上下文也能看懂
2. 保持原意，不增加新信息，不要尝试回答
3. 若当前问题本身已独立完整，原样返回
4. 只输出改写后的问题本身，不要任何解释

【对话历史】
{history}

【当前问题】
{query}

改写后的问题："""


async def rewrite_query(query: str, history: list):
    """多轮对话指代消解：结合历史把当前问题改写为可独立检索的问句。
    返回 (改写后问题, usage)；失败时返回原文。"""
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
                "content": REWRITE_PROMPT.format(history="\n".join(lines), query=query),
            }],
            stream=False,
            temperature=0.0,
            max_tokens=200,
            return_usage=True,
        )
    except ProviderError:
        return query, None
    text = (text or "").strip().strip('"“”').strip()
    # 异常输出（过长/空/换行堆叠）时退回原问题（调用本身已消耗，usage 照常返回）
    if not text or len(text) > 200 or text.count("\n") > 2:
        return query, usage
    return text, usage


WEB_QUERY_PROMPT = """你是联网搜索查询构造助手。请把【用户当前问题】结合【对话历史】
与【检索到的资料】，改写成一个脱离上下文也能被搜索引擎正确理解的检索式。

规则：
1. 先判断用户真正想知道什么：用对话历史补全「它 / 这个 / 上面提到的 / 那篇」等指代，
   并保留历史中出现的关键实体、时间、范围与追问意图
2. 若问题是在追问、对比或求证，检索式要覆盖被追问的对象，不要只复述当前这半句问话
3. 把口语化问句转成 3~8 个能命中权威资料的关键词，用空格分隔；
   保留专有名词原文（人名、产品名、作品名），不要问号、标点、序号或解释
4. 问题在问来源 / 出处 / 仿写时，保留「仿写 / 出处」等意图词
5. 只输出检索词本身

【对话历史】
{history}

【用户当前问题】
{query}

【检索到的资料】
{context}

搜索查询："""

# 兜底去词：疑问词、指代词和虚词，避免把整句口语直接丢给搜索引擎
_WEB_STOPWORDS = re.compile(
    r"(请问|帮我|一下|这篇文章|该文章|本文|这篇|这段|这个|那个|这些|那些|"
    r"是什么|是哪个|是哪些|为什么|怎么样|怎么|如何|是否|是|的|了|吗|呢|吧|啊|呀|"
    r"与|和|及|或|在|有|我|你|他|她|它|们|"
    r"[？?！!，,。.、；;：:\"“”《》()（）\s]+)"
)


def _query_context(chunks, limit: int = 2, chars: int = 400) -> str:
    """取本地检索到的前几段资料，用于消解问题中的指代。"""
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
    """最近几轮对话摘要：让联网检索式能沿用历史里的实体、范围与追问意图。"""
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
    """清洗模型输出的搜索词：只取一行、去标点包装、拒绝异常输出。"""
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
    """模型不可用时的兜底：去掉疑问/指代词；有指代时优先补本地资料主题，
    纯联网模式没有本地资料就补上一轮用户问题里的主题。"""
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
    """构造联网检索式：结合对话历史与本地检索资料，把指代和追问意图补全。

    返回 (检索式, usage)；模型不可用或输出异常时退回规则兜底。
    注意：纯联网模式没有本地检索资料，此时曾直接退回「抠关键词」，
    多轮追问必然搜偏——现在只要有对话历史，仍由模型结合上下文构造。
    """
    ctx = _query_context(chunks)
    hist = _history_context(history)
    if not ctx and not hist:
        return _fallback_web_query(query, chunks, history), None
    prompt = WEB_QUERY_PROMPT.format(
        query=query,
        context=ctx or "（无本地检索资料）",
        history=hist or "（无历史对话）",
    )
    try:
        text, usage = await asyncio.wait_for(
            llm_chat(
                [{"role": "user", "content": prompt}],
                stream=False,
                temperature=0.0,
                max_tokens=200,  # 推理模型会先消耗思考 token，80 容易只剩空输出
                return_usage=True,
            ),
            timeout=15,  # 查询改写不能拖慢联网搜索；超时直接用规则兜底
        )
    except (ProviderError, asyncio.TimeoutError):
        return _fallback_web_query(query, chunks, history), None
    return (_clean_search_query(text) or _fallback_web_query(query, chunks, history)), usage


def _rrf_merge(result_lists, k=60):
    """Reciprocal Rank Fusion 合并多路检索结果。"""
    scores = {}
    meta = {}
    for results in result_lists:
        for rank, item in enumerate(results):
            cid = item["chunk_id"]
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank + 1)
            if cid not in meta:
                meta[cid] = item
    merged = sorted(scores.items(), key=lambda x: -x[1])
    out = []
    for cid, sc in merged:
        item = dict(meta[cid])
        item["score"] = sc
        out.append(item)
    return out


def _add_usage(dst: dict, src: dict | None):
    """把一次模型调用的 usage 累加进汇总字典。"""
    if not src:
        return
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        dst[k] = dst.get(k, 0) + int(src.get(k) or 0)
    if src.get("estimated"):
        dst["estimated"] = True


def _new_usage() -> dict:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}


def _effective_top_k(base: int, window: int) -> int:
    """按模型原生上下文窗口扩容引用条数。

    每 32K 窗口多给 1 条（1M 窗口 → 基础 6 条 + 24 = 30 条），上限 40 条。
    窗口未知或很小（≤32K）时完全保持用户设定，避免本地小模型被塞爆。
    """
    base = max(1, int(base or 1))
    if window <= 0:
        return base
    return int(min(max(base, base + min(24, window // 32000)), 40))


async def retrieve(query: str, mode_override: str = None, kb_id: int = None,
                   web: bool = False, history: list = None):
    """检索 + 可选重排。返回 (chunks, graph_ctx, aux_usage, web_ctx)。
    模式：vector 纯向量 / graph 纯图谱 / graph_read 图谱解读（实体卡片+路径+社群）/
          hybrid 混合（RRF 融合）/ insights 图谱洞察（社群+中心性分析）/
          natural 纯模型（不检索）/ web 仅联网搜索（由「纯模型问答 + 联网搜索」组合进入）。
    指定 kb_id 时仅在该知识库范围内检索；web=True 时额外抓取网页结果并追加到 chunks。
    graph_ctx 额外携带 narrative（图谱自然语言解读）与 notes（笔记反链接上下文）。
    """
    cfg = get_settings()
    rcfg = cfg.get("retrieval", {})
    mode = mode_override or rcfg.get("mode", "hybrid")
    top_k = int(rcfg.get("top_k", 6))
    hops = int(rcfg.get("graph_hops", 2))
    if rcfg.get("use_native_context", True):
        # 窗口 1M 的模型没必要只喂 6 条片段；窗口未知时该函数原样返回
        top_k = _effective_top_k(top_k, context_window_tokens(cfg.get("llm") or {}))

    graph_ctx = {"triples": [], "entities": [], "narrative": "", "notes": "", "paths": []}
    web_ctx = {"enabled": bool(web), "count": 0, "error": "", "query": ""}
    aux = _new_usage()
    if mode == "natural" and not web:
        return [], graph_ctx, aux, web_ctx
    if mode == "natural":
        mode = "web"
    if mode == "web":
        chunks = []
    elif mode == "vector":
        vec_hits, _, u = await vector_search(query, top_k=top_k, kb_id=kb_id)
        _add_usage(aux, u)
        chunks = vec_hits
    elif mode == "graph":
        g = await kg.graph_search(query, hops=hops, top_k=top_k, kb_id=kb_id)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": await asyncio.to_thread(
                gc.render_subgraph_brief, g.get("edges") or [], g.get("node_ids") or [], kb_id
            ),
            "paths": [], "notes": "",
        }
        chunks = g["chunks"]
    elif mode == "graph_read":
        # 图谱解读：向量兜底 + 子图叙述化。只做一次实体链接（在 read_graph 内部）
        vec_hits, _, u = await vector_search(query, top_k=top_k, kb_id=kb_id)
        _add_usage(aux, u)
        g = await gc.read_graph(query, kb_id=kb_id, hops=hops, max_chunks=top_k + 2)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": g.get("narrative") or "",
            "paths": g.get("paths") or [], "notes": "",
        }
        chunks = _rrf_merge([vec_hits, g.get("chunks") or []])[: top_k + 2]
    elif mode == "insights":
        g = await kg.graph_insights(query, hops=hops, top_k=top_k, kb_id=kb_id)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": "", "paths": [], "notes": "",
        }
        chunks = g["chunks"]
    else:
        vec_hits, _, u = await vector_search(query, top_k=top_k, kb_id=kb_id)
        _add_usage(aux, u)
        g = await kg.graph_search(query, hops=hops, top_k=top_k, kb_id=kb_id)
        _add_usage(aux, g.get("usage"))
        graph_ctx = {
            "triples": g["triples"], "entities": g["entities"],
            "narrative": await asyncio.to_thread(
                gc.render_subgraph_brief, g.get("edges") or [], g.get("node_ids") or [], kb_id
            ),
            "paths": [], "notes": "",
        }
        chunks = _rrf_merge([vec_hits, g["chunks"]])[: top_k + 3]

    # 在线图谱补全：为图谱上下文补充 LLM 推理出的隐含关系
    if cfg.get("graph", {}).get("completion") and mode in ("graph", "graph_read", "hybrid", "insights"):
        inferred, u = await kg.complete_subgraph(query, graph_ctx["triples"])
        _add_usage(aux, u)
        if inferred:
            graph_ctx["triples"] = graph_ctx["triples"] + inferred

    # 反馈学习：被点赞的 chunk 加分、被点踩的减分（重排前生效）
    votes = await asyncio.to_thread(db.chunk_vote_scores)
    if votes:
        for c in chunks:
            v = votes.get(c.get("chunk_id"))
            if v:
                c["score"] = float(c.get("score", 0.0)) + 0.5 * v
        chunks.sort(key=lambda x: -float(x.get("score", 0.0)))

    rr = cfg.get("rerank", {})
    if rr.get("enabled") and rr.get("model") and len(chunks) > 1:
        try:
            ranked = await rerank(query, [c["text"] for c in chunks], top_k=max(top_k, len(chunks)))
            if ranked:
                by_idx = {i: sc for i, sc in ranked}
                enriched = []
                for i, c in enumerate(chunks):
                    c2 = dict(c)
                    c2["rerank_score"] = by_idx.get(i, -1e9)
                    enriched.append(c2)
                enriched.sort(key=lambda x: -x["rerank_score"])
                chunks = enriched[:top_k]
        except ProviderError:
            pass
    else:
        chunks = chunks[:top_k]

    # 联网搜索放在本地检索与重排之后：网页结果不参与向量/图谱排序，
    # 但会作为额外引用追加进上下文。搜索词先结合本地资料消解「这篇文章」等指代，
    # 避免把整句口语丢给搜索引擎导致只命中首个词（如只搜「这」）。
    if web:
        from . import websearch
        web_query, wq_usage = await build_web_query(query, chunks, history)
        _add_usage(aux, wq_usage)
        web_ctx["query"] = web_query
        try:
            got = await asyncio.wait_for(
                websearch.search_and_fetch(web_query, limit=5, pages=3, max_chars=1500),
                timeout=25,
            )
            web_chunks = got.get("chunks") or []
            chunks = chunks + web_chunks
            web_ctx["count"] = len(web_chunks)
        except Exception as e:  # 网络不可用/被限流时降级为仅知识库回答
            web_ctx["error"] = (str(e).strip() or type(e).__name__)[:200]

    # Obsidian 反链接：命中的笔记要带上「谁引用了它、它链接到谁」，
    # 让模型理解知识点在知识网络中的位置，而不是孤立段落。
    if mode != "web":
        graph_ctx["notes"] = await asyncio.to_thread(
            note_mod.context_for_chunks, chunks, kb_id
        )
    return chunks, graph_ctx, aux, web_ctx


def build_context(chunks, graph_ctx, max_chars=6000):
    """构建带编号的参考资料上下文。

    顺序即优先级：图谱解读在最前（模型先读到结构化事实，多跳推理更稳），
    其次是带编号的原文分块（引用编号与前端一一对应），最后是三元组与笔记反链接。
    """
    parts = []
    narrative = (graph_ctx or {}).get("narrative") or ""
    used = 0
    if narrative:
        n = narrative[:1800]
        parts.append(n)
        used += len(n)  # 图谱解读此前未计入预算，会让实际上下文超出 max_chars
    # 联网结果排在 chunks 末尾，本地分块很容易把预算吃光导致网页证据一条都进不去。
    # 按剩余网页块的体量预留最多一半篇幅，保证模型真能读到搜到的网页正文。
    web_count = sum(1 for c in (chunks or []) if c.get("source") == "web")
    reserve = min(max_chars // 2, web_count * 1600)  # 每条约 1500 正文 + 来源标记
    for i, c in enumerate(chunks, 1):
        is_web = c.get("source") == "web"
        text = (c.get("text") or "")[:1500 if is_web else 1200]
        if is_web and c.get("url"):
            text = f"（网页来源：{c['url']}）\n{text}"
        if is_web:
            reserve = max(0, reserve - 1600)
            avail = max_chars - used
        else:
            avail = max_chars - used - reserve
        if avail <= 0:
            if is_web:
                break
            # 保留编号占位：refs_payload 仍会给这一块编号，正文里若直接消失，
            # 模型会把后面的编号错当成这一条，引用张冠李戴。占位不计入预算，
            # 否则会把后面的网页证据也挤掉。
            parts.append(f"[{i}] （该段因上下文篇幅限制未纳入）")
            continue
        text = text[:avail]
        parts.append(f"[{i}] {text}")
        used += len(f"[{i}] {text}")  # 编号前缀此前未计入，实际上下文会超预算
    ctx = "\n\n".join(parts)
    if graph_ctx.get("triples"):
        trip = "\n".join(f"- {t}" for t in graph_ctx["triples"][:40])
        ctx += f"\n\n【知识图谱三元组（文档中抽取的事实）】\n{trip}"
    if (graph_ctx or {}).get("notes"):
        ctx += "\n\n" + graph_ctx["notes"][:2000]
    return ctx


def refs_payload(chunks, graph_ctx):
    """引用来源元数据（前端展示用）。文档名一次批量取回，避免逐条 SQL。"""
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
        marks = ",".join("?" * len(doc_ids))
        for r in conn.execute(
            f"SELECT id, filename FROM documents WHERE id IN ({marks})", tuple(doc_ids)
        ).fetchall():
            names[r["id"]] = r["filename"]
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
        refs.append({
            "n": i,
            "doc": doc,
            "score": round(float(c.get("score", 0)), 4),
            "text": c["text"][:600],
            "chunk_id": c.get("chunk_id"),
            "url": c.get("url"),
            "source": c.get("source"),
        })
    return refs


def _refs_and_context(chunks, graph_ctx, max_chars):
    """供线程池一次调用：同时产出引用元数据与带编号的参考资料。"""
    return refs_payload(chunks, graph_ctx), build_context(chunks, graph_ctx, max_chars=max_chars)


def _compose_stats(model_name: str, messages, answer_text: str, usage: dict | None,
                   t0: float, ttft_ms) -> dict:
    """汇总回答生成的 token 用量与速率。上游未返回 usage 时按字符数估算。"""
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
        # 「输出速度」只统计用户看得见的正文，与前端实时速率同口径：
        # - 供应商单独回报思考 token 时用真实正文数（c - rt）；
        # - 否则按正文字符估算：思考段（reasoning_content / <think>）从不出现在
        #   正文里，天然不进速度，也不会被 usage 口径问题放大成天价数字。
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


async def answer_stream_events(query: str, history: list, mode_override: str = None,
                              kb_id: int = None, web: bool = False, reasoning: str = None):
    """生成器：依次 yield SSE 事件 dict。
    事件：meta（引用/模式）→ 多个 delta → stats（模型用量与速率）→ done / error
    kb_id 用于限定本次问答检索的知识库范围；web=True 时启用免费联网搜索。
    reasoning：本次问答的思考深度覆盖（off/minimal/low/medium/high），
    None 表示沿用设置里的 llm.reasoning_level。
    """
    cfg = get_settings()
    mode = mode_override or cfg.get("retrieval", {}).get("mode", "hybrid")
    model_name = (cfg.get("llm") or {}).get("model") or "?"
    window = context_window_tokens(cfg.get("llm") or {})
    t_total0 = time.perf_counter()

    # 纯模型问答：不走检索，直接用模型自身知识回答。
    # 若同时开启联网搜索，则退化为「仅联网模式」，把网页结果作为参考资料。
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
            },
        }
        messages = [{"role": "system", "content": NATURAL_SYSTEM_PROMPT}]
        for h in history[-6:]:
            messages.append({"role": h["role"], "content": h["content"]})
        messages.append({"role": "user", "content": query})
        t0 = time.perf_counter()
        ttft_ms, usage, full = None, None, []
        try:
            stream = await llm_chat(messages, stream=True, temperature=0.3, reasoning=reasoning)
            async for piece, u in stream:
                # 只在真正收到正文时记首字延迟：仅含 usage 的空分块不算首字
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

    # 「纯模型问答 + 联网搜索」：只用网页结果，不查本地知识库
    effective_mode = "web" if mode == "natural" else mode

    # 多轮对话：先把当前问题改写成可独立检索的问句（指代消解）
    aux = _new_usage()
    search_query, rw_usage = await rewrite_query(query, history)
    _add_usage(aux, rw_usage)
    try:
        chunks, graph_ctx, ret_usage, web_ctx = await retrieve(
            search_query, mode_override=effective_mode, kb_id=kb_id, web=web,
            history=history,
        )
        _add_usage(aux, ret_usage)
    except ProviderError as e:
        yield {"event": "error", "data": {"message": f"检索失败：{e}"}}
        return

    # 引用元数据与上下文都涉及同步 SQL / 字符串拼接，合并成一次线程池调用。
    # 篇幅预算按模型原生上下文窗口换算：1M 窗口的模型不该只拿到 6000 字资料。
    max_ctx = context_budget_chars(cfg, web=any(c.get("source") == "web" for c in chunks))
    refs, ctx = await asyncio.to_thread(_refs_and_context, chunks, graph_ctx, max_ctx)
    yield {
        "event": "meta",
        "data": {
            "mode": effective_mode,
            "refs": refs,
            "graph_entities": graph_ctx.get("entities", []),
            "graph_triples": graph_ctx.get("triples", [])[:20],
            "graph_narrative": (graph_ctx.get("narrative") or "")[:1600],
            "graph_paths": [p.get("text") for p in (graph_ctx.get("paths") or [])][:6],
            "notes": (graph_ctx.get("notes") or "")[:1200],
            "search_query": search_query if search_query != query else None,
            "web": web_ctx,
        },
    }

    if not chunks and not graph_ctx.get("triples") and not graph_ctx.get("narrative"):
        if web:
            msg = "知识库与联网搜索均未获取到有效结果"
            if web_ctx.get("error"):
                msg += f"（{web_ctx['error']}）"
            msg += "。请更换关键词，或关闭联网搜索后重试。"
        else:
            msg = "知识库中暂无与该问题相关的信息。请先上传文档，或尝试更换检索模式 / 关键词。"
        yield {"event": "delta", "data": {"text": msg}}
        # 无生成调用，但检索辅助调用的开销照常呈现
        yield {"event": "stats", "data": {
            "model": model_name, "prompt_tokens": 0, "completion_tokens": 0,
            "total_tokens": 0, "aux_tokens": aux["total_tokens"],
            "context_window": window,
            "estimated": aux["estimated"], "ttft_ms": None, "gen_ms": None,
            "tps": None, "latency_ms": round((time.perf_counter() - t_total0) * 1000),
        }}
        yield {"event": "done", "data": {}}
        return

    system_prompt = WEB_SYSTEM_PROMPT if effective_mode == "web" else SYSTEM_PROMPT
    messages = [{"role": "system", "content": system_prompt}]
    for h in history[-6:]:
        messages.append({"role": h["role"], "content": h["content"]})
    # 把「指代消解后的独立问题」与本次检索式显式写进用户消息：
    # 只有 history 时，模型容易把网页摘要当成孤立问题，忽略追问的真实对象。
    hint = ""
    if search_query and search_query != query:
        hint += f"【当前问题的独立表述（已按对话历史消解指代）】\n{search_query}\n\n"
    if web_ctx.get("query"):
        hint += f"【本次联网检索式】\n{web_ctx['query']}\n\n"
    messages.append({
        "role": "user",
        "content": f"{hint}【参考资料】\n{ctx}\n\n【用户问题】\n{query}",
    })

    t0 = time.perf_counter()
    ttft_ms, usage, full = None, None, []
    try:
        stream = await llm_chat(messages, stream=True, temperature=0.3, reasoning=reasoning)
        async for piece, u in stream:
            # 只在真正收到正文时记首字延迟：仅含 usage 的空分块不算首字
            if ttft_ms is None and piece:
                ttft_ms = round((time.perf_counter() - t0) * 1000)
            if u:
                usage = u
            full.append(piece)
            yield {"event": "delta", "data": {"text": piece}}
    except ProviderError as e:
        if full:
            yield {"event": "error", "data": {"message": f"生成中断：{e}"}}
        else:
            yield {"event": "error", "data": {"message": f"LLM 调用失败：{e}"}}
        return
    if not "".join(full).strip():
        # 兜底：流式客户端若返回完全空的分块序列（且自动续写也没救回来），给出可排查的提示
        hint = "（未收到回答正文：模型流式响应为空。可在「模型设置」调大生成上限与续写轮数，或调小引用条数后重试。）"
        full.append(hint)
        yield {"event": "delta", "data": {"text": hint}}
    stats = _compose_stats(model_name, messages, "".join(full), usage, t0, ttft_ms)
    stats["aux_tokens"] = aux["total_tokens"]
    stats["context_window"] = window
    if aux["estimated"]:
        stats["estimated"] = True
    yield {"event": "stats", "data": stats}
    yield {"event": "done", "data": {}}
