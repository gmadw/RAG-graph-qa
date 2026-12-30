"""G0 / WP0：审计基座测试（哈希链、篡改定位、触发器、脱敏、导出、trace_id）。"""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import audit, db
from app.main import app


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """把 db 单例指向临时库，避免污染会话级测试库。"""
    old_path, old_dir = db.DB_PATH, db.DATA_DIR
    old_conn = getattr(db._local, "conn", None)
    new_dir = tmp_path / "data"
    new_dir.mkdir()
    monkeypatch.setattr(db, "DATA_DIR", new_dir)
    monkeypatch.setattr(db, "DB_PATH", new_dir / "app.db")
    if hasattr(db._local, "conn"):
        delattr(db._local, "conn")
    yield new_dir / "app.db"
    conn = getattr(db._local, "conn", None)
    if conn is not None:
        conn.close()
    if old_conn is not None:
        db._local.conn = old_conn
    elif hasattr(db._local, "conn"):
        delattr(db._local, "conn")
    monkeypatch.setattr(db, "DATA_DIR", old_dir)
    monkeypatch.setattr(db, "DB_PATH", old_path)


def test_audit_chain_continuous_and_verify(isolated_db):
    db.init_db()
    ids = [audit.audit_event(f"test.step.{i}", params={"i": i})["id"] for i in range(3)]
    assert ids == [1, 2, 3]
    result = audit.verify_chain()
    assert result["ok"] is True
    assert result["checked"] == 3
    assert result["first_bad_id"] is None
    rows = db.get_conn().execute("SELECT * FROM audit_log ORDER BY id").fetchall()
    assert rows[0]["prev_hash"] == audit.GENESIS_HASH
    assert rows[1]["prev_hash"] == rows[0]["entry_hash"]
    assert rows[2]["prev_hash"] == rows[1]["entry_hash"]
    for row in rows:
        assert len(row["entry_hash"]) == 64
        assert row["policy_version"] == "2026-12-30"
        assert row["app_version"] == audit.APP_VERSION


def test_audit_tamper_detected_at_exact_entry(isolated_db):
    db.init_db()
    for i in range(3):
        audit.audit_event("test.tamper", params={"step": i})
    conn = db.get_conn()
    # 模拟具备文件写权限的攻击者绕过应用层：先删触发器再直接改 params
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("UPDATE audit_log SET params=? WHERE id=2", (json.dumps({"step": 999}),))
    conn.commit()
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log "
        "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;"
    )
    conn.commit()
    result = audit.verify_chain()
    assert result["ok"] is False
    assert result["first_bad_id"] == 2
    assert result["checked"] == 2


def test_audit_triggers_reject_update_and_delete(isolated_db):
    db.init_db()
    audit.audit_event("test.immutable")
    conn = db.get_conn()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE audit_log SET result='tampered' WHERE id=1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM audit_log WHERE id=1")


def test_redact_params_recursive_and_truncated():
    secret = "sk-LIVE-SECRET-0123456789"
    redacted = audit.redact_params({
        "api_key": secret,
        "nested": {"Authorization": "Bearer " + secret, "password": "p", "note": "z" * 900},
        "items": [{"token": "t"}, {"ok": 1}],
        "safe_field": "hello",
    })
    assert redacted["api_key"] == "***"
    assert redacted["nested"]["Authorization"] == "***"
    assert redacted["nested"]["password"] == "***"
    assert len(redacted["nested"]["note"]) == 500
    assert redacted["items"][0]["token"] == "***"
    assert redacted["items"][1] == {"ok": 1}
    assert redacted["safe_field"] == "hello"
    assert secret not in json.dumps(redacted, ensure_ascii=False)


def test_audit_event_never_persists_plaintext_secrets(isolated_db):
    db.init_db()
    secret = "sk-SUPER-SECRET-9999"
    audit.audit_event(
        "settings.update", tool="/api/settings", resource_type="settings",
        params={"llm": {"api_key": secret}, "query": "Q" * 700},
        decision="allow", result="ok",
    )
    row = db.get_conn().execute("SELECT * FROM audit_log").fetchone()
    assert secret not in row["params"]
    assert '"api_key": "***"' in row["params"]
    assert audit.verify_chain()["ok"] is True


def test_audit_twelve_fields_and_jsonl_export(isolated_db, tmp_path):
    db.init_db()
    principal = type("P", (), {"user_id": 7, "username": "alice", "agent_id": "",
                               "delegation_chain": ("user:alice",)})()
    info = audit.audit_event(
        "doc.upload", actor=principal, tool="/api/documents/upload",
        resource_type="document", resource_id=42, kb_id=1,
        params={"filename": "a.md"}, approval_id=3, approver_id=9,
        trace_id="trace_abcdef1234",
    )
    row = dict(db.get_conn().execute("SELECT * FROM audit_log").fetchone())
    for field in ("ts", "actor_user_id", "actor_name", "delegation_chain", "agent_id",
                  "app_version", "tool", "resource_type", "resource_id", "kb_id",
                  "params", "policy_version", "decision", "approval_id", "approver_id",
                  "result", "error", "trace_id", "prev_hash", "entry_hash"):
        assert field in row
    assert row["actor_user_id"] == 7 and row["actor_name"] == "alice"
    assert row["trace_id"] == info["trace_id"] == "trace_abcdef1234"
    assert json.loads(row["delegation_chain"]) == ["user:alice"]

    out = tmp_path / "audit.jsonl"
    assert audit.export_audit_jsonl(out) == 1
    lines = out.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    exported = json.loads(lines[0])
    assert exported["entry_hash"] == row["entry_hash"]
    assert exported["prev_hash"] == row["prev_hash"]


def test_trace_id_middleware_propagates_and_rejects_invalid_header():
    with TestClient(app) as client:
        r = client.put(
            "/api/settings", json={"security": {"policy_version": "2026-12-30"}},
            headers={"X-Trace-Id": "my-trace-12345678"},
        )
        assert r.status_code == 200
        assert r.headers["X-Trace-Id"] == "my-trace-12345678"
        r2 = client.put(
            "/api/settings", json={"security": {"policy_version": "2026-12-30"}},
            headers={"X-Trace-Id": "bad header!"},
        )
        assert r2.status_code == 200
        generated = r2.headers["X-Trace-Id"]
        assert audit.valid_trace_id(generated)
        rows = db.get_conn().execute(
            "SELECT trace_id FROM audit_log WHERE trace_id IN (?,?)",
            ("my-trace-12345678", generated),
        ).fetchall()
        assert len(rows) >= 2
        health = client.get("/api/health")
        assert health.json()["audit"]["chain_ok"] is True
