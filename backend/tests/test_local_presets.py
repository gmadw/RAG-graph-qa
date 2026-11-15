"""回归：本地服务商预设（llama.cpp / LM Studio）的端点、环境覆盖与联动。"""
from fastapi.testclient import TestClient

from app import config, providers
from app.main import app

_PRESET_FIELDS = (
    "label", "base_url", "note",
    "llm_model", "llm_models", "embed_model", "embed_models",
    "rerank_model", "rerank_models", "ocr_model", "ocr_models",
)


def test_local_presets_have_openai_compatible_urls():
    assert config.PRESETS["llama_cpp"]["base_url"] == "http://localhost:8080/v1"
    assert config.PRESETS["lm_studio"]["base_url"] == "http://localhost:1234/v1"
    for key in ("llama_cpp", "lm_studio"):
        p = config.PRESETS[key]
        # 前端 applyPreset 会读取这些字段，缺一个就会残留上一家的模型名
        for field in _PRESET_FIELDS:
            assert field in p, f"{key} 缺字段 {field}"


def test_presets_api_exposes_new_local_providers():
    with TestClient(app) as client:
        presets = client.get("/api/presets").json()
    assert "llama_cpp" in presets and "lm_studio" in presets
    assert presets["lm_studio"]["base_url"].endswith("/v1")


def test_env_override_for_local_base_urls(monkeypatch):
    monkeypatch.setenv("LLAMA_CPP_BASE_URL", "http://192.168.1.20:9000")
    monkeypatch.setenv("LM_STUDIO_BASE_URL", "http://192.168.1.21:1234/v1/")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    cfg = config.default_settings()

    cfg["llm"]["provider"] = "llama_cpp"
    assert config._apply_env(cfg)["llm"]["base_url"] == "http://192.168.1.20:9000/v1"
    cfg["llm"]["provider"] = "lm_studio"
    assert config._apply_env(cfg)["llm"]["base_url"] == "http://192.168.1.21:1234/v1"
    cfg["llm"]["provider"] = "ollama_local"
    assert config._apply_env(cfg)["llm"]["base_url"] == "http://127.0.0.1:11434/v1"


def test_normalize_base_url_strips_endpoint_from_local_urls():
    assert providers.normalize_base_url(
        "http://localhost:1234/v1/chat/completions") == "http://localhost:1234/v1"
    assert providers.normalize_base_url("http://localhost:8080/v1/") == "http://localhost:8080/v1"


def test_local_presets_do_not_use_ollama_native_ocr():
    assert providers._looks_like_ollama(
        "http://localhost:8080/v1", {"provider": "llama_cpp"}) is False
    assert providers._looks_like_ollama(
        "http://localhost:1234/v1", {"provider": "lm_studio"}) is False
    # 即使 URL 里带了 11434，显式选了新预设也不该误走 Ollama 原生接口
    assert providers._looks_like_ollama(
        "http://localhost:11434/v1", {"provider": "llama_cpp"}) is False
    assert providers._looks_like_ollama(
        "http://localhost:11434/v1", {"provider": "ollama_local"}) is True


def test_key_vault_works_for_new_local_providers():
    """新预设也要享受「按提供商记住 Key」：本地 Key 切换往返不丢。"""
    cfg = config.save_settings({
        "llm": {"provider": "lm_studio", "api_key": "local-key-123456",
                "base_url": "http://localhost:1234/v1"}})
    assert cfg["provider_keys"]["llm"]["lm_studio"] == "local-key-123456"

    cfg = config.save_settings({"llm": {"provider": "llama_cpp", "api_key": ""}})
    assert cfg["llm"]["api_key"] == ""

    cfg = config.save_settings({"llm": {"provider": "lm_studio", "api_key": "••"}})
    assert cfg["llm"]["api_key"] == "local-key-123456"
