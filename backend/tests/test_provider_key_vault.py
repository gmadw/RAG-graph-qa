"""回归：切换模型提供商后，各家 API Key 应分别记住，切回无需重新输入。

旧实现只有一份 llm.api_key，且 `save_settings` 在 provider 变化时直接清空，
导致「硅基流动 → 本地 Ollama → 硅基流动」必须重新粘贴 Key。
"""
from app import config, db


def _save(provider, api_key, section="llm"):
    return config.save_settings({
        section: {"provider": provider, "api_key": api_key,
                  "base_url": "http://example.test/v1", "model": "test-model"}
    })


def test_key_is_archived_per_provider_and_restored_on_switch_back():
    cfg = _save("siliconflow_free", "sk-silicon-123456")
    assert cfg["llm"]["api_key"] == "sk-silicon-123456"
    assert cfg["provider_keys"]["llm"]["siliconflow_free"] == "sk-silicon-123456"

    # 切到本地模型并保存：DB 里的 Key 被清掉，但分仓仍留着硅基流动的
    cfg2 = _save("ollama_local", "")
    assert cfg2["llm"]["api_key"] == ""
    assert cfg2["provider_keys"]["llm"]["siliconflow_free"] == "sk-silicon-123456"

    # 切回硅基流动：输入框留空也能自动恢复
    cfg3 = _save("siliconflow_free", "")
    assert cfg3["llm"]["api_key"] == "sk-silicon-123456"
    assert "••" in config.mask_settings(cfg3)["llm"]["api_key"]


def test_masked_key_on_provider_switch_does_not_carry_over():
    _save("siliconflow_free", "sk-silicon-123456")
    masked = config.mask_settings(config.get_settings())["llm"]["api_key"]
    cfg = _save("ollama_local", masked)
    assert cfg["llm"]["api_key"] == "", "本地模型不该带上一家的 Key"
    assert "sk-silicon-123456" not in str(cfg["llm"])
    cfg = _save("siliconflow_free", "")
    assert cfg["llm"]["api_key"] == "sk-silicon-123456"


def test_switching_provider_back_without_intermediate_save_keeps_key():
    """切走又切回、中间没有保存：回填的打码占位不能把 Key 弄丢。"""
    _save("siliconflow_free", "sk-silicon-123456")
    cfg = _save("siliconflow_free", "••")  # 前端切换往返后回填的打码占位
    assert cfg["llm"]["api_key"] == "sk-silicon-123456"


def test_get_settings_restores_from_vault_when_db_key_blank():
    _save("siliconflow_free", "sk-silicon-123456")
    stored = db.get_setting("settings", {})
    stored["llm"] = {**stored["llm"], "provider": "siliconflow_free", "api_key": ""}
    stored["provider_keys"] = {"llm": {"siliconflow_free": "sk-silicon-123456"}}
    db.set_setting("settings", stored)
    assert config.get_settings()["llm"]["api_key"] == "sk-silicon-123456"


def test_mask_settings_exposes_only_provider_names():
    cfg = _save("siliconflow_free", "sk-silicon-123456")
    masked = config.mask_settings(cfg)
    assert "provider_keys" not in masked
    assert "sk-silicon-123456" not in str(masked), "密钥分仓绝不能下发到前端"
    assert "siliconflow_free" in masked["saved_key_providers"]["llm"]


def test_vault_is_per_section():
    """Embedding 的 Key 归档不能凭空跑到 LLM 节的本地模型上。"""
    cfg = _save("siliconflow_free", "sk-emb-only-12345", section="embedding")
    assert cfg["provider_keys"]["embedding"]["siliconflow_free"] == "sk-emb-only-12345"
    cfg2 = _save("ollama_local", "", section="llm")
    assert cfg2["llm"]["api_key"] == ""


def test_settings_api_roundtrip():
    """走真实 HTTP 路径：PUT /api/settings 三次，Key 应被记住且不泄露。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        client.put("/api/settings", json={
            "llm": {"provider": "siliconflow_free", "api_key": "sk-api-123456"}})
        r = client.put("/api/settings", json={
            "llm": {"provider": "ollama_local", "api_key": ""}})
        assert "sk-api-123456" not in str(r.json())
        assert "siliconflow_free" in r.json()["settings"]["saved_key_providers"]["llm"]

        r = client.put("/api/settings", json={
            "llm": {"provider": "siliconflow_free", "api_key": "••"}})
        assert "••" in r.json()["settings"]["llm"]["api_key"]
        assert config.get_settings()["llm"]["api_key"] == "sk-api-123456"
