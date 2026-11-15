"""回归：图谱批量事务/并发、批量上传合并、N+1 与 IN 上限、LIKE 转义与证据隔离。"""
import asyncio

import pytest

from app import db, graph, notes
from helpers import add_doc, add_note


# ---------- 批量实体与关系 ----------

def test_resolve_entities_bulk_matches_upsert_semantics():
    entries = [("张三", "人物"), ("李四", "人物"), ("张三", "人物"), ("ACME", "公司")]
    ids = db.resolve_entities_bulk(entries)
    assert len(set(ids.values())) == 3
    conn = db.get_conn()
    z = conn.execute(
        "SELECT name,mention_count,type FROM entities WHERE id=?", (ids["张三"],)
    ).fetchone()
    assert z["name"] == "张三" and z["type"] == "人物"
    assert z["mention_count"] == 2, "出现两次应记 2 次提及（新建从 0 累加）"
    li = conn.execute("SELECT mention_count FROM entities WHERE id=?", (ids["李四"],)).fetchone()
    assert li["mention_count"] == 1


def test_insert_relations_bulk_marks_inferred():
    ids = db.resolve_entities_bulk([("甲", ""), ("乙", "")])
    n = db.insert_relations_bulk(
        [(ids["甲"], ids["乙"], "推断", None, None, "inferred")], inferred=1
    )
    assert n == 1
    row = db.get_conn().execute(
        "SELECT inferred,kind FROM relations WHERE kind='inferred'"
    ).fetchone()
    assert row["inferred"] == 1 and row["kind"] == "inferred"


def test_build_graph_uses_bulk_and_respects_chunk_limit(kb_id, monkeypatch):
    calls = []

    async def fake_llm_json(messages, **kwargs):
        calls.append(messages[0]["content"])
        return [{"head": "A", "head_type": "概念", "relation": "关联",
                 "tail": "B", "tail_type": "概念"}]

    monkeypatch.setattr(graph, "llm_json", fake_llm_json)
    stored = db.get_setting("settings", {}) or {}
    stored["graph"] = {"max_chunks_per_run": 2, "extract_concurrency": 2}
    db.set_setting("settings", stored)

    did = db.insert_document("g.md", ".md", 10, "", kb_id=kb_id)
    db.insert_chunks(did, "t", [
        (i, f"这是一段足够长的文本内容用于抽取三元组 第 {i} 段", None)
        for i in range(5)
    ])
    total = asyncio.run(graph.build_graph_for_doc(did))
    assert total == 2, "max_chunks_per_run 应生效"
    assert len(calls) == 2, "chunk 级抽取应并发但受上限约束"
    ents = db.get_conn().execute(
        "SELECT name,mention_count FROM entities WHERE name IN ('A','B')"
    ).fetchall()
    assert len(ents) == 2 and all(e["mention_count"] == 2 for e in ents)


# ---------- 批量上传只重建一次全库双链 ----------

def test_batch_pipeline_finalizes_notes_once(kb_id, monkeypatch):
    import app.main as main

    calls = []

    async def noop(doc_id):
        return None

    monkeypatch.setattr(main, "_process_one", noop)
    monkeypatch.setattr(main.notes, "link_notes", lambda kb: calls.append(kb) or 0)
    monkeypatch.setattr(main.db, "note_link_stats", lambda kb: {"notes": 1})
    d1 = db.insert_document("a.md", ".md", 1, "", kb_id=kb_id)
    d2 = db.insert_document("b.md", ".md", 1, "", kb_id=kb_id)
    asyncio.run(main._run_batch_pipeline([d1, d2]))
    assert calls == [kb_id], "两个文件只应触发一次全库双链重建"


# ---------- N+1 / SQLite 变量上限 ----------

def test_in_batches_covers_all_values():
    parts = list(db.in_batches(range(2000), 900))
    assert [len(p) for p in parts] == [900, 900, 200]
    assert list(parts[0])[:2] == [0, 1]


def test_graph_data_caps_entities_below_sqlite_var_limit(kb_id):
    ids = db.resolve_entities_bulk([(f"实体{i}", "概念") for i in range(1200)])
    db.insert_relations_bulk([
        (ids[f"实体{i}"], ids[f"实体{i + 1}"], "关联", None, None, "extracted")
        for i in range(1199)
    ])
    data = db.graph_data(limit=1200)  # 未截断时 2N 绑定变量会超 999
    assert data["nodes"] and len(data["nodes"]) <= db.MAX_GRAPH_ENTITIES


def test_bulk_note_helpers_group_by_doc(kb_id):
    d1 = add_note(kb_id, "A.md", "---\ntitle: A\n---\nA 指向 [[B]]")
    d2 = add_note(kb_id, "B.md", "---\ntitle: B\n---\nB 正文")
    db.resolve_note_links(kb_id)
    outlinks = db.note_outlinks_bulk([d1, d2])
    assert d1 in outlinks and outlinks[d1][0]["dst_doc_title"] == "B"
    chunks = db.chunks_by_docs([d1, d2])
    assert d1 in chunks and d2 in chunks
    assert any("[[B]]" in text for _cid, text in chunks[d1])


# ---------- LIKE 转义与证据隔离 ----------

def test_like_escape_neutralizes_wildcards():
    assert db.like_escape("100%_纯") == "100\\%\\_纯"


def test_search_entities_treats_wildcards_literally():
    db.resolve_entities_bulk([("实体甲", ""), ("实体乙", "")])
    assert db.search_entities("%", limit=10) == [], "% 不能当成「匹配任意实体」"


def test_entity_evidence_escapes_name_and_respects_kb(kb_id):
    kb2 = db.create_kb("另一知识库")
    d1 = db.insert_document("a.md", ".md", 10, "", kb_id=kb_id)
    d2 = db.insert_document("b.md", ".md", 10, "", kb_id=kb2)
    db.insert_chunks(d1, "t", [(0, "共享关键词 甲库文本", None)])
    db.insert_chunks(d2, "t", [(0, "共享关键词 乙库文本", None)])

    ids = db.resolve_entities_bulk([("共享关键词", ""), ("%", "")])
    assert len(db.entity_evidence(ids["共享关键词"], limit=5)) == 2
    scoped = db.entity_evidence(ids["共享关键词"], limit=5, kb_id=kb_id)
    assert len(scoped) == 1 and "甲库" in scoped[0]
    assert db.entity_evidence(ids["%"], limit=5) == [], "未转义的 % 会命中全部分块"


# ---------- 反馈批量写 ----------

def test_add_feedback_bulk_single_transaction():
    n = db.add_feedback_bulk([(1, 2, 3, "q", 1), (1, 2, 4, "q", -1)])
    assert n == 2
    scores = db.chunk_vote_scores()
    assert scores.get(3) == 1 and scores.get(4) == -1
