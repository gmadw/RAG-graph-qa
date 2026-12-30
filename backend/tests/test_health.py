"""G5/WP5 聚合健康检查、日指标与漂移监控（含自动回滚）。"""

import datetime
import json
import time

from fastapi.testclient import TestClient

from app import audit, config, db, monitor
from app.main import app


def test_health_aggregate_fields_and_no_sensitive_names(kb_id):
    with TestClient(app) as client:
        body = client.get("/api/health").json()
    for key in ("version", "auth_mode", "db", "scheduler", "sync", "index",
                "evals", "audit", "egress", "citations", "monitor", "jobs",
                "sync_breaches", "authority", "setup_required"):
        assert key in body, key
    assert body["db"]["wal"] in ("wal", "delete", "truncate", "persist", "memory")
    assert body["egress"]["local_ready"] is True
    assert "provider_class" in body["egress"]
    assert body["scheduler"]["jobs_pending"] == 0
    assert isinstance(body["monitor"]["degraded"], bool)
    assert body["audit"]["chain_ok"] is True
    # 免登录聚合状态不含知识库/文件名
    assert "非同步库" not in json.dumps(body, ensure_ascii=False)
    assert body.get("probe_1") is None


def test_aggregate_daily_from_retrieval_logs_and_verifications(kb_id):
    now = time.time()
    day = datetime.datetime.now().strftime("%Y-%m-%d")
    conn = db.get_conn()
    conn.executemany(
        "INSERT INTO retrieval_logs(ts,user_id,kb_id,mode,query_hash,top_docs,top_scores,"
        "rerank_docs,latency_ms,trace_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        [(now, None, kb_id, "vector", "h1", "[1,2]", "[0.8,0.6,0.4]", "[1,2,3]", 120, "t1"),
         (now, None, kb_id, "vector", "h2", "[3]", "[0.2]", "[]", 280, "t2")],
    )
    audit.audit_event("chat.ask", params={"mode": "vector"})
    audit.audit_event("citation.abstain", params={"reason": "low_relevance"})
    did = db.insert_document("v.md", ".md", 10, "", kb_id=kb_id)
    chat_id = db.create_chat("测试会话", kb_id=kb_id)
    mid = db.add_message(chat_id, "assistant", "回答", [])
    conn.execute("INSERT INTO message_verifications(message_id,passed,mode,report,created_at) "
                 "VALUES(?,?,?,?,?)", (mid, 1, "warn", "{}", now))
    conn.commit()

    metrics = monitor.aggregate_daily(day)
    assert metrics["retrieval_count"] == 2
    assert metrics["top5_mean_score"] == 0.4  # ((0.8+0.6+0.4)/3 + 0.2)/2
    assert metrics["p95_latency_ms"] == 280
    assert metrics["abstention_rate"] == 1.0
    assert metrics["citation_support_rate"] == 1.0
    saved = {r["metric"]: r["value"] for r in conn.execute(
        "SELECT metric,value FROM daily_metrics WHERE day=?", (day,)
    ).fetchall()}
    assert saved["top5_mean_score"] == 0.4 and saved["p95_latency_ms"] == 280


def test_drift_detects_recall_drop_and_auto_rolls_back_config():
    cfg = config.get_settings()
    now = time.time()
    # 三次评测：连续两次下降 >2pp
    conn = db.get_conn()
    conn.executemany(
        "INSERT INTO eval_runs(kind,dataset,metrics,gate_passed,created_at,finished_at) "
        "VALUES('golden','synth',?,1,?,?)",
        [(json.dumps({"recall_at_6": 0.90}), now - 300, now - 300),
         (json.dumps({"recall_at_6": 0.86}), now - 200, now - 200),
         (json.dumps({"recall_at_6": 0.81}), now - 100, now - 100)],
    )
    assert "llm" in cfg
    snap = {"llm": {**cfg["llm"], "model": "old-model"}}
    conn.execute(
        "INSERT INTO config_snapshots(section,before_json,after_json,status,resolved_at) "
        "VALUES('llm',?,?,'active',?)",
        (json.dumps(snap), json.dumps({"llm": {"model": "new-model"}}), now - 50),
    )
    conn.commit()

    st = monitor.drift_status(now)
    assert st["degraded"] is True
    assert any("recall@6" in s for s in st["signals"])
    assert st["auto_rolled_back"]
    assert db.get_conn().execute(
        "SELECT status FROM config_snapshots ORDER BY id DESC LIMIT 1"
    ).fetchone()["status"] == "rolled_back"
    assert config.get_settings()["llm"]["model"] == "old-model"
    assert db.get_conn().execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='config.auto_rollback'"
    ).fetchone()["c"] >= 1
    assert db.get_conn().execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='monitor.drift'"
    ).fetchone()["c"] >= 1
    assert audit.verify_chain()["ok"] is True


def test_drift_detects_job_failure_burst_and_low_citation_support(kb_id):
    for _ in range(4):
        audit.audit_event("job.failed", result="error", error="模拟失败")
    st = monitor.drift_status()
    assert st["degraded"] is True and any("任务失败" in s for s in st["signals"])

    # 清除失败信号后检查引用支持率规则
    with db.write_lock:
        conn = db.get_conn()
        conn.execute("DROP TRIGGER audit_log_no_update")
        conn.execute("UPDATE audit_log SET ts=? WHERE action='job.failed'", (time.time() - 90000,))
        conn.execute("CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log "
                     "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;")
        conn.commit()
    day = datetime.datetime.now().strftime("%Y-%m-%d")
    chat_id = db.create_chat("测试会话", kb_id=kb_id)
    mid = db.add_message(chat_id, "assistant", "回答", [])
    db.get_conn().execute("INSERT INTO message_verifications(message_id,passed,mode,report,created_at) "
                          "VALUES(?,?,?,?,?)", (mid, 0, "warn", "{}", time.time()))
    db.get_conn().commit()
    monitor.aggregate_daily(day)
    st2 = monitor.drift_status()
    assert st2["degraded"] is True and any("引用支持率" in s for s in st2["signals"])


def test_daily_tick_is_idempotent():
    first = monitor.daily_tick()
    second = monitor.daily_tick()
    assert first["skipped"] is False
    assert second["skipped"] is True
