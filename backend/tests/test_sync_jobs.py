"""G4/WP4 持久任务队列验收：流转、租约恢复、退避重试、启动恢复与 reembed 原子切换。"""

import asyncio
import json
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.providers as providers
from app import audit, config, config_snapshots, db, jobs
from app.main import app


@pytest.fixture(autouse=True)
def _inline(monkeypatch):
    jobs.set_inline(True)
    yield
    jobs.set_inline(True)


def _register_temp(kind, fn, monkeypatch):
    monkeypatch.setitem(jobs._HANDLERS, kind, fn)
    return kind


def test_enqueue_claim_execute_done_and_audit(kb_id, monkeypatch):
    seen = []
    kind = _register_temp("unit_ok", lambda job: seen.append(job["id"]) or {"ok": True}, monkeypatch)
    jid = jobs.enqueue(kind, doc_id=101, kb_id=kb_id, payload={"x": 1})
    row = db.get_conn().execute("SELECT * FROM ingestion_jobs WHERE id=?", (jid,)).fetchone()
    assert row["status"] == "pending" and row["attempts"] == 0

    done = jobs.run_once()
    assert done["id"] == jid and done["status"] == "done"
    row = db.get_conn().execute("SELECT * FROM ingestion_jobs WHERE id=?", (jid,)).fetchone()
    assert row["status"] == "done" and row["finished_at"] and row["lease_until"] is None
    assert seen == [jid]
    assert jobs.last_result(jid) == {"ok": True}
    actions = [r["action"] for r in db.get_conn().execute(
        "SELECT action FROM audit_log ORDER BY id"
    ).fetchall()]
    assert "job.enqueued" in actions and "job.done" in actions
    assert audit.verify_chain()["ok"] is True


def test_lease_expiry_recovery_and_max_attempts(kb_id, monkeypatch):
    calls = []
    kind = _register_temp("unit_lease", lambda job: calls.append(job["id"]), monkeypatch)
    jid = jobs.enqueue(kind, kb_id=kb_id, max_attempts=2)

    now = time.time()
    claimed = jobs.claim_next(now=now)
    assert claimed["id"] == jid and claimed["status"] == "running"
    assert jobs.claim_next(now=now) is None, "租约未过期不得被重复领取"

    # 模拟进程在 running 时崩溃，租约过期后重新领取
    t1 = now + jobs.LEASE_SECONDS + 1
    reclaimed = jobs.claim_next(now=t1)
    assert reclaimed["id"] == jid and reclaimed["attempts"] == 1
    assert calls == []

    # 第二次也超时 → 达到 max_attempts，落 error 并写 job.failed
    t2 = t1 + jobs.LEASE_SECONDS + 1
    assert jobs.claim_next(now=t2) is None
    row = db.get_conn().execute("SELECT * FROM ingestion_jobs WHERE id=?", (jid,)).fetchone()
    assert row["status"] == "error" and row["attempts"] == 2
    assert "租约超时" in row["error"]
    audit_actions = [r["action"] for r in db.get_conn().execute(
        "SELECT action FROM audit_log ORDER BY id"
    ).fetchall()]
    assert "job.lease_expired" in audit_actions and "job.failed" in audit_actions
    assert audit.verify_chain()["ok"] is True


def test_failure_backoff_and_exhaustion(kb_id, monkeypatch):
    calls = []

    def boom(job):
        calls.append(time.time())
        raise RuntimeError("模拟模型不可用")

    kind = _register_temp("unit_fail", boom, monkeypatch)
    jid = jobs.enqueue(kind, kb_id=kb_id, max_attempts=3)
    t0 = time.time()

    first = jobs.run_once(now=t0)
    assert first["status"] == "pending" and first["attempts"] == 1
    row = db.get_conn().execute("SELECT * FROM ingestion_jobs WHERE id=?", (jid,)).fetchone()
    assert row["status"] == "pending" and abs(row["lease_until"] - (t0 + 30)) < 1
    assert jobs.run_once(now=t0 + 5) is None, "退避期间不得领取"

    second = jobs.run_once(now=t0 + 31)
    assert second["status"] == "pending" and second["attempts"] == 2
    row = db.get_conn().execute("SELECT * FROM ingestion_jobs WHERE id=?", (jid,)).fetchone()
    assert abs(row["lease_until"] - (t0 + 31 + 120)) < 1

    third = jobs.run_once(now=t0 + 152)
    assert third["status"] == "error" and third["attempts"] == 3
    assert len(calls) == 3
    assert "模拟模型不可用" in db.get_conn().execute(
        "SELECT error FROM ingestion_jobs WHERE id=?", (jid,)
    ).fetchone()["error"]
    assert audit.verify_chain()["ok"] is True


def test_startup_recover_requeues_stuck_documents_and_cleans_expired_leases(kb_id, monkeypatch):
    import app.main as main

    seen = []
    kind = _register_temp("unit_recover", lambda job: seen.append(job["doc_id"]), monkeypatch)

    async def _noop_process(doc_id):
        seen.append(doc_id)

    async def _noop_finalize(kb):
        return None

    monkeypatch.setattr(main, "_process_one", _noop_process)
    monkeypatch.setattr(main, "_finalize_kb_notes", _noop_finalize)
    now = time.time()
    d1 = db.insert_document("stuck_pending.md", ".md", 10, "", kb_id=kb_id)
    d2 = db.insert_document("stuck_processing.md", ".md", 10, "", kb_id=kb_id)
    db.update_document(d1, status="pending")
    db.update_document(d2, status="processing", stage="向量化")

    # d2 有一条已过期运行租约的旧任务，recover 应先回收
    old = db.get_conn().execute(
        "INSERT INTO ingestion_jobs(doc_id,kb_id,kind,status,attempts,max_attempts,created_at,started_at,lease_until) "
        "VALUES(?,?,?,'running',0,3,?,?,?)",
        (d2, kb_id, kind, now - 1000, now - 1000, now - 10),
    )
    old_id = old.lastrowid

    # d2 的过期任务被回收（不重复入队），d1 无 active job 补入队一条
    assert jobs.recover(now=now) == 1
    row = db.get_conn().execute("SELECT * FROM ingestion_jobs WHERE id=?", (old_id,)).fetchone()
    assert row["status"] == "pending" and row["attempts"] == 1

    # recover 幂等：已有 active job 的文档不得重复入队
    assert jobs.recover(now=now) == 0
    assert jobs.drain() == 2
    assert sorted(seen) == sorted([d1, d2])
    assert all((db.get_document(d) or {}).get("status") in ("pending", "processing") for d in (d1, d2))


def test_reprocess_cancels_pending_jobs_and_delete_cancels_jobs(kb_id, monkeypatch):
    kind = _register_temp("unit_cancel", lambda job: None, monkeypatch)
    did = db.insert_document("cancel.md", ".md", 10, "", kb_id=kb_id)
    old = jobs.enqueue(kind, doc_id=did, kb_id=kb_id)
    new = jobs.enqueue(kind, doc_id=did, kb_id=kb_id)
    assert db.get_conn().execute("SELECT status FROM ingestion_jobs WHERE id=?", (old,)).fetchone()["status"] == "cancelled"
    assert db.get_conn().execute("SELECT status FROM ingestion_jobs WHERE id=?", (new,)).fetchone()["status"] == "pending"

    db.delete_document(did)
    assert db.get_conn().execute("SELECT status FROM ingestion_jobs WHERE id=?", (new,)).fetchone()["status"] == "cancelled"
    assert jobs.drain() == 0


def test_http_upload_and_reprocess_use_persistent_queue(kb_id, monkeypatch):
    async def _fake_embed(texts, return_usage=False):
        vecs = [[float(len(t) % 7), 1.0, 0.5] for t in texts]
        return (vecs, {"total_tokens": 1}) if return_usage else vecs

    monkeypatch.setattr(providers, "embed_texts", _fake_embed)
    with TestClient(app) as client:
        r = client.post(
            f"/api/documents/upload?kb_id={kb_id}",
            files=[("files", ("q.txt", "持久队列内容".encode("utf-8"), "text/plain"))],
        )
        assert r.status_code == 200
        did = r.json()["doc_ids"][0]
        doc = db.get_document(did)
        assert doc["status"] == "done" and doc["chunk_count"] >= 1
        row = db.get_conn().execute(
            "SELECT * FROM ingestion_jobs WHERE doc_id=? ORDER BY id DESC LIMIT 1", (did,)
        ).fetchone()
        assert row["kind"] == "ingest" and row["status"] == "done" and row["batch_id"]

        r2 = client.post(f"/api/documents/{did}/reprocess")
        assert r2.status_code == 200 and "job_id" in r2.json()
        row2 = db.get_conn().execute(
            "SELECT * FROM ingestion_jobs WHERE doc_id=? ORDER BY id DESC LIMIT 1", (did,)
        ).fetchone()
        assert row2["kind"] == "reprocess" and row2["status"] == "done"

        r3 = client.get("/api/jobs")
        assert r3.status_code == 200 and "ingest" in r3.json()["handlers"]
        assert client.get("/api/health").json()["jobs"]["counts"]["done"] >= 2


async def _fake_embed_switch(texts, return_usage=False):
    vecs = [[9.0, 9.0, 9.0] for _ in texts]
    return (vecs, {"total_tokens": 1}) if return_usage else vecs


def test_reembed_handler_keeps_active_until_all_done(kb_id, monkeypatch):
    monkeypatch.setattr(providers, "embed_texts", _fake_embed_switch)
    d1 = db.insert_document("r1.md", ".md", 10, "", kb_id=kb_id)
    d2 = db.insert_document("r2.md", ".md", 10, "", kb_id=kb_id)
    db.insert_chunks(d1, "old::tag", [(0, "文本一", np.ones(3, dtype=np.float32))])
    db.insert_chunks(d2, "old::tag", [(0, "文本二", np.ones(3, dtype=np.float32))])
    db.set_setting("index.active_embed_tag", "old::tag")

    assert config_snapshots.begin_embedding_transition("new::tag") == 2
    assert config.active_embed_tag(config.get_settings()) == "old::tag"

    # 只执行一个任务：active 不变，检索仍用 old tag
    assert jobs.run_once()["status"] == "done"
    assert config.active_embed_tag(config.get_settings()) == "old::tag"
    assert db.get_conn().execute("SELECT COUNT(*) c FROM chunks WHERE embed_tag='new::tag'").fetchone()["c"] == 1

    assert jobs.drain() == 1
    assert db.get_conn().execute("SELECT COUNT(*) c FROM chunks WHERE embed_tag='new::tag'").fetchone()["c"] == 2
    switched = config_snapshots.complete_embedding_transition()
    assert switched == "new::tag"
    assert config.active_embed_tag(config.get_settings()) == "new::tag"
    assert db.get_setting("index.pending_embed_tag") == ""


def test_worker_thread_real_consumption(kb_id, monkeypatch):
    done = []
    kind = _register_temp("unit_worker", lambda job: done.append(job["id"]), monkeypatch)
    jobs.set_inline(False)
    try:
        jid = jobs.enqueue(kind, kb_id=kb_id)
        assert jobs.start_worker() is True
        deadline = time.time() + 5
        while time.time() < deadline and jid not in done:
            time.sleep(0.05)
        assert jid in done, "后台 worker 应真实消费持久队列"
        row = db.get_conn().execute("SELECT status FROM ingestion_jobs WHERE id=?", (jid,)).fetchone()
        assert row["status"] == "done"
    finally:
        jobs.stop_worker()


def _folder_kb(tmp_path):
    src = tmp_path / "同步源"
    src.mkdir(exist_ok=True)
    kb = db.create_kb("同步库", "", str(src), redaction_policy="off")
    return kb, src


async def _embed_sum(texts, return_usage=False):
    vecs = [[float(sum(ord(c) for c in t) % 97), 1.0, 0.5] for t in texts]
    return (vecs, {"total_tokens": 1}) if return_usage else vecs


def test_scheduler_tick_syncs_add_modify_delete_with_zero_leak(tmp_path, monkeypatch):
    import app.bm25 as bm25
    import app.providers as providers
    import app.scheduler as scheduler

    monkeypatch.setattr(providers, "embed_texts", _embed_sum)
    monkeypatch.setattr(providers, "llm_json", lambda *a, **k: asyncio.sleep(0, result=None))
    kb, src = _folder_kb(tmp_path)
    (src / "a.md").write_text("# 甲\n甲库原始内容 ALPHA_MARK", encoding="utf-8")
    (src / "b.md").write_text("# [[甲]]\n乙库内容 BETA_MARK", encoding="utf-8")

    first = scheduler.tick(force=True)
    assert first["ok"] == 1 and first["enqueued"] == 2
    assert jobs.drain() == 2
    docs = {d["filename"]: d for d in db.list_documents(kb)}
    assert set(docs) == {"a.md", "b.md"}
    assert all(d["status"] == "done" for d in docs.values())
    del_id = docs["b.md"]["id"]
    beta_entity = db.upsert_entity("BETA_ENTITY", "概念")
    alpha_entity = db.upsert_entity("ALPHA_ENTITY", "概念")
    db.add_entity_alias(beta_entity, "BETA_ALIAS")
    db.insert_relation(beta_entity, alpha_entity, "提及", None, del_id)

    # 改 a.md、删 b.md、新增 c.md
    (src / "a.md").write_text("# 甲\n甲库更新内容 GAMMA_MARK", encoding="utf-8")
    (src / "b.md").unlink()
    (src / "c.md").write_text("# 丙\n新增内容 DELTA_MARK", encoding="utf-8")

    second = scheduler.tick(force=True)
    assert second["ok"] == 1 and scheduler.sync_breaches() == []
    assert jobs.drain() == 2
    st = scheduler.status(kb)
    assert st["managed"] is True and st["stats"]["added"] == 1
    assert st["stats"]["updated"] == 1 and st["stats"]["removed"] == 1
    assert st["last_error"] == "" and st["next_run_at"] > st["last_ok_at"]

    # 同步触发的源变更必须写审计 trigger='sync'
    sync_actions = [dict(r) for r in db.get_conn().execute(
        "SELECT action,params FROM audit_log WHERE action IN ('doc.delete','doc.ingest') ORDER BY id"
    ).fetchall()]
    assert any(r["action"] == "doc.delete" and '"trigger": "sync"' in r["params"] for r in sync_actions)
    assert any(r["action"] == "doc.ingest" and '"trigger": "sync"' in r["params"] for r in sync_actions)

    # 五条路径删后不可见
    assert db.get_document(del_id) is None
    assert all(r["doc_id"] != del_id for r in db.get_conn().execute("SELECT doc_id FROM chunks").fetchall())
    fts_hits = bm25.bm25_search("BETA_MARK", top_k=10)
    assert all(r["doc_id"] != del_id for r in fts_hits)
    all_ids, _, all_docs, _ = db.all_vectors(config.active_embed_tag(config.get_settings()))
    assert del_id not in set(int(x) for x in all_docs)
    assert db.search_entities("BETA_ENTITY") == []
    assert db.entity_detail(beta_entity) is None
    assert "BETA_ALIAS" not in [r["alias"] for r in db.get_conn().execute(
        "SELECT alias FROM entity_aliases").fetchall()]
    assert db.note_link_stats()["notes"] == 2
    assert all(r["doc_id"] != del_id for r in db.notes_in_kb())

    # 新内容可检索，旧内容不再命中
    texts = [r["text"] for r in bm25.bm25_search("GAMMA_MARK", top_k=5)]
    assert texts and any("GAMMA_MARK" in t for t in texts)
    assert not any("ALPHA_MARK" in t for t in texts)
    assert any("DELTA_MARK" in t for t in [r["text"] for r in bm25.bm25_search("DELTA_MARK", top_k=5)])


def test_sync_status_sla_breach_and_disabled_tick(tmp_path, monkeypatch):
    import app.scheduler as scheduler

    kb, src = _folder_kb(tmp_path)
    (src / "x.md").write_text("同步内容", encoding="utf-8")
    with TestClient(app) as client:
        status = client.get(f"/api/kbs/{kb}/sync-status").json()
        assert status["sync_type"] == "folder" and status["managed"] is True
        upload_status = client.get(f"/api/kbs/{db.list_kbs()[0]['id']}/sync-status").json()
        assert upload_status["sync_type"] == "none" and upload_status["label"] == "非同步库"
        assert upload_status["breached"] is False

        scheduler.tick(force=True)
        assert scheduler.sync_breaches() == []

        now = time.time()
        db.get_conn().execute(
            "UPDATE sync_state SET last_ok_at=? WHERE kb_id=?", (now - 7200, kb)
        )
        db.get_conn().commit()
        breaches = scheduler.sync_breaches(now=now)
        assert any(b["kb_id"] == kb and "SLA" in b["reason"] for b in breaches)
        assert client.get("/api/health").json()["sync_breaches"]
        assert client.get(f"/api/kbs/{kb}/sync-status").json()["breached"] is True

        db.get_conn().execute(
            "UPDATE sync_state SET last_ok_at=?, last_error='目录不可读' WHERE kb_id=?", (now, kb)
        )
        db.get_conn().commit()
        assert any(b["kb_id"] == kb and b["last_error"] == "目录不可读"
                   for b in scheduler.sync_breaches(now=now))

        cfg = config.get_settings()
        cfg["sync"] = {"enabled": False, "interval_minutes": 15, "freshness_sla_minutes": 60}
        config.set_settings_override(cfg)
        try:
            assert scheduler.tick(now=now)["skipped"] is True
        finally:
            config.set_settings_override(None)


def test_prune_orphan_entities_and_note_links_after_delete(kb_id):
    d1 = db.insert_document("n1.md", ".md", 10, "", kb_id=kb_id)
    d2 = db.insert_document("n2.md", ".md", 10, "", kb_id=kb_id)
    e1 = db.upsert_entity("孤儿实体标记", "概念")
    e2 = db.upsert_entity("保留实体标记", "概念")
    db.add_entity_alias(e1, "孤儿别名")
    db.add_entity_alias(e2, "保留别名")
    e3 = db.upsert_entity("独立实体标记", "概念")
    db.insert_relation(e1, e2, "指向", None, d1)
    db.insert_relation(e3, e2, "引用", None, d2)
    db.set_note_meta(d1, "孤儿笔记", aliases=[], tags=[], frontmatter={})
    db.set_note_meta(d2, "保留笔记", aliases=[], tags=[], frontmatter={})
    db.replace_note_links(d1, [{"target": "保留笔记", "kind": "wikilink", "line_no": 1}])
    db.resolve_note_links(kb_id)

    db.delete_document(d1)
    assert db.prune_orphan_entities() == 0
    assert db.find_entity_by_name("孤儿实体标记") is None
    assert [r["alias"] for r in db.get_conn().execute("SELECT alias FROM entity_aliases").fetchall()] == ["保留别名"]
    assert db.search_entities("孤儿实体标记") == []
    assert db.note_link_stats()["links"] == 0
    assert db.note_backlinks(d2) == []
    assert db.entity_detail(e1) is None
