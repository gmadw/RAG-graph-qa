import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx

import mcp_server
from app import auth, authz, audit, db, documents, graph, graph_context, rag


EXPECTED_TOOLS = {
    "list_knowledge_bases",
    "create_knowledge_base",
    "update_knowledge_base",
    "delete_knowledge_base",
    "list_directories",
    "list_supported_files",
    "scan_knowledge_base_source",
    "list_documents",
    "get_document_status",
    "get_document_chunks",
    "ingest_document",
    "ingest_documents",
    "ingest_text",
    "reprocess_document",
    "rebuild_document_graph",
    "delete_document",
    "search_knowledge",
    "ask_knowledge",
    "graph_stats",
    "graph_data",
    "graph_search",
    "read_graph",
    "graph_insights",
    "search_entities",
    "entity_detail",
    "list_notes",
    "note_links",
    "note_context",
    "relink_notes",
    "list_chats",
    "get_chat_messages",
    "delete_chat",
    "submit_feedback",
    "get_runtime_settings",
    "update_runtime_settings",
    "list_model_presets",
    "test_model_section",
    "list_models",
}


def _json(tool_result):
    return json.loads(tool_result)


def test_mcp_registers_full_toolset():
    names = {tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())}
    assert EXPECTED_TOOLS <= names


def test_list_knowledge_bases_tool(kb_id):
    payload = _json(mcp_server.list_knowledge_bases())
    assert any(kb["id"] == kb_id for kb in payload)


def test_ingest_text_runs_document_pipeline(kb_id, monkeypatch):
    async def fake_process(doc_id, build_graph=None):
        db.update_document(
            doc_id, status="done", stage="", chunk_count=1, triple_count=0
        )

    async def fake_post_graph(doc_id):
        return {"aliases_merged": 0, "entities_described": 0, "relations_completed": 0}

    monkeypatch.setattr(documents, "process_document", fake_process)
    monkeypatch.setattr(mcp_server, "_post_graph_tasks", fake_post_graph)
    monkeypatch.setattr(mcp_server, "_finalize_notes", lambda _kb: {"note_edges": 0})

    payload = _json(
        asyncio.run(
            mcp_server.ingest_text(
                "Agent 笔记", "这是智能体写入的正文。", kb_id=kb_id, build_graph=False
            )
        )
    )
    assert payload["status"] == "done"
    assert payload["filename"] == "Agent 笔记.md"
    assert payload["chunk_count"] == 1
    assert db.get_document(payload["doc_id"])["filename"] == "Agent 笔记.md"


def test_ingest_document_duplicate_is_skipped(kb_id, tmp_path, monkeypatch):
    source = tmp_path / "sample.txt"
    source.write_text("重复导入测试", encoding="utf-8")

    async def fake_process(doc_id, build_graph=None):
        db.update_document(doc_id, status="done", stage="", chunk_count=1)

    async def fake_post_graph(doc_id):
        return {}

    monkeypatch.setattr(documents, "process_document", fake_process)
    monkeypatch.setattr(mcp_server, "_post_graph_tasks", fake_post_graph)
    monkeypatch.setattr(mcp_server, "_finalize_notes", lambda _kb: {"note_edges": 0})

    first = _json(
        asyncio.run(
            mcp_server.ingest_document(
                str(source), kb_id=kb_id, build_graph=False
            )
        )
    )
    second = _json(
        asyncio.run(
            mcp_server.ingest_document(
                str(source), kb_id=kb_id, build_graph=False
            )
        )
    )
    assert first["status"] == "done"
    assert second["status"] == "skipped"
    assert second["existing_doc_id"] == first["doc_id"]


def test_ingest_document_rejects_unsupported_type(kb_id, tmp_path):
    source = tmp_path / "payload.exe"
    source.write_bytes(b"not a document")
    payload = _json(
        asyncio.run(mcp_server.ingest_document(str(source), kb_id=kb_id))
    )
    assert "不支持的文件类型" in payload["error"]


def test_search_knowledge_tool_clips_evidence(monkeypatch):
    async def fake_retrieve(
        query, mode_override=None, kb_id=None, web=False, history=None
    ):
        chunks = [{"chunk_id": 1, "text": "证据" * 2000, "score": 0.9}]
        graph_ctx = {"entities": [], "triples": [], "narrative": "", "notes": ""}
        return chunks, graph_ctx, {"total_tokens": 0}, {"enabled": False}

    monkeypatch.setattr(rag, "retrieve", fake_retrieve)
    payload = _json(
        asyncio.run(mcp_server.search_knowledge("测试检索", max_chars=120))
    )
    assert payload["query"] == "测试检索"
    assert payload["refs"]
    assert len(payload["refs"][0]["text"]) <= 121
    assert payload["refs"][0]["text"].endswith("…")


def test_ask_knowledge_can_persist_chat(kb_id, monkeypatch):
    async def fake_answer(
        query,
        history,
        mode_override=None,
        kb_id=None,
        web=False,
        reasoning=None,
    ):
        yield {
            "event": "meta",
            "data": {"refs": [{"n": 1, "text": "证据"}], "notes": ""},
        }
        yield {"event": "delta", "data": {"text": "答案"}}
        yield {"event": "stats", "data": {"total_tokens": 12}}
        yield {"event": "done", "data": {}}

    monkeypatch.setattr(rag, "answer_stream_events", fake_answer)
    payload = _json(
        asyncio.run(mcp_server.ask_knowledge("测试问答", kb_id=kb_id, persist=True))
    )
    assert payload["answer"] == "答案"
    assert payload["chat_id"] > 0
    assert payload["message_id"] > 0
    messages = db.get_messages(payload["chat_id"])
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[1]["refs"] == [{"n": 1, "text": "证据"}]


def test_graph_tools_expose_relations_and_insights(monkeypatch):
    async def fake_graph_search(query, hops=2, top_k=8, kb_id=None):
        return {
            "entities": ["实体A"],
            "triples": ["实体A --关系--> 实体B"],
            "chunks": [{"chunk_id": 1, "doc_id": 2, "score": 1.0, "text": "证据"}],
            "usage": {"total_tokens": 3},
        }

    async def fake_read_graph(query="", kb_id=None, hops=2, max_chunks=6):
        return {
            "narrative": "图谱解读",
            "entities": ["实体A"],
            "paths": [{"text": "实体A -> 实体B"}],
            "communities": [],
            "cards": [],
            "triples": ["实体A --关系--> 实体B"],
            "chunks": [],
            "stats": {"entities": 2, "relations": 1},
            "usage": None,
        }

    async def fake_insights(query="", hops=2, top_k=8, kb_id=None):
        return {
            "entities": ["实体A"],
            "triples": ["实体A --关系--> 实体B"],
            "chunks": [{"text": "核心实体洞察"}],
            "usage": None,
        }

    monkeypatch.setattr(graph, "graph_search", fake_graph_search)
    monkeypatch.setattr(graph_context, "read_graph", fake_read_graph)
    monkeypatch.setattr(graph, "graph_insights", fake_insights)

    search_payload = _json(asyncio.run(mcp_server.graph_search("实体A")))
    read_payload = _json(asyncio.run(mcp_server.read_graph("实体A")))
    insight_payload = _json(asyncio.run(mcp_server.graph_insights("实体A")))

    assert search_payload["triples"] == ["实体A --关系--> 实体B"]
    assert read_payload["narrative"] == "图谱解读"
    assert insight_payload["insights"] == ["核心实体洞察"]


def test_entity_detail_includes_evidence(monkeypatch):
    monkeypatch.setattr(
        db,
        "entity_detail",
        lambda entity_id, kb_id=None: {
            "entity": {"id": entity_id, "name": "实体A"},
            "relations": [
                {"relation": "关系", "hname": "实体A", "tname": "实体B"}
            ],
            "aliases": [],
        },
    )
    monkeypatch.setattr(
        db, "entity_evidence", lambda entity_id, limit=5, kb_id=None: ["原文证据"]
    )
    payload = _json(mcp_server.entity_detail(1))
    assert payload["entity"]["name"] == "实体A"
    assert payload["relations"][0]["relation"] == "关系"
    assert payload["evidence"] == ["原文证据"]


def test_destructive_tools_require_confirmation(kb_id):
    doc_id = db.insert_document("待删除.txt", ".txt", 1, "hash", kb_id=kb_id)
    payload = _json(mcp_server.delete_document(doc_id))
    assert payload["error"] == "删除操作需要 confirm=true"
    assert db.get_document(doc_id) is not None


def test_update_runtime_settings_only_updates_safe_sections():
    payload = _json(
        mcp_server.update_runtime_settings(
            retrieval={"mode": "vector", "top_k": 9}
        )
    )
    assert payload["ok"] is True
    assert payload["settings"]["retrieval"]["mode"] == "vector"
    assert payload["settings"]["retrieval"]["top_k"] == 9


def test_stdio_transport_lists_tools():
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    backend = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(backend / "mcp_server.py")],
        cwd=str(backend),
    )

    async def run():
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.list_tools()
                return {tool.name for tool in result.tools}

    names = asyncio.run(run())
    assert EXPECTED_TOOLS <= names


@pytest.mark.parametrize(
    "value, limit, expected", [("abcdef", 3, "abc…"), ("abc", 5, "abc")]
)
def test_clip(value, limit, expected):
    assert mcp_server._clip(value, limit) == expected


def _mcp_team(monkeypatch):
    """§5.1 网关验收夹具：team 模式 + 一名 admin、一名只读 viewer。"""
    auth.set_auth_mode("team")
    admin = auth.setup_first_admin(auth.ensure_setup_token(), "mcp_http_admin", "password123")
    viewer = auth.create_user("mcp_http_viewer", "password123", role="viewer", clearance=2)
    kb = db.create_kb("MCP 验收库")
    with db.write_lock:
        db.get_conn().executemany(
            "INSERT INTO kb_acl(kb_id,principal_type,principal_id,permission,granted_by,created_at) "
            "VALUES(?,'user',?,'read',?,?)",
            [(kb, str(admin["id"]), admin["id"], 0),
             (kb, str(viewer["id"]), admin["id"], 0)],
        )
        db.get_conn().commit()
    authz.invalidate_acl()
    doc = db.insert_document("mcp_acl.md", ".md", 10, "", kb_id=kb)
    return admin, viewer, kb, doc


def _issue(user, *, admin=False, write=False):
    raw, _ = auth.issue_api_token(
        user["id"], label="mcp-acl",
        scopes={"kb_ids": "*", "tools": ["*"], "write": write, "admin": admin},
    )
    return raw


def _http_tool(token, fn, *args, **kwargs):
    t1 = mcp_server._MCP_TRANSPORT.set("streamable-http")
    t2 = mcp_server._MCP_AUTH_HEADER.set(f"Bearer {token}" if token else "")
    try:
        res = fn(*args, **kwargs)
        return asyncio.run(res) if asyncio.iscoroutine(res) else res
    finally:
        mcp_server._MCP_AUTH_HEADER.reset(t2)
        mcp_server._MCP_TRANSPORT.reset(t1)


def test_http_without_token_is_rejected(monkeypatch):
    _mcp_team(monkeypatch)

    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def run():
        t = httpx.ASGITransport(app=mcp_server._McpGatewayASGI(ok_app))
        async with httpx.AsyncClient(transport=t, base_url="http://test") as client:
            return await client.post("/mcp", json={"jsonrpc": "2.0", "method": "tools/list", "id": 1})

    res = asyncio.run(run())
    assert res.status_code == 401
    assert db.get_conn().execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='mcp.http_denied' AND decision='deny'"
    ).fetchone()["c"] >= 1


def test_readonly_token_write_tool_denied_and_audited(monkeypatch, kb_id):
    _admin, viewer, kb, doc = _mcp_team(monkeypatch)
    raw = _issue(viewer)
    result = json.loads(_http_tool(raw, mcp_server.reprocess_document, doc_id=doc))
    assert "只读" in result["error"]
    assert db.get_document(doc) is not None
    rows = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='mcp.reprocess_document' ORDER BY id DESC LIMIT 1"
    ).fetchall()
    assert rows and rows[0]["decision"] == "deny"
    assert audit.verify_chain()["ok"] is True


def test_admin_token_delete_requires_confirmation(monkeypatch):
    admin, _viewer, kb, doc = _mcp_team(monkeypatch)
    raw = _issue(admin, admin=True, write=True)
    no_confirm = json.loads(_http_tool(raw, mcp_server.delete_document, doc_id=doc, confirm=False))
    assert "confirm" in no_confirm["error"]
    assert db.get_document(doc) is not None
    ok = json.loads(_http_tool(raw, mcp_server.delete_document, doc_id=doc, confirm=True))
    assert ok.get("ok") is True
    assert db.get_document(doc) is None
