"""G5/WP5 审批与分级放权：双人审批、复认证、一次性消费、参数绑定与 L3 自动降级。"""

import asyncio
import json
import os
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.providers as providers
from app import approvals, audit, auth, authz, authority, db, scheduler
from app.main import app

PASSWORD = "password123"


async def _fake_embed(texts, return_usage=False):
    vecs = [np.ones(8, dtype=np.float32) for _ in texts]
    return (vecs, {"total_tokens": 1}) if return_usage else vecs


@pytest.fixture
def team_admins(monkeypatch):
    monkeypatch.setattr(providers, "embed_texts", _fake_embed)
    auth.set_auth_mode("team")
    a1 = auth.setup_first_admin(auth.ensure_setup_token(), "admin_one", PASSWORD)
    db.set_setting("security.dual_approval", True)
    return a1


def _admin_client(user):
    raw, _ = auth.issue_api_token(
        user["id"], label="admin",
        scopes={"kb_ids": "*", "tools": ["*"], "write": True, "admin": True},
    )
    return TestClient(app, headers={"Authorization": f"Bearer {raw}"}), raw


def _refresh_token(client, user):
    """API Token 的 kb_ids 为签发时快照（G1 fail-closed），新建库后需重新签发。"""
    raw, _ = auth.issue_api_token(
        user["id"], label="admin",
        scopes={"kb_ids": "*", "tools": ["*"], "write": True, "admin": True},
    )
    client.headers["Authorization"] = f"Bearer {raw}"
    return raw


def test_dual_approval_self_reject_two_approvers_and_one_time_consume(team_admins):
    a1 = team_admins
    a2 = auth.create_user("admin_two", PASSWORD, role="admin", clearance=3)
    payload = {"target": "kb", "kb_id": 1}
    req = approvals.request("kb.delete", payload, requested_by=a1,
                            reauth_password=PASSWORD, confirm_text="yes", expected_confirm="yes")
    assert req["status"] == "pending" and req["required"] == 2
    assert approvals.get(req["id"])["payload_hash"] == approvals.payload_digest(payload)

    with pytest.raises(PermissionError, match="禁止自审"):
        approvals.decide(req["id"], approver=a1, approve=True)
    first = approvals.decide(req["id"], approver=a2, approve=True)
    assert first["status"] == "pending" and first["approver_1"] == a2["id"]
    with pytest.raises(PermissionError, match="不可重复批准"):
        approvals.decide(req["id"], approver=a2, approve=True)

    a3 = auth.create_user("admin_three", PASSWORD, role="admin", clearance=3)
    second = approvals.decide(req["id"], approver=a3, approve=True)
    assert second["status"] == "approved" and second["approver_2"] == a3["id"]

    with pytest.raises(PermissionError, match="参数被修改"):
        approvals.consume(req["id"], request_type="kb.delete",
                          payload={"target": "kb", "kb_id": 2}, actor=a1)
    with pytest.raises(PermissionError, match="类型"):
        approvals.consume(req["id"], request_type="audit.export", payload=payload, actor=a1)

    assert approvals.consume(req["id"], request_type="kb.delete", payload=payload, actor=a1)["status"] == "approved"
    assert approvals.get(req["id"])["status"] == "used"
    with pytest.raises(PermissionError, match="审批未通过或已使用"):
        approvals.consume(req["id"], request_type="kb.delete", payload=payload, actor=a1)

    actions = [r["action"] for r in db.get_conn().execute("SELECT action FROM audit_log ORDER BY id")]
    for ev in ("approval.reauth", "approval.request", "approval.decide", "approval.consume"):
        assert ev in actions
    assert audit.verify_chain()["ok"] is True


def test_expire_reject_reauth_and_single_admin_degrade(team_admins):
    a1 = team_admins
    with pytest.raises(PermissionError):
        approvals.verify_reauth(a1, "wrong", "yes", "yes")
    with pytest.raises(PermissionError):
        approvals.verify_reauth(a1, PASSWORD, "no", "yes")
    deny = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='approval.reauth' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert deny["decision"] == "deny"

    # 双人模式待批超时
    req = approvals.request("kb.delete", {"kb_id": 1}, requested_by=a1,
                            reauth_password=PASSWORD, confirm_text="yes", expected_confirm="yes",
                            ttl=60)
    assert approvals.expire_stale(now=time.time() + 3600) >= 1
    assert approvals.get(req["id"])["status"] == "expired"
    with pytest.raises(PermissionError, match="审批未通过或已使用"):
        approvals.consume(req["id"], request_type="kb.delete", payload={"kb_id": 1})

    # 单管理员降级：复认证 + 证据包 + 审计替代第二人
    db.set_setting("security.dual_approval", False)
    degraded = approvals.request("kb.delete", {"kb_id": 1}, requested_by=a1,
                                 reauth_password=PASSWORD, confirm_text="yes", expected_confirm="yes")
    assert degraded["status"] == "approved" and degraded["required"] == 1
    assert degraded["approver_1"] == a1["id"]
    decide_row = db.get_conn().execute(
        "SELECT params FROM audit_log WHERE action='approval.decide' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert '"degraded": true' in decide_row["params"]
    approvals.consume(degraded["id"], request_type="kb.delete", payload={"kb_id": 1}, actor=a1)
    assert [r["action"] for r in db.get_conn().execute(
        "SELECT action FROM audit_log ORDER BY id")].count("approval.expire") >= 1
    assert audit.verify_chain()["ok"] is True


def test_high_risk_http_routes_enforce_approval_and_evidence(team_admins):
    a1 = team_admins
    db.set_setting("security.dual_approval", False)
    client, raw = _admin_client(a1)
    with client:
        kr = client.post("/api/kbs", json={"name": "高危库"})
        assert kr.status_code == 200
        kb = kr.json()["id"]
        _refresh_token(client, a1)
        up = client.post(f"/api/documents/upload?kb_id={kb}", files=[
            ("files", ("d.txt", "内容".encode("utf-8"), "text/plain"))])
        did = up.json()["doc_ids"][0]

        # 无 approval_id：删库 409
        assert client.delete(f"/api/kbs/{kb}").status_code == 409
        # 复认证错误：403
        ar = client.post("/api/approvals", json={
            "request_type": "kb.delete", "payload": {"kb_id": kb},
            "reauth_password": "bad", "confirm_text": "高危库"})
        assert ar.status_code == 403

        # 正确复认证 + 服务端推导确认串（库名）
        ar = client.post("/api/approvals", json={
            "request_type": "kb.delete", "payload": {"kb_id": kb},
            "reauth_password": PASSWORD, "confirm_text": "高危库"})
        assert ar.status_code == 200, ar.text
        aid = ar.json()["id"]
        ev = json.loads(ar.json()["evidence"])
        assert ev["documents"] == 1 and ev["backup_path"] and ev["rollback"]

        # 携带 approval_id 删库成功；再次使用被拒
        assert client.delete(f"/api/kbs/{kb}", params={"approval_id": aid}).status_code == 200
        assert client.delete(f"/api/kbs/{kb}", params={"approval_id": aid}).status_code == 404

        # L2/L3 密级、ACL admin 授权、审计导出复认证
        kb2 = client.post("/api/kbs", json={"name": "密级库"}).json()["id"]
        _refresh_token(client, a1)
        up2 = client.post(f"/api/documents/upload?kb_id={kb2}", files=[
            ("files", ("e.txt", "内容".encode("utf-8"), "text/plain"))])
        did2 = up2.json()["doc_ids"][0]
        assert client.patch(f"/api/documents/{did2}", json={"sensitivity": 2}).status_code == 409
        # 单篇复认证直接通过审批并落地
        assert client.patch(f"/api/documents/{did2}", json={
            "sensitivity": 2, "reauth_password": PASSWORD, "confirm_text": "e.txt"}).status_code == 200
        assert db.get_document(did2)["sensitivity"] == 2

        assert client.put(f"/api/kbs/{kb2}/acl", json={"entries": [
            {"principal_type": "user", "principal_id": str(a1["id"]), "permission": "admin"}]}).status_code == 409
        assert client.put(f"/api/kbs/{kb2}/acl", json={"entries": [
            {"principal_type": "user", "principal_id": str(a1["id"]), "permission": "admin"}],
            "reauth_password": PASSWORD, "confirm_text": "密级库"}).status_code == 200

        month = time.strftime("%Y-%m")
        assert client.get("/api/audit/export", params={"month": month}).status_code == 403
        assert client.get("/api/audit/export", params={
            "month": month, "reauth_password": PASSWORD}).status_code == 200

        # 批量删除 >10 篇触发审批
        ids = []
        for i in range(11):
            r = client.post(f"/api/documents/upload?kb_id={kb2}", files=[
                ("files", (f"b{i}.txt", f"内容{i}".encode("utf-8"), "text/plain"))])
            ids.extend(r.json()["doc_ids"])
        assert client.post("/api/documents/batch-delete", json={"doc_ids": ids}).status_code == 409
        assert client.post("/api/documents/batch-delete", json={
            "doc_ids": ids, "reauth_password": PASSWORD,
            "confirm_text": f"删除{len(ids)}篇文档"}).status_code == 200

        approvals_list = client.get("/api/approvals").json()
        assert len(approvals_list) >= 4
        assert client.get("/api/health").json()["authority"]["dual_approval"] is False


def test_l3_managed_auto_downgrade_and_restore(team_admins, tmp_path):
    src = tmp_path / "托管源"
    src.mkdir()
    (src / "a.md").write_text("托管内容", encoding="utf-8")
    kb = db.create_kb("托管库", "", str(src))
    assert authority.l3_status()["managed"] is True

    # 24h 内超过 3 次 job.failed → 自动降级，托管 tick 跳过自动同步
    for _ in range(4):
        audit.audit_event("job.failed", result="error", error="模拟任务连续失败")
    st = authority.l3_status()
    assert st["managed"] is False and st["job_failed_24h"] == 4
    with pytest.raises(PermissionError, match="自动降级"):
        authority.guard_managed_action("scheduler.sync")
    skipped = scheduler.tick()
    assert skipped["skipped"] is True and skipped["l3_managed"] is False
    assert db.get_conn().execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='authority.l3_downgrade'"
    ).fetchone()["c"] >= 1

    # 失败记录超出 24h 窗口后恢复托管（测试模拟时间流逝，需按真实算法重签哈希链）
    with db.write_lock:
        conn = db.get_conn()
        conn.execute("DROP TRIGGER audit_log_no_update")
        conn.execute("UPDATE audit_log SET ts=? WHERE action='job.failed'", (time.time() - 90000,))
        prev = audit.GENESIS_HASH
        for row in conn.execute("SELECT * FROM audit_log ORDER BY id").fetchall():
            entry = dict(row)
            entry["prev_hash"] = prev
            entry["entry_hash"] = audit._entry_hash(entry)
            conn.execute("UPDATE audit_log SET prev_hash=?, entry_hash=? WHERE id=?",
                         (entry["prev_hash"], entry["entry_hash"], entry["id"]))
            prev = entry["entry_hash"]
        conn.execute("CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log "
                     "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;")
        conn.commit()
    assert authority.check_managed()["managed"] is True
    assert db.get_conn().execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='authority.l3_restore'"
    ).fetchone()["c"] >= 1
    assert audit.verify_chain()["ok"] is True
