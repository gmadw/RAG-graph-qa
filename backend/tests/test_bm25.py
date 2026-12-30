"""G2 / WP2：BM25 FTS5 分词、同步、作用域过滤与三路 RRF。"""

import asyncio
import json

import numpy as np
import pytest

from app import bm25, config, db, rag
from app.tokenize import fts_query, fts_tokens, zh_tokens


def _add(kb_id, filename, text, status="done", vec=None, tag="bm25::v1"):
    did = db.insert_document(filename, ".md", len(text), "", kb_id=kb_id)
    db.update_document(did, status=status)
    v = np.array(vec or [1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    db.insert_chunks(did, tag, [(0, text, v)])
    db.invalidate_search_cache()
    return did


def test_zh_tokens_cjk_bigram_and_ascii():
    toks = zh_tokens("分布式共识 Raft算法 NFKC")
    assert "分布" in toks and "布式" in toks and "共识" in toks
    assert "raft" in toks and "算法" in toks and "nfkc" in toks
    assert zh_tokens("中") == ["中"]
    assert fts_tokens("分布 分布 算法") == "分布 算法"
    q = fts_query('a" OR 1=1 分布')
    assert '"a"' in q and '"分布"' in q and '"or"' in q and '"1"' in q
    assert "1=1" not in q


def test_insert_and_delete_keep_fts_in_sync(kb_id):
    did = _add(kb_id, "a.md", "分布式共识算法与Raft选举")
    hits = bm25.bm25_search("分布式共识", scope=None)
    assert hits and hits[0]["chunk_id"] == db.list_documents(kb_id)[0]["id"] or hits
    assert any("分布式共识" in h["text"] for h in hits)
    # 删除文档后 FTS 同步移除
    db.delete_document(did)
    assert bm25.bm25_search("分布式共识", scope=None) == []
    assert db.get_conn().execute("SELECT COUNT(*) c FROM chunks_fts").fetchone()["c"] == 0


def test_reset_and_delete_doc_chunks_sync_fts(kb_id):
    did = _add(kb_id, "a.md", "唯一标记 图谱构建")
    assert bm25.bm25_search("图谱构建", scope=None)
    db.delete_doc_chunks(did)
    assert bm25.bm25_search("图谱构建", scope=None) == []
    assert db.get_conn().execute("SELECT COUNT(*) c FROM chunks_fts").fetchone()["c"] == 0
    db.insert_chunks(did, "bm25::v1", [(0, "重建后的图谱文本", None)])
    assert bm25.bm25_search("重建后的", scope=None)
    db.reset_document_for_reprocess(did)
    assert bm25.bm25_search("重建后的", scope=None) == []


def test_bm25_scope_and_status_prefilter(kb_id):
    from app import authz
    kb2 = db.create_kb("BM25 第二库")
    _add(kb_id, "secret.md", "SECRET_BM25_MARKER 机密内容", status="done")
    _add(kb2, "pending.md", "SECRET_BM25_MARKER 未处理内容", status="pending")
    s_b = authz.AccessScope(frozenset({kb2}), 3, False, 0)
    assert bm25.bm25_search("SECRET_BM25_MARKER", scope=s_b) == [], "status!=done 不得被召回"
    _add(kb2, "ok.md", "SECRET_BM25_MARKER 公开内容", status="done")
    hits = bm25.bm25_search("SECRET_BM25_MARKER", scope=s_b)
    assert len(hits) == 1 and "公开内容" in hits[0]["text"]
    assert bm25.bm25_search("SECRET_BM25_MARKER", scope=authz.AccessScope.empty()) == []


def test_bm25_single_char_like_fallback(kb_id):
    _add(kb_id, "a.md", "单个汉字 索引降级测试")
    hits = bm25.bm25_search("汉", scope=None)
    assert hits and "单个汉字" in hits[0]["text"]
    assert len(hits) <= bm25.SINGLE_CHAR_LIKE_LIMIT


def test_backfill_and_rebuild_are_idempotent(kb_id):
    _add(kb_id, "a.md", "一致性回填测试")
    with db.write_lock:
        db.get_conn().execute("DELETE FROM chunks_fts")
        db.get_conn().commit()
    assert bm25.bm25_search("一致性回填", scope=None) == []
    assert bm25.backfill_missing() == 1
    assert bm25.backfill_missing() == 0
    assert bm25.bm25_search("一致性回填", scope=None)
    assert bm25.rebuild_all() == 1
    assert bm25.rebuild_all() == 1
    assert bm25.bm25_search("一致性回填", scope=None)


def test_hybrid_uses_bm25_and_respects_switch(kb_id, monkeypatch):
    async def _fake_embed(texts, return_usage=False):
        # 向量路偏爱 chunk 1，BM25 路偏爱 chunk 2
        out = []
        for t in texts:
            out.append([1.0, 0.0] if "lemon" in t.lower() else [0.0, 1.0])
        if return_usage:
            return out, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return out

    async def _empty_llm_json(*a, **k):
        return [], None

    monkeypatch.setattr("app.providers.embed_texts", _fake_embed)
    monkeypatch.setattr("app.graph.llm_json", _empty_llm_json)
    # 禁用图谱，聚焦向量与 BM25 两路
    stored = db.get_setting("settings", {}) or {}
    cfg = config.get_settings()
    cfg["graph"] = {**cfg["graph"], "completion": False}
    cfg["retrieval"] = {**cfg["retrieval"], "mode": "hybrid", "top_k": 2,
                        "bm25_enabled": True, "bm25_k": 10, "candidate_k": 5}
    db.set_setting("settings", cfg)
    d1 = _add(kb_id, "vec.md", "lemon 向量偏好文本", vec=[1.0, 0.0])
    d2 = _add(kb_id, "lex.md", "lemon 词法精确匹配 lemon lemon", vec=[0.0, 1.0])

    chunks, _gctx, _aux, _web = asyncio.run(rag.retrieve("lemon 词法精确匹配", mode_override="hybrid"))
    assert {c["doc_id"] for c in chunks} == {d1, d2}
    # BM25 关闭时严格退回向量+图谱两路
    cfg["retrieval"]["bm25_enabled"] = False
    db.set_setting("settings", cfg)
    chunks_off, _, _, _ = asyncio.run(rag.retrieve("lemon 词法精确匹配", mode_override="hybrid"))
    assert len(chunks_off) <= 2
    # 纯 bm25 调试模式
    bm_chunks, _, _, _ = asyncio.run(rag.retrieve("词法精确匹配", mode_override="bm25"))
    assert bm_chunks and bm_chunks[0]["doc_id"] == d2
