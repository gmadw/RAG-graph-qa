"""G0：身份双模式、scrypt、setup/login/session/token、AccessScope 与 fail-closed 测试。"""

import time

import pytest
from fastapi.testclient import TestClient

from app import auth, authz, audit, db
from app.main import app


def test_single_mode_default_keeps_full_access():
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["auth_mode"] == "single"
        assert health.json()["db"]["user_version"] == db.SCHEMA_VERSION
        assert health.json()["audit"]["chain_ok"] is True
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["principal"]["role"] == "admin"
        assert me.json()["principal"]["clearance"] == 3
        assert me.json()["scope"]["is_admin"] is True
        assert client.get("/api/kbs").status_code == 200


def test_password_hash_scrypt_salted_and_verified():
    h1 = auth.hash_password("correct horse battery staple")
    h2 = auth.hash_password("correct horse battery staple")
    assert h1.startswith("scrypt$16384$8$1$")
    assert h1 != h2, "不同盐必须产生不同哈希"
    assert auth.verify_password("correct horse battery staple", h1)
    assert not auth.verify_password("wrong password", h1)
    assert not auth.verify_password("correct horse battery staple", "garbage")


def test_team_setup_login_session_and_logout(kb_id):
    auth.set_auth_mode("team")
    with TestClient(app) as client:
        setup = auth.ensure_setup_token()
        assert setup and setup.startswith("rgq_setup_")
        # setup 前所有 API 拒绝，并落拒绝审计
        assert client.get("/api/kbs").status_code == 401
        assert client.get("/api/health").status_code == 200
        deny = db.get_conn().execute(
            "SELECT * FROM audit_log WHERE decision='deny' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert deny["action"] == "acl.denied" and deny["tool"] == "/api/kbs"

        bad = client.post("/api/auth/setup", json={
            "setup_token": "rgq_setup_wrong", "username": "admin1", "password": "password123",
        })
        assert bad.status_code == 403

        ok = client.post("/api/auth/setup", json={
            "setup_token": setup, "username": "admin1", "password": "password123",
        })
        assert ok.status_code == 200
        assert ok.json()["user"]["role"] == "admin"
        assert auth.SESSION_COOKIE in ok.cookies

        # setup token 一次性
        reused = client.post("/api/auth/setup", json={
            "setup_token": setup, "username": "admin2", "password": "password123",
        })
        assert reused.status_code == 403

        assert client.get("/api/auth/me").json()["principal"]["username"] == "admin1"
        assert client.get("/api/users").status_code == 200
        assert client.get("/api/health").json()["setup_required"] is False

        client.post("/api/auth/logout")
        assert client.get("/api/auth/me").status_code == 401
        assert client.get("/api/kbs").status_code == 401

        assert client.post("/api/auth/login", json={
            "username": "admin1", "password": "bad-password",
        }).status_code == 401
        login = client.post("/api/auth/login", json={
            "username": "admin1", "password": "password123",
        })
        assert login.status_code == 200
        assert client.get("/api/users").status_code == 200


def test_expired_session_is_rejected():
    auth.set_auth_mode("team")
    token = auth.ensure_setup_token()
    admin = auth.setup_first_admin(token, "boss", "password123")
    raw, _ = auth.create_session(admin["id"])
    with db.write_lock:
        db.get_conn().execute(
            "UPDATE sessions SET expires_at=? WHERE token_hash=?",
            (time.time() - 10, auth._sha256(raw)),
        )
        db.get_conn().commit()
    assert auth.get_user_by_session(raw) is None


def test_role_matrix_and_token_scopes(kb_id):
    auth.set_auth_mode("team")
    token = auth.ensure_setup_token()
    admin = auth.setup_first_admin(token, "admin1", "password123")
    viewer = auth.create_user("viewer1", "password123", role="viewer", clearance=1)

    # 未授权时 viewer 的 scope 为空集
    vp = authz.Principal.from_user_row(viewer, auth_mode="team")
    assert authz.scope_for(vp).kb_ids == frozenset()
    assert authz.doc_filter_sql(authz.scope_for(vp)) == ("1=0", [])

    # 授权 KB 读权限后可见，并写入 acl_epoch
    with db.write_lock:
        db.get_conn().execute(
            "INSERT INTO kb_acl(kb_id,principal_type,principal_id,permission,granted_by,created_at) "
            "VALUES(?,'user',?,'read',?,?)", (kb_id, str(viewer["id"]), admin["id"], time.time()),
        )
        db.get_conn().commit()
    epoch_before = authz.invalidate_acl()
    vscope = authz.scope_for(vp)
    assert vscope.kb_ids == frozenset({kb_id})
    assert vscope.signature != authz.AccessScope.all().signature

    sql, params = authz.doc_filter_sql(vscope)
    assert "d.kb_id IN (?)" in sql and "d.sensitivity <= ?" in sql
    assert params == [kb_id, 1]

    # API Token：空 kb_ids 绝不解释为全量
    raw_empty, _ = auth.issue_api_token(
        viewer["id"], label="empty", scopes={"kb_ids": [], "tools": ["*"], "write": False}
    )
    p_empty = auth.resolve_api_token(raw_empty)
    assert p_empty is not None
    assert authz.scope_for(p_empty).kb_ids == frozenset()

    # 正常只读 token，Bearer 访问
    raw_ok, _ = auth.issue_api_token(
        viewer["id"], label="reader", scopes={"kb_ids": [kb_id], "tools": ["*"], "write": False}
    )
    with TestClient(app) as client:
        r = client.get("/api/auth/me", headers={"Authorization": "Bearer " + raw_ok})
        assert r.status_code == 200
        assert r.json()["principal"]["agent_id"] == "reader"
        assert r.json()["scope"]["kb_ids"] == [kb_id]
        assert client.get("/api/users", headers={"Authorization": "Bearer " + raw_ok}).status_code == 403
        assert client.get("/api/kbs", headers={"Authorization": "Bearer rgq_999_bogus"}).status_code == 401

    # 撤权即时生效（同一秒）
    with db.write_lock:
        db.get_conn().execute("DELETE FROM kb_acl WHERE kb_id=? AND principal_id=?", (kb_id, str(viewer["id"])))
        db.get_conn().commit()
    assert authz.scope_for(vp).kb_ids == frozenset()
    assert authz.invalidate_acl() == epoch_before + 1

    auth.revoke_api_token(int(raw_ok.split("_")[1]))
    assert auth.resolve_api_token(raw_ok) is None


def test_non_loopback_listen_guard(monkeypatch):
    auth.set_auth_mode("single")
    with pytest.raises(auth.InsecureListenError):
        auth.check_listen_guard("0.0.0.0")
    assert auth.is_loopback_host("127.0.0.1")
    auth.check_listen_guard("localhost")
    monkeypatch.setenv("RAG_ALLOW_INSECURE", "1")
    auth.check_listen_guard("0.0.0.0")
    monkeypatch.delenv("RAG_ALLOW_INSECURE")
    auth.set_auth_mode("team")
    auth.check_listen_guard("0.0.0.0")


def test_write_permission_matrix_enforced(kb_id):
    import io

    auth.set_auth_mode("team")
    admin = auth.setup_first_admin(auth.ensure_setup_token(), "admin1", "password123")
    viewer = auth.create_user("viewer1", "password123", role="viewer", clearance=1)
    editor = auth.create_user("editor1", "password123", role="editor", clearance=2)
    with db.write_lock:
        db.get_conn().executemany(
            "INSERT INTO kb_acl(kb_id,principal_type,principal_id,permission,granted_by,created_at) "
            "VALUES(?,'user',?,'read',?,?)",
            [(kb_id, str(viewer["id"]), admin["id"], time.time()),
             (kb_id, str(editor["id"]), admin["id"], time.time())],
        )
        db.get_conn().commit()
    authz.invalidate_acl()
    assert authz.can_write_kb(authz.Principal.from_user_row(viewer, auth_mode="team"), kb_id) is False
    assert authz.can_write_kb(authz.Principal.from_user_row(editor, auth_mode="team"), kb_id) is False

    with db.write_lock:
        db.get_conn().execute(
            "UPDATE kb_acl SET permission='write' WHERE principal_id=?",
            (str(editor["id"]),),
        )
        db.get_conn().commit()
    authz.invalidate_acl()

    def _client_for(user):
        raw, _ = auth.create_session(user["id"])
        c = TestClient(app)
        c.cookies.set(auth.SESSION_COOKIE, raw)
        return c

    f = ("files", ("a.md", io.BytesIO(b"# hello"), "text/markdown"))
    assert _client_for(viewer).post(f"/api/documents/upload?kb_id={kb_id}", files=[f]).status_code == 403
    assert _client_for(editor).post(f"/api/documents/upload?kb_id={kb_id}", files=[f]).status_code == 200
    did = db.list_documents(kb_id)[0]["id"]
    assert _client_for(viewer).delete(f"/api/documents/{did}").status_code == 403
    assert _client_for(viewer).patch(f"/api/documents/{did}", json={"sensitivity": 0}).status_code == 403
    assert _client_for(editor).patch(f"/api/documents/{did}", json={"sensitivity": 0}).status_code == 403
    assert _client_for(admin).patch(f"/api/documents/{did}", json={"sensitivity": 0}).status_code == 200
    assert _client_for(editor).delete(f"/api/documents/{did}").status_code == 200


def test_scope_for_admin_respects_token_kb_restriction(kb_id):
    auth.set_auth_mode("team")
    admin = auth.setup_first_admin(auth.ensure_setup_token(), "admin1", "password123")
    raw, _ = auth.issue_api_token(
        admin["id"], label="scoped-admin", scopes={"kb_ids": [kb_id], "tools": ["*"], "write": False}
    )
    p = auth.resolve_api_token(raw)
    assert p.is_admin is True
    assert authz.scope_for(p).kb_ids == frozenset({kb_id})
