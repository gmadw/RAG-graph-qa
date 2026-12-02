"""回归：模型探测（原生上下文参数）+ 思考深度手动调节。

背景：接到 1M 上下文窗口的 API 时，旧实现的三个硬编码把能力全废掉了——
  1. 模型名只能手填，写错一个字就是 404；
  2. 生成上限永远按 4096 算，参考资料永远只给 6000 字；
  3. 推理模型无法调节思考强度，只能靠「调大 token」硬扛。
本文件锁住三类契约：能力归一化、按原生窗口推导、思考参数按服务商翻译。
"""
import asyncio
import json
from contextlib import asynccontextmanager

from app import providers, rag


# ---------- 能力归一化：各家 /models 字段口径 ----------

def test_normalize_openrouter_style():
    m = providers.normalize_model_entry({
        "id": "anthropic/claude-sonnet-4",
        "top_provider": {"context_length": 200000, "max_completion_tokens": 64000},
    })
    assert m["id"] == "anthropic/claude-sonnet-4"
    assert m["context_length"] == 200000
    assert m["max_output_tokens"] == 64000
    assert m["context_source"] == "api"


def test_normalize_vllm_and_lmstudio_style():
    vllm = providers.normalize_model_entry({"id": "qwen3-32b", "max_model_len": 131072})
    assert vllm["context_length"] == 131072
    lms = providers.normalize_model_entry({"id": "local-1m", "max_context_length": 1000000,
                                           "max_completion_tokens": 8192})
    assert lms["context_length"] == 1000000
    assert lms["max_output_tokens"] == 8192


def test_normalize_falls_back_to_hint_and_marks_it():
    """接口不给窗口时只对明确型号推测；同族不同版本不能统一猜成 128K。"""
    m = providers.normalize_model_entry({"id": "gemini-2.5-pro"})
    assert m["context_length"] == 1000000
    assert m["context_source"] == "hint"
    unknown = providers.normalize_model_entry({"id": "some-private-model"})
    assert unknown["context_length"] == 0
    assert unknown["context_source"] == ""


def test_context_hints_do_not_guess_whole_model_families():
    cases = {
        "deepseek-ai/DeepSeek-V3": 0,
        "deepseek-r1": 0,
        "Qwen/Qwen3-32B": 0,
        "qwen3-235b-a22b": 0,
        "qwq-32b": 0,
        "llama-3.3-70b-versatile": 0,
        "gemini-2.5-pro": 1_000_000,
        "google/gemini-2.5-flash": 1_000_000,
        "llama-4-scout-17b-16e-instruct": 10_000_000,
        "llama-4-maverick-17b-128e-instruct": 1_000_000,
        "gpt-4o-mini": 128_000,
        "o1": 200_000,
        "o1-mini": 128_000,
        "o3": 200_000,
        "o4-mini": 200_000,
        "gpt-5": 400_000,
        "gpt-5-chat-latest": 128_000,
        "my-qwen3-custom": 0,
        "notgpt-4o": 0,
    }
    for model_id, expected in cases.items():
        assert providers.known_context_length(model_id) == expected, model_id


def test_api_context_always_wins_over_name_hint():
    m = providers.normalize_model_entry({"id": "qwen3-32b", "max_model_len": 32768})
    assert m["context_length"] == 32768
    assert m["context_source"] == "api"


def test_normalize_rejects_empty_and_string_entries():
    assert providers.normalize_model_entry({"id": ""}) == {}
    assert providers.normalize_model_entry("plain-id")["id"] == "plain-id"


# ---------- 生成长度：按原生窗口推导 ----------

def test_max_tokens_auto_derives_from_context_window():
    # 1M 窗口：不再被 4096 卡住，但也不会把整个窗口都当输出
    big = providers._default_max_tokens({"extra": {"max_tokens": 0, "max_tokens_auto": True,
                                                   "context_length": 1000000}})
    assert big == 65536
    small = providers._default_max_tokens({"extra": {"max_tokens": 0, "max_tokens_auto": True,
                                                     "context_length": 8192}})
    assert small == 2048


def test_max_tokens_auto_prefers_native_output_limit():
    v = providers._default_max_tokens({"extra": {
        "max_tokens_auto": True, "context_length": 1000000, "max_output_tokens": 8192}})
    assert v == 8192


def test_manual_zero_still_means_omit_field():
    """0 = 不传字段（服务端决定）是既有约定，加了自动模式后不能被改写。"""
    assert providers._default_max_tokens({"extra": {"max_tokens": 0}}) == 0
    assert providers._default_max_tokens({"extra": {"max_tokens_auto": False,
                                                    "context_length": 1000000}}) == 4096


# ---------- 参考资料预算与检索规模 ----------

def test_context_budget_scales_with_native_window():
    assert providers.context_budget_chars({"llm": {"context_length": 0}}) == 6000
    assert providers.context_budget_chars({"llm": {"context_length": 0}}, web=True) == 9000
    mid = providers.context_budget_chars({"llm": {"context_length": 128000}})
    assert mid > 6000
    biggest = providers.context_budget_chars({"llm": {"context_length": 1000000}})
    assert biggest == 400000, "要有上限，避免异常窗口值把提示词撑爆"


def test_effective_top_k_scales_but_keeps_small_models():
    assert rag._effective_top_k(6, 0) == 6
    assert rag._effective_top_k(6, 8192) == 6
    assert rag._effective_top_k(6, 128000) == 10
    assert rag._effective_top_k(6, 1000000) == 30
    assert rag._effective_top_k(39, 1000000) == 40, "上限 40 条"


# ---------- 思考深度 ----------

def _conf(model, base_url="https://api.example.com/v1", **extra):
    return {"model": model, "base_url": base_url, "api_key": "", "extra": extra}


def test_reasoning_param_families():
    assert providers.reasoning_params(_conf("gpt-5"), "high") == {"reasoning_effort": "high"}
    assert providers.reasoning_params(_conf("gpt-5"), "off") == {"reasoning_effort": "minimal"}
    # o1 不认 minimal，降级成 low
    assert providers.reasoning_params(_conf("o3-mini"), "minimal") == {"reasoning_effort": "low"}
    # o 系列没有「关闭思考」的开关：宁可不发，也不要发一个会 400 的值
    assert providers.reasoning_params(_conf("o3-mini"), "off") == {}
    assert providers.reasoning_params(
        _conf("any", "https://openrouter.ai/api/v1"), "medium") == {
            "reasoning": {"effort": "medium"}}
    assert providers.reasoning_params(
        _conf("any", "https://openrouter.ai/api/v1"), "off") == {
            "reasoning": {"enabled": False}}
    assert providers.reasoning_params(_conf("qwen3-32b"), "low") == {
        "enable_thinking": True, "thinking_budget": 2048}
    assert providers.reasoning_params(_conf("qwen3-32b"), "off") == {"enable_thinking": False}
    assert providers.reasoning_params(
        _conf("claude-sonnet-4", "https://api.anthropic.com/v1"), "medium") == {
            "thinking": {"type": "enabled", "budget_tokens": 6144}}


def test_reasoning_disabled_by_default_and_overridable():
    # 默认「不干预」：换成陌生服务商也绝不发未知字段
    assert providers.reasoning_params(_conf("some-model"), "") == {}
    assert providers.reasoning_params(_conf("some-model"), "high") == {}
    # 显式指定口径时不看模型名
    assert providers.reasoning_params(
        _conf("some-model", reasoning_protocol="effort"), "high") == {
            "reasoning_effort": "high"}
    assert providers.reasoning_params(
        _conf("some-model", reasoning_protocol="none"), "high") == {}


# ---------- 请求体：原生参数命名 ----------

class _Resp:
    def __init__(self, payload=None, status=200):
        self._payload = payload or {}
        self.status_code = status
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


class _Client:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(json)
        return self.responses.pop(0)

    def stream(self, *a, **kw):
        raise AssertionError("本用例不应走流式")


def _answer(text="ok"):
    return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 1,
                                                                  "completion_tokens": 1}}


def test_gpt5_uses_max_completion_tokens_and_no_temperature(monkeypatch):
    client = _Client([_Resp(_answer())])
    monkeypatch.setattr(providers, "shared_http_client", lambda: client)
    conf = {"model": "gpt-5", "base_url": "https://api.example.com/v1", "api_key": "",
            "extra": {"max_tokens_auto": True, "context_length": 1000000}}
    monkeypatch.setattr(providers, "_conf", lambda section: conf)
    asyncio.run(providers.llm_chat([{"role": "user", "content": "hi"}], temperature=0.2))
    sent = client.calls[0]
    assert sent["max_completion_tokens"] == 65536
    assert "max_tokens" not in sent
    assert "temperature" not in sent, "o 系/gpt-5 传自定义 temperature 会直接 400"


def test_reasoning_off_for_structured_extraction():
    """llm_json 是结构化抽取：必须显式关掉思考，否则预算被思考链吃掉。"""
    captured = {}

    async def fake_chat(messages, **kw):
        captured.update(kw)
        return "{}", None

    original = providers.llm_chat
    providers.llm_chat = fake_chat
    try:
        asyncio.run(providers.llm_json([{"role": "user", "content": "x"}]))
    finally:
        providers.llm_chat = original
    assert captured.get("reasoning") == "off"


def test_400_with_reasoning_params_retries_without_them(monkeypatch):
    """服务商不认思考参数时应自动去掉重试，而不是把整轮问答打成失败。"""
    client = _Client([_Resp({"error": "unknown field reasoning_effort"}, status=400),
                      _Resp(_answer("重试成功"))])
    monkeypatch.setattr(providers, "shared_http_client", lambda: client)
    conf = {"model": "gpt-5", "base_url": "https://api.example.com/v1", "api_key": "",
            "extra": {"reasoning_level": "high"}}
    monkeypatch.setattr(providers, "_conf", lambda section: conf)
    text = asyncio.run(providers.llm_chat([{"role": "user", "content": "hi"}]))
    assert text == "重试成功"
    assert "reasoning_effort" in client.calls[0]
    assert "reasoning_effort" not in client.calls[1]


# ---------- 探测接口 ----------

def test_list_models_parses_and_dedupes(monkeypatch):
    body = {"data": [
        {"id": "a", "context_length": 1000000, "max_completion_tokens": 65536},
        {"id": "a", "context_length": 1},
        {"id": "b", "max_model_len": 32768},
        "c",
    ]}

    class _GetClient:
        async def get(self, url, headers=None, timeout=None):
            assert url.endswith("/models")
            return _Resp(body)

    monkeypatch.setattr(providers, "shared_http_client", lambda: _GetClient())
    monkeypatch.setattr(providers, "_conf", lambda section: {
        "base_url": "https://api.example.com/v1", "api_key": "k", "model": "", "extra": {}})
    out = asyncio.run(providers.list_models("llm"))
    assert out["ok"] is True
    assert [m["id"] for m in out["models"]] == ["a", "b", "c"]
    assert out["models"][0]["context_length"] == 1000000
    assert out["models"][1]["context_length"] == 32768


def test_list_models_reports_http_error(monkeypatch):
    class _GetClient:
        async def get(self, url, headers=None, timeout=None):
            return _Resp({"error": "unauthorized"}, status=401)

    monkeypatch.setattr(providers, "shared_http_client", lambda: _GetClient())
    monkeypatch.setattr(providers, "_conf", lambda section: {
        "base_url": "https://api.example.com/v1", "api_key": "", "model": "", "extra": {}})
    try:
        asyncio.run(providers.list_models("llm"))
    except providers.ProviderError as e:
        assert "401" in str(e)
    else:  # pragma: no cover
        raise AssertionError("鉴权失败必须抛出可读错误")


# ---------- SSE：思考参数被拒时也要保住正文 ----------

class _FakeStreamResp:
    def __init__(self, lines, status=200):
        self.lines = lines
        self.status_code = status

    async def aread(self):
        return b"unknown field"

    async def aiter_lines(self):
        for line in self.lines:
            yield line


@asynccontextmanager
async def _cm(resp):
    yield resp


class _StreamClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def stream(self, *a, **kw):
        self.calls.append(kw.get("json"))
        return _cm(self.responses.pop(0))


def _sse_line(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False)


def test_stream_400_on_reasoning_retries_once(monkeypatch):
    ok_lines = [
        _sse_line({"choices": [{"delta": {"content": "正文"}}]}),
        _sse_line({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        "data: [DONE]",
    ]
    client = _StreamClient([_FakeStreamResp([], status=400), _FakeStreamResp(ok_lines)])
    monkeypatch.setattr(providers, "shared_http_client", lambda: client)

    async def run():
        return "".join([p async for p, _u in providers._stream_sse(
            "http://x", "", {"model": "m", "messages": [], "reasoning_effort": "high"})])

    text = asyncio.run(run())
    assert text == "正文"
    assert "reasoning_effort" in client.calls[0]
    assert "reasoning_effort" not in client.calls[1]
