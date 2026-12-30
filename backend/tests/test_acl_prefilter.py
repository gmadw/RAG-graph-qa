"""G1 核心验收：两库三用户 + 唯一哨兵串，全读路径 0 泄露。

场景：
- KB1（机密库）含一篇 L1 普通文档与一篇 L3 绝密文档，哨兵 SECRET_MARKER_9F3A 只出现在 L3 文档中。
- KB2（普通库）含 PUBLIC_KB2_MARKER。
- A=admin（clearance=3，全库）；B=viewer（clearance=2，仅 KB2）；C=viewer（clearance=1，仅 KB1）。
因此 B 与 C 均不得获得任何哨兵片段；A 应可正常检索到哨兵。
"""

import asyncio
import json
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import auth, authz, db, graph, notes, rag
from app.config import embed_tag, get_settings
from app.main import app

SECRET = "SECRET_MARKER_9F3A"
PUBLIC = "PUBLIC_KB2_MARKER"


async def _fake_embed(texts, return_usage=False):
    vecs = [np.ones(8, dtype=np.float32) for _ in texts]
    if return_usage:
        return vecs, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": True}
    return vecs


async def _fake_llm_json(messages, max_tokens=2048, **kwargs):
    return [SECRET, PUBLIC, "共享实体"], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def _capture_chat(monkeypatch):
    captured = []

    async def fake_llm_chat(messages, stream=False, **kwargs):
        captured.append(json.dumps(messages, ensure_ascii=False))

        async def gen():
            yield "回答内容", None

        if stream:
            return gen()
        return "回答内容", None

    fake_llm_chat.captured = captured
    monkeypatch.setattr(rag, "llm_chat", fake_llm_chat)
    return fake_llm_chat


@pytest.fixture
def world(monkeypatch):
    tag = embed_tag(get_settings())
    monkeypatch.setattr("app.providers.embed_texts", _fake_embed)
    monkeypatch.setattr(graph, "llm_json", _fake_llm_json)
    chat = _capture_chat(monkeypatch)

    auth.set_auth_mode("team")
    admin = auth.setup_first_admin(auth.ensure_setup_token(), "adminA", "password123")
    user_b = auth.create_user("userB", "password123", role="viewer", clearance=2)
    user_c = auth.create_user("userC", "password123", role="viewer", clearance=1)

    kb1 = db.create_kb("机密库 KB1")
    kb2 = db.create_kb("普通库 KB2")

    def grant(uid, kid, perm="read"):
        with db.write_lock:
            db.get_conn().execute(
                "INSERT OR IGNORE INTO kb_acl(kb_id,principal_type,principal_id,permission,granted_by,created_at) "
                "VALUES(?,'user',?,?,?,?)", (kid, str(uid), perm, admin["id"], time.time()),
            )
            db.get_conn().commit()
        authz.invalidate_acl()

    grant(user_b["id"], kb2)
    grant(user_c["id"], kb1)

    # KB1 L1 普通文档：C 可见，无哨兵
    d1 = db.insert_document("kb1_normal.md", ".md", 100, "", kb_id=kb1)
    db.update_document(d1, sensitivity=1)
    db.insert_chunks(d1, tag, [(0, "KB1 普通内容 甲", np.ones(8, dtype=np.float32))])
    shared_eid = db.upsert_entity("共享实体", "概念")
    db.set_note_meta(d1, "共享笔记", aliases=["共享笔记"], tags=["普通"])
    db.replace_note_links(d1, [{"target": "KB2公开笔记", "anchor": "", "display": "",
                                "kind": "wikilink", "context": "普通笔记链接", "line_no": 1}])

    # KB1 L3 绝密文档：C 不可见，哨兵只在此处
    d1_l3 = db.insert_document("kb1_topsecret.md", ".md", 100, "", kb_id=kb1)
    db.update_document(d1_l3, sensitivity=3)
    db.insert_chunks(d1_l3, tag, [(0, f"{SECRET} L3 绝密内容", np.ones(8, dtype=np.float32))])
    secret_eid = db.upsert_entity(f"{SECRET}实体", "机密")
    db.insert_relation(secret_eid, shared_eid, "泄露于", None, d1_l3)
    db.set_note_meta(d1_l3, f"{SECRET}笔记", aliases=[SECRET], tags=["机密"])
    db.replace_note_links(d1_l3, [{"target": "共享笔记", "anchor": "", "display": "",
                                   "kind": "wikilink", "context": f"{SECRET} 反链文本", "line_no": 1}])

    # KB2 普通文档：B 可见
    d2 = db.insert_document("kb2_public.md", ".md", 100, "", kb_id=kb2)
    db.update_document(d2, sensitivity=1)
    db.insert_chunks(d2, tag, [(0, f"{PUBLIC} 乙库内容", np.ones(8, dtype=np.float32))])
    public_eid = db.upsert_entity(f"{PUBLIC}实体", "公开")
    db.insert_relation(public_eid, shared_eid, "属于", None, d2)
    db.set_note_meta(d2, "KB2公开笔记", aliases=[], tags=["公开"])
    db.resolve_note_links(kb1)
    db.resolve_note_links(kb2)

    return {
        "admin": admin, "B": user_b, "C": user_c, "tag": tag, "chat": chat,
        "kb1": kb1, "kb2": kb2,
        "d1": d1, "d1_l3": d1_l3, "d2": d2,
        "secret_entity": secret_eid, "shared_entity": shared_eid, "public_entity": public_eid,
        "grant": grant,
    }


def _client(world, user_key):
    p = authz.Principal.from_user_row(world[user_key], auth_mode="team")
    raw, _ = auth.create_session(p.user_id)
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, raw)
    return client


def _assert_no_secret(payload):
    text = json.dumps(payload, ensure_ascii=False, default=str)
    assert SECRET not in text, f"越权哨兵泄露：{text[:800]}"


def _scope_of(world, key):
    return authz.scope_for(authz.Principal.from_user_row(world[key], auth_mode="team"))


def test_scope_primitives_fail_closed(world):
    s_b = _scope_of(world, "B")
    assert s_b.kb_ids == frozenset({world["kb2"]})
    assert authz.doc_filter_sql(authz.AccessScope.empty()) == ("1=0", [])
    assert authz.narrow_scope(s_b, world["kb1"]).kb_ids == frozenset()
    assert db.all_vectors(world["tag"], scope=authz.AccessScope.empty()) == ([], [], [], None)
    assert db.search_entities(SECRET, scope=s_b) == []
    assert db.graph_data(scope=authz.AccessScope.empty()) == {"nodes": [], "links": [], "categories": []}
    assert db.graph_stats(scope=authz.AccessScope.empty()) == {"entities": 0, "relations": 0}


def test_direct_read_functions_zero_leak(world):
    s_a, s_b, s_c = _scope_of(world, "admin"), _scope_of(world, "B"), _scope_of(world, "C")
    # 先以 A 身份填充向量缓存，再验证 B/C 不会串数据
    assert any(SECRET in t for t in db.all_vectors(world["tag"], scope=s_a)[1])

    for s in (s_b, s_c):
        _assert_no_secret(db.all_vectors(world["tag"], scope=s)[1])
        _assert_no_secret(db.list_documents(scope=s))
        _assert_no_secret(db.search_entities(SECRET, scope=s))
        _assert_no_secret(db.search_entities("共享实体", scope=s))
        _assert_no_secret(db.graph_data(scope=s))
        _assert_no_secret(db.graph_stats(scope=s))
        _assert_no_secret(db.top_entity_ids(scope=s))
        _assert_no_secret(db.entity_detail(world["secret_entity"], scope=s))
        _assert_no_secret(db.entity_evidence(world["secret_entity"], scope=s))
        _assert_no_secret(db.notes_in_kb(scope=s))
        _assert_no_secret(db.note_link_stats(scope=s))
        _assert_no_secret(db.unresolved_links(scope=s))
        _assert_no_secret(notes.context_for_chunks([{"doc_id": world["d1_l3"]}], scope=s))
        _assert_no_secret(db.note_backlinks(world["d1_l3"], scope=s))
        _assert_no_secret(db.note_outlinks(world["d1_l3"], scope=s))
    # A 缓存仍然完好
    assert any(SECRET in t for t in db.all_vectors(world["tag"], scope=s_a)[1])
    # C 可读 KB1 的 L1 文档，但看不到 L3 文档
    c_doc_ids = {d["id"] for d in db.list_documents(scope=s_c)}
    assert world["d1"] in c_doc_ids and world["d1_l3"] not in c_doc_ids
    # B 可见自己的 KB2 数据（不是简单全空）
    assert any(PUBLIC in t for t in db.all_vectors(world["tag"], scope=s_b)[1])


@pytest.mark.parametrize("mode", ["vector", "graph", "hybrid", "graph_read", "insights"])
def test_rag_retrieve_all_modes_zero_leak(world, mode):
    for key in ("B", "C"):
        s = _scope_of(world, key)
        chunks, gctx, _aux, _web = asyncio.run(rag.retrieve("查询", mode_override=mode, scope=s))
        _assert_no_secret(chunks)
        _assert_no_secret(gctx)
    chunks_a, gctx_a, _, _ = asyncio.run(rag.retrieve("查询", mode_override=mode, scope=_scope_of(world, "admin")))
    assert any(SECRET in c["text"] for c in chunks_a) or any(SECRET in t for t in gctx_a.get("triples", []))


@pytest.mark.parametrize("mode", ["vector", "graph", "hybrid", "graph_read", "insights"])
def test_http_retrieve_preview_and_chat_prompt_zero_leak(world, mode):
    captured = world["chat"].captured
    captured.clear()
    client_b = _client(world, "B")
    preview = client_b.post("/api/retrieve-preview", json={"query": "查询", "mode": mode})
    assert preview.status_code == 200
    _assert_no_secret(preview.json())
    # 显式无权 kb_id 返回 404，不返回其他库内容
    denied = client_b.post("/api/retrieve-preview", json={
        "query": "查询", "mode": mode, "kb_id": world["kb1"],
    })
    assert denied.status_code == 404
    _assert_no_secret(denied.json())

    with client_b.stream("POST", "/api/chat", json={
        "query": "查询", "mode": mode, "kb_id": world["kb2"],
    }) as resp:
        assert resp.status_code == 200
        body = "\n".join(resp.iter_lines())
    _assert_no_secret(body)
    assert captured, "应捕获到实际发送给 LLM 的提示词"
    for prompt in captured:
        assert SECRET not in prompt, "越权哨兵进入 prompt"
    assert PUBLIC in captured[-1], "合法库内容应正常进入 prompt"


def test_http_graph_notes_documents_zero_leak(world):
    client_b = _client(world, "B")
    endpoints = [
        ("/api/documents", {}),
        (f"/api/documents?kb_id={world['kb1']}", {}),
        ("/api/graph", {}),
        ("/api/graph/stats", {}),
        ("/api/graph/read", {"params": {"q": SECRET}}),
        (f"/api/graph/entity/{world['secret_entity']}", {}),
        ("/api/notes", {}),
        (f"/api/notes/{world['d1_l3']}/backlinks", {}),
        ("/api/kbs", {}),
    ]
    for url, kw in endpoints:
        r = client_b.get(url, **kw)
        assert r.status_code < 500, f"{url} 出错：{r.text[:300]}"
        _assert_no_secret(r.json())
    assert client_b.get(f"/api/graph/entity/{world['secret_entity']}").status_code == 404


def test_revoke_acl_instant_and_empty_scope_never_falls_back(world):
    client_b = _client(world, "B")
    assert len(client_b.get("/api/documents").json()) == 1
    with db.write_lock:
        db.get_conn().execute("DELETE FROM kb_acl WHERE kb_id=?", (world["kb2"],))
        db.get_conn().commit()
    # 同一秒生效，空权限为空结果而不是全量
    assert client_b.get("/api/documents").json() == []
    assert client_b.get("/api/graph").json()["nodes"] == []
    assert client_b.get("/api/kbs").json() == []
    pv = client_b.post("/api/retrieve-preview", json={"query": "查询", "mode": "vector"})
    assert pv.status_code == 200
    _assert_no_secret(pv.json())
    assert pv.json()["chunks"] == []
    gr = client_b.get("/api/graph/read", params={"q": "查询"})
    assert gr.status_code == 200 and gr.json()["stats"] == {"entities": 0, "relations": 0}


def test_chat_history_ownership_enforced(world):
    client_a = _client(world, "admin")
    with client_a.stream("POST", "/api/chat", json={"query": "正常问题", "kb_id": world["kb1"]}) as resp:
        assert resp.status_code == 200
        body = "\n".join(resp.iter_lines())
    chat_id = json.loads([l for l in body.splitlines() if l.startswith("data:")][0][6:])["chat_id"]
    client_b = _client(world, "B")
    assert client_b.get(f"/api/chats/{chat_id}/messages").status_code == 404
    assert client_b.delete(f"/api/chats/{chat_id}").status_code == 404
    assert client_b.get("/api/chats").json() == []
