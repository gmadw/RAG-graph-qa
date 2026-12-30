"""G5/WP5 审计全覆盖核查：必记事件矩阵、12 字段、脱敏、链校验与导出。"""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.providers as providers
import mcp_server as ms
from app import audit, auth, authz, config, config_snapshots, db, jobs, prompts, rag
from app.main import app

EVALS_DIR = os.path.join(os.path.dirname(__file__), "..", "evals")


async def _fake_embed(texts, return_usage=False):
    vecs = [np.ones(8, dtype=np.float32) for _ in texts]
    return (vecs, {"total_tokens": 1}) if return_usage else vecs


async def _fake_llm(messages, stream=False, **kwargs):
    if stream:
        async def gen():
            yield "模型回答 [1]。", None
        return gen()
    return "回答", None


@pytest.fixture
def admin_env(monkeypatch):
    monkeypatch.setattr(providers, "embed_texts", _fake_embed)
    monkeypatch.setattr(rag, "llm_chat", _fake_llm)
    monkeypatch.setattr("app.graph.llm_json", lambda *a, **k: asyncio.sleep(0, result=None))
    auth.set_auth_mode("team")
    admin = auth.setup_first_admin(auth.ensure_setup_token(), "audit_admin", "password123")
    raw, tok = auth.issue_api_token(
        admin["id"], label="admin-token",
        scopes={"kb_ids": "*", "tools": ["*"], "write": True, "admin": True},
    )
    headers = {"Authorization": f"Bearer {raw}"}
    return {"admin": admin, "raw": raw, "token_id": tok["id"], "headers": headers}


def _client_with_headers(headers):
    return TestClient(app, headers=headers)


def test_required_event_matrix_full_coverage(admin_env, monkeypatch):
    """通过真实 HTTP/MCP/业务路径触发 WP5 全部 current 必记事件。"""
    headers = admin_env["headers"]
    admin = admin_env["admin"]

    with TestClient(app) as unauth:
        assert unauth.post("/api/auth/login", json={
            "username": "audit_admin", "password": "password123"}).status_code == 200
        assert unauth.post("/api/auth/logout").status_code == 200

    # kb.create（token 的 kb_ids 是签发时授权快照，建库后重新签发覆盖新库）
    with _client_with_headers(headers) as c0:
        kr = c0.post("/api/kbs", json={"name": "审计库"})
        assert kr.status_code == 200
        kb = kr.json()["id"]
    raw2, _ = auth.issue_api_token(admin["id"], label="admin-full",
                                   scopes={"kb_ids": [kb], "tools": ["*"],
                                           "write": True, "admin": True})
    with _client_with_headers({"Authorization": f"Bearer {raw2}"}) as client:
        # user.create / update / disable
        r = client.post("/api/users", json={"username": "auditor", "password": "password123",
                                            "role": "viewer", "clearance": 1})
        assert r.status_code == 200
        uid = r.json()["id"]
        auth.update_user(uid, disabled=True, actor=admin)
        auth.update_user(uid, disabled=False, actor=admin)

        # token.create / revoke
        tr = client.post("/api/tokens", json={
            "label": "tmp", "scopes": {"kb_ids": "*", "tools": ["*"], "write": False}})
        assert tr.status_code == 200
        client.delete(f"/api/tokens/{tr.json()['id']}")

        # kb.update / acl.update / delete
        assert client.put(f"/api/kbs/{kb}", json={"name": "审计库2"}).status_code == 200
        assert client.put(f"/api/kbs/{kb}/acl", json={"entries": [
            {"principal_type": "user", "principal_id": str(uid), "permission": "read"}]}).status_code == 200

        # doc.upload / ingest / reprocess / graph_rebuild / sensitivity / delete
        up = client.post(f"/api/documents/upload?kb_id={kb}", files=[
            ("files", ("a.txt", "审计测试正文内容".encode("utf-8"), "text/plain"))])
        assert up.status_code == 200
        did = up.json()["doc_ids"][0]
        assert client.post(f"/api/documents/{did}/reprocess").status_code == 200
        assert client.post(f"/api/documents/{did}/graph").status_code == 200
        assert client.patch(f"/api/documents/{did}", json={
            "sensitivity": 2, "reauth_password": "password123",
            "confirm_text": "a.txt"}).status_code == 200
        assert client.post("/api/retrieve-preview", json={"query": "审计", "kb_id": kb,
                                                          "mode": "vector"}).status_code == 200

        def _ask(payload):
            with client.stream("POST", "/api/chat", json=payload) as resp:
                assert resp.status_code == 200
                "\n".join(resp.iter_lines())

        # chat.ask
        _ask({"query": "审计问题", "kb_id": kb, "mode": "vector"})

        # citation.abstain
        cfg = config.get_settings()
        cfg["retrieval"] = {**cfg["retrieval"], "abstain_min_score": 1.1}
        config.set_settings_override(cfg)
        try:
            _ask({"query": "审计拒答", "kb_id": kb, "mode": "vector"})
        finally:
            config.set_settings_override(None)

        # citation.replace：strict_stream + 无引用回答触发抽取式兜底
        async def _uncited_llm(messages, stream=False, **kwargs):
            if stream:
                async def gen():
                    yield "无来源的陈述。", None
                return gen()
            return "无来源的陈述。", None
        monkeypatch.setattr(rag, "llm_chat", _uncited_llm)
        cfg = config.get_settings()
        cfg["citations"] = {**cfg["citations"], "mode": "strict_stream"}
        config.set_settings_override(cfg)
        try:
            _ask({"query": "审计替换", "kb_id": kb, "mode": "vector"})
        finally:
            config.set_settings_override(None)
            monkeypatch.setattr(rag, "llm_chat", _fake_llm)

        # settings.update + audit.retention.update
        assert client.put("/api/settings", json={"sync": {"interval_minutes": 20}}).status_code == 200
        assert client.put("/api/settings", json={"audit": {"retention_days": 400}}).status_code == 200

        # doc.ingest（文件夹来源同步）
        import tempfile
        src = tempfile.mkdtemp(prefix="rgq-audit-src-")
        with open(os.path.join(src, "sync.md"), "w", encoding="utf-8") as f:
            f.write("同步审计内容")
        fk = client.post("/api/kbs", json={"name": "同步审计库", "source_dir": src})
        assert fk.status_code == 200

        # egress.denied：机密库 + 云端端点被代码强制拦截
        cfg = config.get_settings()
        cfg["llm"] = {**cfg["llm"], "base_url": "https://api.example.com/v1", "model": "cloud-x"}
        config.set_settings_override(cfg)
        try:
            blocked = client.post("/api/retrieve-preview",
                                  json={"query": "出域检查", "kb_id": kb, "mode": "vector"})
            assert blocked.status_code == 403
        finally:
            config.set_settings_override(None)

        # audit.export / archive
        month = time.strftime("%Y-%m")
        exp = client.get("/api/audit/export", params={
            "month": month, "reauth_password": "password123"})
        assert exp.status_code == 200
        assert client.post("/api/audit/archive", params={
            "month": month, "reauth_password": "password123"}).status_code == 200

        # acl.denied：viewer 调 admin 接口
        viewer_tok, _ = auth.issue_api_token(
            uid, label="viewer", scopes={"kb_ids": [kb], "tools": ["*"], "write": False})
        assert client.get("/api/users", headers={"Authorization": f"Bearer {viewer_tok}"}).status_code == 403

        assert client.delete(f"/api/documents/{did}").status_code == 200
        assert client.delete(f"/api/kbs/{kb}").status_code == 409
        ar = client.post("/api/approvals", json={
            "request_type": "kb.delete", "payload": {"kb_id": kb},
            "reauth_password": "password123", "confirm_text": "审计库2"})
        assert ar.status_code == 200, ar.text
        assert client.delete(f"/api/kbs/{kb}",
                             params={"approval_id": ar.json()["id"]}).status_code == 200

    # config.rollback
    snap = config_snapshots.snapshot_if_high_risk(
        {"llm": {"model": "old"}}, {"llm": {"model": "new"}}, admin["id"])
    config_snapshots.finalize(snap["id"], passed=False)

    # eval.run / prompt.draft / eval.promote（内部触发 prompt.promote）
    import evals.promote_prompt as pp
    import evals.run_eval as reval
    report = reval.run_suite(os.path.join(EVALS_DIR, "golden", "baseline.jsonl"),
                             limit=1, no_generate=True)
    run_id = report["run_id"]
    db.get_conn().execute("UPDATE eval_runs SET gate_passed=1 WHERE id=?", (run_id,))
    db.get_conn().commit()
    draft = prompts.create_draft("system", "草稿提示词 v2", admin["id"])
    old_argv = sys.argv
    sys.argv = ["promote_prompt.py", "--name", "system",
                "--version", str(draft["version"]), "--run-id", str(run_id)]
    try:
        assert pp.main() == 0
    finally:
        sys.argv = old_argv

    # mcp.<tool>
    def _mcp_call(token, fn, *a, **kw):
        t1, t2 = ms._MCP_TRANSPORT.set("streamable-http"), ms._MCP_AUTH_HEADER.set(f"Bearer {token}")
        try:
            res = fn(*a, **kw)
            return asyncio.run(res) if asyncio.iscoroutine(res) else res
        finally:
            ms._MCP_AUTH_HEADER.reset(t2)
            ms._MCP_TRANSPORT.reset(t1)
    _mcp_call(admin_env["raw"], ms.list_knowledge_bases)

    # rerank.failed：准备两条可召回分块，使 rerank 路径被真正执行
    from app.providers import ProviderError
    rr_doc = db.insert_document("rr.txt", ".txt", 10, "", kb_id=db.list_kbs()[0]["id"])
    db.insert_chunks(rr_doc, config.active_embed_tag(config.get_settings()), [
        (0, "审计重排第一条", np.ones(8, dtype=np.float32)),
        (1, "审计重排第二条", np.ones(8, dtype=np.float32)),
    ])
    async def _fail_rerank(*a, **k):
        raise ProviderError("rerank down")
    monkeypatch.setattr(rag, "rerank", _fail_rerank)
    cfg = config.get_settings()
    cfg["rerank"] = {**cfg["rerank"], "enabled": True, "model": "test-rerank"}
    config.set_settings_override(cfg)
    try:
        asyncio.run(rag.retrieve("审计", mode_override="vector"))
    finally:
        config.set_settings_override(None)

    # job.failed
    def _boom(job):
        raise RuntimeError("故意失败")
    monkeypatch.setitem(jobs._HANDLERS, "audit_fail", _boom)
    jid = jobs.enqueue("audit_fail", max_attempts=1)
    jobs.run_once()
    assert db.get_conn().execute("SELECT status FROM ingestion_jobs WHERE id=?", (jid,)).fetchone()["status"] == "error"

    # approval.expire：构造一条 pending 审批并触发超时回收
    from app import approvals
    with db.write_lock:
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO approvals(request_type,payload,evidence,requested_by,status,required,"
            "created_at,expires_at) VALUES('kb.delete','{}','{}',?,'pending',1,?,?)",
            (admin["id"], time.time(), time.time() + 60),
        )
        conn.commit()
    assert approvals.expire_stale(now=time.time() + 3600) >= 1

    report = audit.coverage_report()
    assert report["missing"] == [], f"缺失必记事件：{report['missing']}"
    assert report["field_errors"] == []
    assert report["sensitive_leaks"] == []
    assert report["chain"]["ok"] is True
    assert report["ok"] is True


def test_audit_query_verify_export_and_tamper(admin_env):
    headers = admin_env["headers"]
    with _client_with_headers(headers) as client:
        r = client.get("/api/audit", params={"action": "auth.setup", "page": 1})
        assert r.status_code == 200 and r.json()["total"] >= 1
        tid = r.json()["events"][0]["trace_id"]
        by_trace = client.get("/api/audit", params={"trace_id": tid}).json()
        assert by_trace["total"] >= 1 and all(e["trace_id"] == tid for e in by_trace["events"])

        verify = client.get("/api/audit/verify").json()
        assert verify["chain"]["ok"] is True and verify["sensitive_leaks"] == []

        month = time.strftime("%Y-%m")
        exp = client.get("/api/audit/export", params={
            "month": month, "reauth_password": "password123"})
        assert exp.status_code == 200
        lines = [json.loads(l) for l in exp.text.strip().splitlines()]
        assert lines[0]["kind"] == "header" and lines[-1]["kind"] == "footer"
        assert lines[-1]["last_entry_hash"] == lines[-2]["entry_hash"]
        assert client.get("/api/audit/export", params={
            "month": "bad", "reauth_password": "password123"}).status_code == 400

    # 篡改检测（绕过触发器直接改文件不可行时，用 PRAGMA 忽略触发器仅用于破坏链）
    conn = db.get_conn()
    orig = conn.execute("SELECT params FROM audit_log WHERE id=2").fetchone()["params"]
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("UPDATE audit_log SET params='{\"tampered\":true}' WHERE id=2")
    conn.commit()
    try:
        bad = audit.verify_chain()
        assert bad["ok"] is False and bad["first_bad_id"] == 2
        with _client_with_headers(headers) as client:
            assert client.get("/api/audit/verify").json()["ok"] is False
    finally:
        conn.execute("DROP TRIGGER audit_log_no_update")
        conn.execute("UPDATE audit_log SET params=? WHERE id=2", (orig,))
        conn.execute("CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log "
                     "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;")
        conn.commit()


def test_audit_fields_sensitive_redaction_and_retention(admin_env):
    headers = admin_env["headers"]
    with _client_with_headers(headers) as client:
        assert client.put("/api/settings", json={"audit": {"retention_days": 30}}).status_code == 400
        assert client.put("/api/settings", json={"audit": {"retention_days": 500}}).status_code == 200
        assert audit.retention_days() == 500
        assert client.put("/api/settings", json={"audit": {"retention_days": 1095}}).status_code == 200

    # 敏感键永不落明文
    audit.audit_event("test.audit.secret", params={
        "api_key": "sk-1234567890abcdef", "password": "hunter2",
        "token": "rgq_1_secret", "nested": {"authorization": "Bearer xyz"},
        "safe": "公开信息",
    })
    row = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='test.audit.secret' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    for raw in ("sk-1234567890abcdef", "hunter2", "rgq_1_secret", "Bearer xyz"):
        assert raw not in row["params"]
    parsed = json.loads(row["params"])
    assert parsed["api_key"] == "***" and parsed["password"] == "***"
    assert parsed["token"] == "***" and parsed["nested"]["authorization"] == "***"
    assert parsed["safe"] == "公开信息"
    assert row["tool"] == "test.audit.secret"
    assert row["trace_id"] and row["policy_version"] and row["app_version"]


def test_coverage_report_detects_missing_events(admin_env, monkeypatch):
    monkeypatch.setitem(audit.REQUIRED_EVENTS, "synthetic.missing.event", "current")
    report = audit.coverage_report()
    assert report["ok"] is False
    assert "synthetic.missing.event" in report["missing"]

    # CLI 严格模式退出码 2，--no-coverage-gate 退出码 0
    env = dict(os.environ, RAG_DATA_DIR=str(db.DATA_DIR))
    cmd = [sys.executable, os.path.join(os.path.dirname(__file__), "..", "scripts", "verify_audit.py")]
    strict = subprocess.run(cmd + ["--json", "--require", "synthetic.missing.event"],
                            env=env, capture_output=True, text=True)
    assert strict.returncode == 2, strict.stdout + strict.stderr
    loose = subprocess.run(cmd + ["--no-coverage-gate", "--json"], env=env,
                           capture_output=True, text=True)
    assert loose.returncode == 0, loose.stdout + loose.stderr
    assert json.loads(loose.stdout)["chain"]["ok"] is True
