"""回归：后端性能改造与本次修掉的正确性缺陷。"""
import numpy as np

from app import config, db, rag
from helpers import add_doc


# ---------- 配置读缓存 ----------

def test_get_settings_returns_copies_and_invalidates_on_write():
    a, b = config.get_settings(), config.get_settings()
    assert a == b
    assert a is not b, "必须返回副本，否则调用方就地修改会污染缓存"
    a["llm"]["model"] = "被篡改"
    assert config.get_settings()["llm"]["model"] != "被篡改"

    # 任何写 settings 的路径（含测试夹具直接调用）都要让缓存失效
    stored = db.get_setting("settings", {}) or {}
    stored["retrieval"] = {"top_k": 11}
    db.set_setting("settings", stored)
    assert config.get_settings()["retrieval"]["top_k"] == 11


def test_settings_cache_reacts_to_environment_change(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-from-env-1")
    assert config.get_settings()["llm"]["api_key"] == "sk-from-env-1"
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-from-env-2")
    assert config.get_settings()["llm"]["api_key"] == "sk-from-env-2", \
        "环境变量变了要自动重建缓存"


# ---------- 索引 ----------

def test_hot_path_indexes_exist_and_are_used():
    conn = db.get_conn()
    names = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    for idx in ("idx_chunks_tag", "idx_feedback_chunk", "idx_feedback_chat",
                "idx_documents_note_title", "idx_relations_kind"):
        assert idx in names, f"缺索引 {idx}"

    plan = " ".join(
        r["detail"] for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM chunks WHERE embed_tag=?", ("x",)
        ).fetchall()
    )
    assert "idx_chunks_tag" in plan and "SEARCH" in plan, "embed_tag 过滤不能是全表扫描"


# ---------- 向量缓存 ----------

def test_all_vectors_skips_mismatched_dimensions(kb_id):
    """同一签名下混入异维度 BLOB 时，旧逻辑会抛 ValueError 让整个问答 500。"""
    did = db.insert_document("mix.md", ".md", 10, "", kb_id=kb_id)
    db.insert_chunks(did, "mix::v1", [
        (0, "正常块", np.full(8, 1.0, dtype=np.float32)),
        (1, "异维度块", np.full(4, 2.0, dtype=np.float32)),
    ])
    _ids, texts, _docs, mat = db.all_vectors("mix::v1")
    assert mat.shape == (1, 8)
    assert texts == ["正常块"]


def test_all_vectors_accepts_string_kb_id(kb_id):
    did = db.insert_document("kb.md", ".md", 10, "", kb_id=kb_id)
    db.insert_chunks(did, "kb::v1", [(0, "块", np.full(8, 1.0, dtype=np.float32))])
    _ids, texts, _docs, _mat = db.all_vectors("kb::v1", kb_id=str(kb_id))
    assert texts == ["块"], "kb_id 为字符串时旧逻辑会静默返回空结果"


def test_update_document_kb_id_invalidates_cache(kb_id):
    kb2 = db.create_kb("第二知识库")
    did = db.insert_document("v.md", ".md", 10, "", kb_id=kb_id)
    db.insert_chunks(did, "tag::v1", [(0, "块", np.full(8, 1.0, dtype=np.float32))])
    assert len(db.all_vectors("tag::v1", kb_id=kb_id)[1]) == 1  # 构建缓存
    db.update_document(did, kb_id=kb2)
    assert len(db.all_vectors("tag::v1", kb_id=kb_id)[1]) == 0
    assert len(db.all_vectors("tag::v1", kb_id=kb2)[1]) == 1


# ---------- 引用批量查询 ----------

def test_refs_payload_resolves_doc_names(kb_id):
    d1 = add_doc(kb_id, "a.md", "内容A")
    d2 = add_doc(kb_id, "b.md", "内容B")
    chunks = [
        {"chunk_id": 1, "doc_id": d1, "text": "A", "score": 0.9},
        {"chunk_id": 2, "doc_id": d2, "text": "B", "score": 0.8},
        {"source": "web", "url": "https://example.com/x", "text": "W", "score": 0.7},
    ]
    refs = rag.refs_payload(chunks, {})
    assert [r["doc"] for r in refs] == ["a.md", "b.md", "https://example.com/x"]


# ---------- 孤儿实体清理 ----------

def test_orphan_cleanup_survives_null_relation_endpoints():
    """NOT IN 子查询含 NULL 时恒为 NULL，旧的清理 SQL 会静默失效。"""
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO entities(name,norm,type) VALUES(?,?,?)",
        ("孤儿实体_测试", "孤儿实体_测试", ""))
    orphan = cur.lastrowid
    conn.execute(
        "INSERT INTO relations(head_id,tail_id,relation) VALUES(NULL,NULL,'异常关系')")
    conn.commit()

    db.clear_doc_relations(-1)  # doc_id 不存在，只触发孤儿实体清理
    assert conn.execute(
        "SELECT id FROM entities WHERE id=?", (orphan,)).fetchone() is None
