"""G1 / WP1：MCP 网关身份、作用域、写权限、工具白名单与审计。"""

import asyncio
import json

import httpx
import numpy as np
import pytest

import mcp_server as ms
from app import auth, authz, audit, db
from app.config import embed_tag, get_settings

SECRET = "MCP_SECRET_9F3A"
PUBLIC = "MCP_PUBLIC_7B2C"


async def _fake_embed(texts, return_usage=False):
    vecs = [np.ones(8, dtype=np.float32) for _ in texts]
    if return_usage:
        return vecs, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": True}
    return vecs


async def _fake_llm_json(messages, max_tokens=2048, **kwargs):
    return ["共享实体"], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


@pytest.fixture
def mcp_world(monkeypatch):
    monkeypatch.setattr("app.providers.embed_texts", _fake_embed)
    monkeypatch.setattr(ms.graph, "llm_json", _fake_llm_json)
    auth.set_auth_mode("team")
    admin = auth.setup_first_admin(auth.ensure_setup_token(), "mcp_admin", "password123")
    reader = auth.create_user("mcp_reader", "password123", role="viewer", clearance=2)
    kb1 = db.create_kb("MCP机密库")
    kb2 = db.create_kb("MCP普通库")
    with db.write_lock:
        db.get_conn().executemany(
            "INSERT INTO kb_acl(kb_id,principal_type,principal_id,permission,granted_by,created_at) "
            "VALUES(?,'user',?,'read',?,?)",
            [(kb1, str(admin["id"]), admin["id"], 0),
             (kb2, str(admin["id"]), admin["id"], 0),
             (kb2, str(reader["id"]), admin["id"], 0)],
        )
        db.get_conn().commit()
    authz.invalidate_acl()
    tag = embed_tag(get_settings())
    d1 = db.insert_document("secret.md", ".md", 10, "", kb_id=kb1)
    d2 = db.insert_document("public.md", ".md", 10, "", kb_id=kb2)
    db.insert_chunks(d1, tag, [(0, f"{SECRET} 绝密片段", np.ones(8, dtype=np.float32))])
    db.insert_chunks(d2, tag, [(0, f"{PUBLIC} 公开片段", np.ones(8, dtype=np.float32))])
    e1 = db.upsert_entity(f"{SECRET}实体", "机密")
    e2 = db.upsert_entity("共享实体", "概念")
    db.insert_relation(e1, e2, "关联", None, d1)
    db.insert_relation(e2, e2, "自关联", None, d2)
    return {"admin": admin, "reader": reader, "kb1": kb1, "kb2": kb2, "d1": d1, "d2": d2}


def _raw_token(mcp_world, user_key, scopes, write=False, admin=False):
    p = authz.Principal.from_user_row(mcp_world[user_key], auth_mode="team")
    raw, _ = auth.issue_api_token(
        p.user_id, label=f"{user_key}-token",
        scopes={"kb_ids": scopes, "tools": ["*"], "write": write, "admin": admin},
    )
    return raw


@pytest.fixture
def http_transport():
    """以 streamable-http 传输身份运行工具调用，走完整 _guard 链路。"""
    def enter(token: str | None):
        return (
            ms._MCP_TRANSPORT.set("streamable-http"),
            ms._MCP_AUTH_HEADER.set(f"Bearer {token}" if token else ""),
        )
    return enter


def _with_http(token, fn, *args, **kwargs):
    t1, t2 = (
        ms._MCP_TRANSPORT.set("streamable-http"),
        ms._MCP_AUTH_HEADER.set(f"Bearer {token}" if token else ""),
    )
    try:
        result = fn(*args, **kwargs)
        return asyncio.run(result) if asyncio.iscoroutine(result) else result
    finally:
        ms._MCP_AUTH_HEADER.reset(t2)
        ms._MCP_TRANSPORT.reset(t1)


def test_http_gateway_rejects_missing_and_invalid_bearer(mcp_world):
    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    asgi = ms._McpGatewayASGI(ok_app)
    async def run():
        transport = httpx.ASGITransport(app=asgi)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.post("/mcp", json={"jsonrpc": "2.0", "method": "tools/list", "id": 1})
            r2 = await client.post("/mcp", json={}, headers={"Authorization": "Bearer rgq_999_bogus"})
            r3 = await client.post("/mcp", json={}, headers={"Authorization": "Bearer invalid"})
            return r1, r2, r3

    r1, r2, r3 = asyncio.run(run())
    assert r1.status_code == 401 and r2.status_code == 401 and r3.status_code == 401
    denies = db.get_conn().execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='mcp.http_denied' AND decision='deny'"
    ).fetchone()["c"]
    assert denies >= 3
    assert audit.verify_chain()["ok"] is True


def test_http_gateway_allows_valid_bearer(mcp_world):
    token = _raw_token(mcp_world, "reader", [mcp_world["kb2"]])

    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    asgi = ms._McpGatewayASGI(ok_app)
    async def run():
        transport = httpx.ASGITransport(app=asgi)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post("/mcp", json={}, headers={"Authorization": "Bearer " + token})

    assert asyncio.run(run()).status_code == 200


def test_readonly_token_cannot_delete_and_audit(mcp_world):
    token = _raw_token(mcp_world, "reader", [mcp_world["kb2"]], write=False)
    result = json.loads(_with_http(token, ms.delete_document, mcp_world["d2"], True))
    assert "error" in result
    assert db.get_document(mcp_world["d2"]) is not None
    row = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='mcp.delete_document' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row["decision"] == "deny" and row["result"] == "error"
    assert "admin" in row["error"] or "只读" in row["error"]


def test_tool_whitelist_enforced(mcp_world):
    p = authz.Principal.from_user_row(mcp_world["reader"], auth_mode="team")
    raw, _ = auth.issue_api_token(
        p.user_id, label="narrow",
        scopes={"kb_ids": [mcp_world["kb2"]], "tools": ["search_knowledge"], "write": False},
    )
    allowed = json.loads(_with_http(raw, ms.search_knowledge, "查询"))
    assert "error" not in allowed
    denied = json.loads(_with_http(raw, ms.graph_stats))
    assert "无权调用该工具" in denied["error"]
    row = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='mcp.graph_stats' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row["decision"] == "deny"


def test_admin_token_can_delete_with_confirm(mcp_world):
    token = _raw_token(mcp_world, "admin", [mcp_world["kb2"]], write=True, admin=True)
    no_confirm = json.loads(_with_http(token, ms.delete_document, mcp_world["d2"], False))
    assert "confirm" in no_confirm.get("error", "")
    assert db.get_document(mcp_world["d2"]) is not None
    ok = json.loads(_with_http(token, ms.delete_document, mcp_world["d2"], True))
    assert ok.get("ok") is True
    assert db.get_document(mcp_world["d2"]) is None
    row = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='mcp.delete_document' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row["decision"] == "allow" and row["result"] == "ok"


def test_mcp_search_zero_leak_with_ambient_scope(mcp_world):
    token = _raw_token(mcp_world, "reader", [mcp_world["kb2"]])
    payload = _with_http(token, ms.search_knowledge, "查询")
    assert SECRET not in payload
    assert PUBLIC in payload
    denied = json.loads(_with_http(token, ms.search_knowledge, "查询", mcp_world["kb1"]))
    assert "error" in denied and SECRET not in json.dumps(denied, ensure_ascii=False)
    row = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='mcp.search_knowledge' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row["decision"] == "deny" and row["result"] == "error"


def test_mcp_list_chats_isolates_owners(mcp_world):
    admin = mcp_world["admin"]
    db.create_chat("管理员会话", kb_id=mcp_world["kb1"], user_id=admin["id"])
    token = _raw_token(mcp_world, "reader", [mcp_world["kb2"]])
    payload = json.loads(_with_http(token, ms.list_chats))
    assert payload == [], "普通用户不得通过 MCP 列出他人的会话"
