"""G5/WP5 出域分级路由：端点分类、机密库强制本地、联网拦截与 provider 复核台账。"""

import asyncio

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.providers as providers
import app.rag as rag
import app.vectorstore as vectorstore
from app import audit, config, db, policy
from app.main import app

CLOUD_URL = "https://api.invalid.example/v1"


async def _fake_embed(texts, return_usage=False):
    vecs = [np.ones(8, dtype=np.float32) for _ in texts]
    return (vecs, {"total_tokens": 1}) if return_usage else vecs


@pytest.fixture
def cloud_cfg(monkeypatch):
    monkeypatch.setattr(providers, "embed_texts", _fake_embed)
    cfg = config.get_settings()
    cfg["llm"] = {**cfg["llm"], "provider": "custom", "base_url": CLOUD_URL,
                  "model": "cloud-model"}
    cfg["embedding"] = {**cfg["embedding"], "provider": "custom", "base_url": CLOUD_URL,
                        "model": "cloud-embed"}
    config.set_settings_override(cfg)
    yield cfg
    config.set_settings_override(None)


def test_classify_endpoint_local_allowlist_and_cloud():
    assert policy.classify_endpoint("") == "local"
    assert policy.classify_endpoint("http://localhost:11434") == "local"
    assert policy.classify_endpoint("http://127.0.0.1:8080/v1") == "local"
    assert policy.classify_endpoint("http://[::1]:1234") == "local"
    assert policy.classify_endpoint("http://192.168.1.16:8001") == "cloud", "未申报局域网地址默认从严"
    assert policy.classify_endpoint(CLOUD_URL) == "cloud"

    cfg = config.get_settings()
    cfg["security"] = {**cfg.get("security", {}),
                       "local_endpoints": ["192.168.1.0/24", "intranet.local:9000"]}
    assert policy.classify_endpoint("http://192.168.1.16:8001", cfg) == "local"
    assert policy.classify_endpoint("http://intranet.local:9000/v1", cfg) == "local"
    assert policy.classify_endpoint(CLOUD_URL, cfg) == "cloud"


def test_egress_check_blocks_confidential_with_zero_provider_calls(cloud_cfg, kb_id, monkeypatch):
    calls = []

    async def spy_embed(texts, return_usage=False):
        calls.append("embed")
        return await _fake_embed(texts, return_usage)

    async def spy_llm(messages, **kwargs):
        calls.append("llm")
        return "回答"

    monkeypatch.setattr(providers, "embed_texts", spy_embed)
    monkeypatch.setattr(rag, "llm_chat", spy_llm)

    assert policy.egress_check(1, cfg=cloud_cfg) is None
    with pytest.raises(policy.EgressBlocked) as exc:
        policy.egress_check(2, cfg=cloud_cfg)
    assert "本地" in str(exc.value) and "联网" in str(exc.value)
    with pytest.raises(policy.EgressBlocked):
        policy.egress_check(2, web=True, cfg={
            "llm": {"base_url": "http://localhost:11434", "model": "qwen"},
            "embedding": {"base_url": "http://localhost:11434", "model": "bge"},
        })
    denied_rows = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='egress.denied' ORDER BY id"
    ).fetchall()
    assert len(denied_rows) >= 2
    assert all(r["decision"] == "deny" for r in denied_rows)
    assert any("api.invalid.example" in r["params"] for r in denied_rows)
    assert all("api_key" not in r["params"] and "sk-" not in r["params"] for r in denied_rows)
    assert calls == [], "出域拦截时不得调用任何模型提供商"
    assert audit.verify_chain()["ok"] is True

    # 本地端点放行
    local_cfg = {**cloud_cfg,
                 "llm": {"base_url": "http://127.0.0.1:11434", "model": "local"},
                 "embedding": {"base_url": "http://127.0.0.1:11434", "model": "local"},
                 "rerank": {"enabled": False}, "ocr": {"enabled": False}}
    assert policy.egress_check(3, cfg=local_cfg) is None


def test_http_confidential_library_blocks_preview_chat_and_ingest(cloud_cfg, kb_id, monkeypatch):
    monkeypatch.setattr(rag, "llm_chat", lambda *a, **k: asyncio.sleep(0, result="ok"))
    with TestClient(app) as client:
        r = client.put("/api/settings", json={
            "security": {"local_endpoints": ["10.10.0.0/16"]}})
        assert r.status_code == 200
        # 机密库文档：先本地配置入库，再切换云端配置
        cfg = config.get_settings()
        local_cfg = {**cfg,
                     "llm": {"base_url": "http://127.0.0.1:11434", "model": "local"},
                     "embedding": {"base_url": "http://127.0.0.1:11434", "model": "local"}}
        config.set_settings_override(local_cfg)
        up = client.post(f"/api/documents/upload?kb_id={kb_id}", files=[
            ("files", ("secret.md", "机密内容".encode("utf-8"), "text/markdown"))])
        assert up.status_code == 200
        did = up.json()["doc_ids"][0]
        assert db.get_document(did)["status"] == "done"
        assert client.patch(f"/api/documents/{did}", json={"sensitivity": 2}).status_code == 200

        # 切到云端配置：检索预览 / chat / 重解析全部被拦截
        config.set_settings_override(cloud_cfg)
        assert client.post("/api/retrieve-preview", json={
            "query": "机密", "kb_id": kb_id, "mode": "vector"}).status_code == 403
        with client.stream("POST", "/api/chat", json={
            "query": "机密", "kb_id": kb_id, "mode": "vector"}) as resp:
            body = "\n".join(resp.iter_lines())
        assert "event: error" in body and "本地模型" in body
        assert client.post(f"/api/documents/{did}/reprocess").status_code == 200
        assert "本地模型" in (db.get_document(did).get("error") or "")
        assert client.post("/api/retrieve-preview", json={
            "query": "联网", "kb_id": kb_id, "web": True}).status_code == 403

        health = client.get("/api/health").json()
        assert health["egress"]["local_ready"] is False
        assert health["egress"]["provider_class"]["llm"] == "cloud"
        assert "unacknowledged_cloud" in health["egress"]


def test_provider_ack_registry_and_vectorstore_guard(cloud_cfg, kb_id):
    with TestClient(app) as client:
        assert client.get("/api/providers/acks").status_code == 200
        r = client.post("/api/providers/acks", json={
            "provider": "custom", "reviewer": "security-team", "reviewed_at": "2026-12-30",
            "source_url": "https://example.invalid/policy", "training": "no",
            "retention": "ZDR", "region": "CN", "subprocessors": "none", "verdict": "ok"})
        assert r.status_code == 200
        acks = client.get("/api/providers/acks").json()
        assert acks["acks"]["custom"]["reviewer"] == "security-team"
        assert "llm" not in acks["unacknowledged_cloud"]

    did = db.insert_document("v.txt", ".txt", 10, "", kb_id=kb_id)
    db.update_document(did, sensitivity=2)
    db.insert_chunks(did, config.active_embed_tag(config.get_settings()),
                     [(0, "片段", np.ones(8, dtype=np.float32))])
    with pytest.raises(policy.EgressBlocked):
        asyncio.run(vectorstore.vector_search("查询"))
