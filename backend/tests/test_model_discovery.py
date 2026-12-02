"""模型探测：四类配置只展示各自类型的模型。"""
import asyncio
import json

from app import providers


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


def _discover(monkeypatch, models, section="llm"):
    class Client:
        async def get(self, url, headers=None, timeout=None):
            assert url.endswith("/models")
            return _Resp({"data": models})

    monkeypatch.setattr(providers, "shared_http_client", lambda: Client())
    monkeypatch.setattr(providers, "_conf", lambda section: {
        "base_url": "https://api.example.com/v1", "api_key": "k", "model": "", "extra": {}})
    return asyncio.run(providers.list_models(section))


def test_model_kind_covers_common_naming_conventions():
    cases = {
        "THUDM/GLM-4-9B-0414": "llm",
        "deepseek-ai/DeepSeek-R1": "llm",
        "openai/gpt-4o": "llm",
        "BAAI/bge-m3": "embedding",
        "Qwen/Qwen3-Embedding-8B": "embedding",
        "text-embedding-3-small": "embedding",
        "netease-youdao/bce-embedding-base_v1": "embedding",
        "BAAI/bge-reranker-v2-m3": "rerank",
        "qwen3-reranker": "rerank",
        "PaddlePaddle/PaddleOCR-VL-1.5": "ocr",
        "deepseek-ai/DeepSeek-OCR": "ocr",
        "glm-ocr:q8_0": "ocr",
        "qwen3-vl:8b": "ocr",
        "minicpm-v": "ocr",
    }
    for model_id, expected in cases.items():
        assert providers.model_kind(model_id) == expected, model_id


def test_list_models_filters_each_section(monkeypatch):
    models = [
        {"id": "gpt-4o", "context_length": 128000},
        {"id": "BAAI/bge-m3"},
        {"id": "BAAI/bge-reranker-v2-m3"},
        {"id": "PaddlePaddle/PaddleOCR-VL-1.5"},
    ]
    expected = {
        "llm": ["gpt-4o"],
        "embedding": ["BAAI/bge-m3"],
        "rerank": ["BAAI/bge-reranker-v2-m3"],
        "ocr": ["PaddlePaddle/PaddleOCR-VL-1.5"],
    }
    for section, ids in expected.items():
        out = _discover(monkeypatch, models, section)
        assert [m["id"] for m in out["models"]] == ids
        assert out["count"] == 1
        assert out["discovered_count"] == 4


def test_list_models_reports_no_matching_type(monkeypatch):
    try:
        _discover(monkeypatch, [{"id": "gpt-4o"}], "embedding")
    except providers.ProviderError as exc:
        assert "未识别出可用的embedding模型" in str(exc)
    else:
        raise AssertionError("没有匹配类型时应给出可读错误")
