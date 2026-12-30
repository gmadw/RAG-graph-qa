"""G3 / WP3：上下文—引用契约、原文定位、引用校验与强制兜底。"""

import asyncio
import hashlib
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import authz, citations, config, db, documents, graph, rag
from app.main import app


async def _collect(agen):
    return [e async for e in agen]


@pytest.fixture(autouse=True)
def _fake_embed(monkeypatch):
    async def fake(texts, return_usage=False):
        vecs = [np.ones(8, dtype=np.float32) for _ in texts]
        if return_usage:
            return vecs, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return vecs
    monkeypatch.setattr("app.providers.embed_texts", fake)


def _chunks(kb_id, n=10, prefix="内容", body=None):
    items = []
    tag = config.active_embed_tag(config.get_settings())
    vec = np.ones(8, dtype=np.float32)
    for i in range(1, n + 1):
        did = db.insert_document(f"d{i}.md", ".md", 100, "", kb_id=kb_id)
        text = f"{prefix}{i}" + ("长" * 80)
        db.insert_chunks(did, tag, [(0, text, vec)])
        cid = db.get_conn().execute("SELECT MAX(id) id FROM chunks WHERE doc_id=?", (did,)).fetchone()["id"]
        items.append({"chunk_id": cid, "doc_id": did, "text": text, "score": 1.0})
    return items


def _fake_chat_factory(captured, answer_fn=lambda ctx: "结论一 [1]。结论二 [2]。"):
    async def fake_llm_chat(messages, stream=False, **kwargs):
        captured.append(messages)
        if stream:
            async def gen():
                yield answer_fn(messages[-1]["content"]), None
            return gen()
        return answer_fn(messages[-1]["content"]), None
    return fake_llm_chat


def test_ten_chunks_budget_three_yields_exact_three_refs(kb_id, monkeypatch):
    chunks = _chunks(kb_id, 10)
    captured = []
    monkeypatch.setattr(rag, "llm_chat", _fake_chat_factory(captured))
    with TestClient(app) as client:
        config.set_settings_override(config.get_settings())
        # max_chars 通过 context_budget_chars 由模型 context_length 控制；直接验证 build_context 契约
        ctx, used = rag.build_context(chunks, {"triples": []}, max_chars=261, return_used=True)
        assert "该段因上下文篇幅限制未纳入" not in ctx
        refs = rag.refs_payload(used, from_used=True)
        assert len(refs) == 3
        assert [r["n"] for r in refs] == [1, 2, 3]
        for r in refs:
            assert f"[{r['n']}] {r['text']}" in ctx
            assert r["quote_sha256"] == hashlib.sha256(r["text"].encode("utf-8")).hexdigest()
        # 部分截断时 ref.text 等于实际写入上下文的截断文本
        ctx2, used2 = rag.build_context(chunks, {"triples": []}, max_chars=87, return_used=True)
        assert len(used2) == 1
        assert used2[0]["sent_text"] == chunks[0]["text"][:83]  # 87 - len("[1] ")
        assert rag.refs_payload(used2, from_used=True)[0]["text"] == used2[0]["sent_text"]
        config.set_settings_override(None)


def test_ref_text_matches_what_llm_receives(kb_id, monkeypatch):
    chunks = _chunks(kb_id, 3)
    captured = []
    monkeypatch.setattr(rag, "llm_chat", _fake_chat_factory(captured))
    cfg = config.get_settings()
    cfg["retrieval"] = {**cfg["retrieval"], "mode": "vector", "top_k": 3}
    cfg["citations"] = {**cfg["citations"], "mode": "warn"}
    config.set_settings_override(cfg)
    try:
        events = asyncio.run(_collect(rag.answer_stream_events("问题", [], scope=authz.AccessScope.all())))
        metas = [e["data"] for e in events if e["event"] == "meta"]
        assert metas and metas[0]["citation_contract"] == 2
        refs = metas[0]["refs"]
        assert refs and all(r["quote_sha256"] == hashlib.sha256(r["text"].encode()).hexdigest() for r in refs)
        prompt = captured[0][-1]["content"]
        for r in refs:
            assert f"[{r['n']}] {r['text']}" in prompt, "引用文本必须与模型所见逐字一致"
    finally:
        config.set_settings_override(None)


def test_offsets_page_spans_and_source_endpoint(kb_id):
    text, spans = documents.page_spans_from_pages(["第一页正文", "第二页正文"])
    assert spans == [(0, 5, 1), (6, 11, 2)]
    assert documents.page_no_for_offset(spans, 7) == 2
    assert documents.page_no_for_offset(spans, -1) is None
    body = "甲段内容。乙段内容。丙段内容。"
    cs = documents.chunk_text(body, target=10)
    locs = documents.locate_chunks(body, cs)
    assert all(cs_i == body[s:e] for cs_i, (s, e, _) in zip(cs, locs))

    did = db.insert_document("source.md", ".md", 20, "", kb_id=kb_id)
    db.upsert_document_text(did, body)
    db.insert_chunks(did, "cite::v1", [(0, cs[0], None, locs[0][0], locs[0][1], 1)])
    cid = db.get_conn().execute("SELECT MAX(id) id FROM chunks WHERE doc_id=?", (did,)).fetchone()["id"]
    with TestClient(app) as client:
        r = client.get(f"/api/chunks/{cid}/source")
        assert r.status_code == 200
        d = r.json()
        assert d["snippet_text"] == cs[0]
        assert d["quote_sha256"] == hashlib.sha256(cs[0].encode()).hexdigest()
        assert d["page_no"] == 1
        assert d["snippet_before"] == body[:locs[0][0]]
        assert d["snippet_after"] == body[locs[0][1]:]


def test_citations_verify_detects_invalid_refs_and_uncited():
    refs = [{"n": 1, "text": "分布式共识算法让多个节点达成一致"}]
    answer = "分布式共识算法让多个节点达成一致 [1]。这是无来源的编造句子。还引用了 [99]。"
    report = asyncio.run(citations.verify(answer, refs))
    assert not report["passed"]
    assert 99 in report["invalid_refs"]
    assert any("编造" in s for s in report["uncited_sentences"])
    ok = asyncio.run(citations.verify("分布式共识算法让多个节点达成一致 [1]。", refs))
    assert ok["passed"] and ok["verifier"] == "lexical"


@pytest.mark.parametrize("mode", ["off", "warn", "enforce", "strict_stream"])
def test_four_citation_modes_event_sequence(kb_id, monkeypatch, mode):
    chunks = _chunks(kb_id, 2, prefix="共识算法")
    captured = []
    # 回答无引用，enforce/strict_stream 必须替换为有引用的原文摘录
    monkeypatch.setattr(rag, "llm_chat", _fake_chat_factory(captured, lambda _: "完全没有引用的事实陈述。"))
    cfg = config.get_settings()
    cfg["retrieval"] = {**cfg["retrieval"], "mode": "vector", "top_k": 2}
    cfg["citations"] = {**cfg["citations"], "mode": mode}
    config.set_settings_override(cfg)
    try:
        events = asyncio.run(_collect(rag.answer_stream_events("问题", [], scope=authz.AccessScope.all())))
    finally:
        config.set_settings_override(None)
    names = [e["event"] for e in events]
    assert names[0] == "meta" and names[-1] == "done"
    if mode == "off":
        assert "citation_report" not in names and "replace" not in names
    elif mode == "warn":
        assert "citation_report" in names and "replace" not in names
        report = next(e["data"] for e in events if e["event"] == "citation_report")
        assert not report["passed"]
    elif mode == "enforce":
        assert names.index("citation_report") < names.index("replace")
        replace = next(e["data"]["text"] for e in events if e["event"] == "replace")
        assert "[1]" in replace and "原文摘录" in replace
    elif mode == "strict_stream":
        assert "replace" not in names
        assert names.index("citation_report") < names.index("delta")
        text = "".join(e["data"]["text"] for e in events if e["event"] == "delta")
        assert "[1]" in text


def test_enforce_persists_verification_and_audit(kb_id, monkeypatch):
    _chunks(kb_id, 2, prefix="共识算法")
    captured = []
    monkeypatch.setattr(rag, "llm_chat", _fake_chat_factory(captured, lambda _: "无引用的事实陈述。"))
    cfg = config.get_settings()
    cfg["retrieval"] = {**cfg["retrieval"], "mode": "vector", "top_k": 2}
    cfg["citations"] = {**cfg["citations"], "mode": "enforce"}
    config.set_settings_override(cfg)
    try:
        with TestClient(app) as client:
            with client.stream("POST", "/api/chat", json={"query": "问题", "kb_id": kb_id, "mode": "vector"}) as resp:
                assert resp.status_code == 200
                body = "\n".join(resp.iter_lines())
            assert "event: replace" in body, body
            assert "event: citation_report" in body
            msgs = client.get(f"/api/chats/{json.loads([l for l in body.splitlines() if l.startswith('data:')][0][6:])['chat_id']}/messages").json()
            assistant = [m for m in msgs if m["role"] == "assistant"][0]
            assert "[1]" in assistant["content"]
            assert assistant["verification"]["replaced"] is True
    finally:
        config.set_settings_override(None)
    audit_rows = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='citation.replace'"
    ).fetchall()
    assert audit_rows and "无引用的事实陈述" not in json.dumps([dict(r) for r in audit_rows], ensure_ascii=False)


def test_natural_mode_exempt_and_abstain_gate(kb_id, monkeypatch):
    captured = []
    monkeypatch.setattr(rag, "llm_chat", _fake_chat_factory(captured, lambda _: "通用回答（本条回答未使用知识库检索，仅供参考）"))
    cfg = config.get_settings()
    cfg["retrieval"] = {**cfg["retrieval"], "abstain_min_score": 1.1}
    config.set_settings_override(cfg)
    try:
        events = asyncio.run(_collect(rag.answer_stream_events("问题", [], mode_override="natural", scope=None)))
        assert events[0]["data"]["citation_mode"] == "none"
        assert all(e["event"] != "citation_report" for e in events)
        # 相关性低于阈值时拒答，不调用生成模型
        _chunks(kb_id, 1)
        captured.clear()
        events2 = asyncio.run(_collect(rag.answer_stream_events("问题", [], mode_override="vector", scope=None)))
        assert events2[0]["data"].get("abstained") is True
        assert captured == [], "拒答时不得调用生成模型"
        assert db.get_conn().execute("SELECT COUNT(*) c FROM audit_log WHERE action='citation.abstain'").fetchone()["c"] >= 1
    finally:
        config.set_settings_override(None)


def test_backfill_offsets_idempotent(kb_id):
    from scripts import backfill_offsets
    did = db.insert_document("old.md", ".md", 10, "", kb_id=kb_id)
    text = "旧文档第一段。旧文档第二段。"
    chunks = documents.chunk_text(text, target=12)
    db.insert_chunks(did, "cite::v1", [(i, c, None) for i, c in enumerate(chunks)])
    path = db.document_path_for(kb_id, did, "old.md")
    path.write_text(text, encoding="utf-8")
    r1 = backfill_offsets.backfill(kb_id, verbose=False)
    assert r1["docs"] == 1 and r1["chunks"] == len(chunks)
    r2 = backfill_offsets.backfill(kb_id, verbose=False)
    assert r2["docs"] == 0 and r2["chunks"] == 0
    rows = db.get_conn().execute(
        "SELECT text,char_start,char_end FROM chunks WHERE doc_id=? ORDER BY chunk_index", (did,)
    ).fetchall()
    stored = (db.get_document_text(did) or {}).get("text") or ""
    assert all(stored[r["char_start"]:r["char_end"]] == r["text"] for r in rows)
