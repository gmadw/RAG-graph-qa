
import asyncio
import json
from contextlib import asynccontextmanager

from app import providers, rag




class _FakeResponse:
    def __init__(self, lines, status=200):
        self.lines = lines
        self.status_code = status

    async def aread(self):
        return b"error"

    async def aiter_lines(self):
        for line in self.lines:
            yield line


@asynccontextmanager
async def _cm(resp):
    yield resp


class _FakeClient:
    def __init__(self, lines, status=200):
        self._lines, self._status = lines, status
        self.payload = None

    def stream(self, *args, **kwargs):
        self.payload = kwargs.get("json")
        return _cm(_FakeResponse(self._lines, self._status))


def _line(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False)


def _collect(lines, monkeypatch):
    fake = _FakeClient(lines)
    monkeypatch.setattr(providers, "shared_http_client", lambda: fake)

    async def run():
        return [p async for p, _u in providers._stream_sse("http://fake", "", {})]

    return asyncio.run(run()), fake


class _SeqClient:


    def __init__(self, rounds):
        self.rounds = rounds
        self.payloads = []

    def stream(self, *args, **kwargs):
        self.payloads.append(kwargs.get("json"))
        idx = min(len(self.payloads) - 1, len(self.rounds) - 1)
        return _cm(_FakeResponse(self.rounds[idx]))


def _collect_seq(rounds, monkeypatch, cont=4):
    fake = _SeqClient(rounds)
    monkeypatch.setattr(providers, "shared_http_client", lambda: fake)

    async def run():
        return [(p, u) async for p, u in providers._stream_sse("http://fake", "", {}, cont)]

    return asyncio.run(run()), fake




def test_split_delta_reads_reasoning_fields():
    for key in ("reasoning_content", "reasoning", "thinking", "thought"):
        content, reasoning = providers._split_delta({"delta": {key: "思考中", "content": ""}})
        assert content == "" and reasoning == "思考中"


def test_think_filter_strips_tags_across_chunks():
    f = providers._ThinkFilter()
    assert f.feed("<thi") == ""
    assert f.feed("nk>内部推理") == ""
    assert f.feed("</think>正文") == "正文"
    assert f.finish() == ""


def test_stream_keeps_only_answer_not_reasoning(monkeypatch):
    lines = [
        _line({"choices": [{"delta": {"reasoning_content": "让我想想"}}]}),
        _line({"choices": [{"delta": {"content": "最终答案"}}]}),
        "data: [DONE]",
    ]
    out, _ = _collect(lines, monkeypatch)
    assert "".join(out) == "最终答案"


def test_stream_only_reasoning_retries_then_hints(monkeypatch):

    lines = [
        _line({"choices": [{"delta": {"reasoning": "内部推理内容" * 20}}]}),
        _line({"choices": [{"delta": {}, "finish_reason": "length"}]}),
        "data: [DONE]",
    ]
    out, fake = _collect_seq([lines], monkeypatch)
    text = "".join(p for p, _ in out)
    assert "未收到回答正文" in text
    assert "内部推理内容" not in text, "思维链不能当回答倒给用户"
    assert len(fake.payloads) == 5, "默认续写 4 轮 → 共 5 次请求，长度上限被解除"


def test_stream_continues_after_length_and_concatenates(monkeypatch):

    first = [
        _line({"choices": [{"delta": {"content": "第一段"}, "finish_reason": None}]}),
        _line({"choices": [{"delta": {}, "finish_reason": "length"}]}),
        "data: [DONE]",
    ]
    second = [
        _line({"choices": [{"delta": {"content": "第二段"}, "finish_reason": None}]}),
        _line({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        "data: [DONE]",
    ]
    out, fake = _collect_seq([first, second], monkeypatch)
    assert "".join(p for p, _ in out) == "第一段第二段"
    assert len(fake.payloads) == 2

    msgs = fake.payloads[1]["messages"]
    assert msgs[-2] == {"role": "assistant", "content": "第一段"}
    assert "继续" in msgs[-1]["content"]


def test_usage_is_summed_across_continuations(monkeypatch):

    use = lambda n: {"prompt_tokens": 100 * n, "completion_tokens": 50 * n, "total_tokens": 150 * n}
    first = [
        _line({"choices": [{"delta": {"content": "甲"}}]}),
        _line({"choices": [{"delta": {}, "finish_reason": "length"}], "usage": use(1)}),
        "data: [DONE]",
    ]
    second = [
        _line({"choices": [{"delta": {"content": "乙"}}]}),
        _line({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": use(1)}),
        "data: [DONE]",
    ]
    out, _ = _collect_seq([first, second], monkeypatch)
    last_usage = [u for _p, u in out if u][-1]
    assert last_usage["prompt_tokens"] == 200
    assert last_usage["completion_tokens"] == 100
    assert last_usage["total_tokens"] == 300


def test_usage_cumulative_snapshots_not_summed(monkeypatch):

    lines = [
        _line({"choices": [{"delta": {"content": "你"}}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}}),
        _line({"choices": [{"delta": {"content": "好"}}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}),
        _line({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}}),
        "data: [DONE]",
    ]
    out, _ = _collect_seq([lines], monkeypatch)
    usages = [u for _p, u in out if u]
    assert len(usages) == 3, "每个携带 usage 的分块都应透传给调用方"
    assert usages[-1]["prompt_tokens"] == 10, "累计快照相加会把 prompt 放大 N 倍"
    assert usages[-1]["completion_tokens"] == 3
    assert usages[-1]["total_tokens"] == 13


def test_usage_only_final_chunk_still_works(monkeypatch):

    lines = [
        _line({"choices": [{"delta": {"content": "答案"}}]}),
        _line({"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11}}),
        "data: [DONE]",
    ]
    out, _ = _collect_seq([lines], monkeypatch)
    last_usage = [u for _p, u in out if u][-1]
    assert last_usage["prompt_tokens"] == 7
    assert last_usage["completion_tokens"] == 4


def test_norm_usage_reads_reasoning_tokens():
    usage = providers._norm_usage({
        "prompt_tokens": 100, "completion_tokens": 900, "total_tokens": 1000,
        "completion_tokens_details": {"reasoning_tokens": 800},
    })
    assert usage["reasoning_tokens"] == 800

    assert providers._norm_usage({"prompt_tokens": 5, "completion_tokens": 2})["reasoning_tokens"] == 0
    assert providers._norm_usage({"input_tokens": 5, "output_tokens": 2})["reasoning_tokens"] == 0


def test_compose_stats_tps_excludes_reasoning_tokens(monkeypatch):


    class _FakeTime:
        now = 100.0

        @staticmethod
        def perf_counter():
            return _FakeTime.now

    monkeypatch.setattr(rag, "time", _FakeTime)
    usage = {"prompt_tokens": 5000, "completion_tokens": 1000, "total_tokens": 6000,
             "reasoning_tokens": 800, "estimated": False}
    _FakeTime.now = 105.0
    stats = rag._compose_stats("m", [], "正文", usage, t0=100.0, ttft_ms=1000)

    assert stats["gen_ms"] == 4000
    assert stats["tps"] == 50.0, "应为 (1000-800)/4s = 50 tok/s，而不是 1000/4s = 250"
    assert stats["reasoning_tokens"] == 800


def test_compose_stats_tps_falls_back_without_reasoning_breakdown(monkeypatch):


    class _FakeTime:
        now = 100.0

        @staticmethod
        def perf_counter():
            return _FakeTime.now

    monkeypatch.setattr(rag, "time", _FakeTime)
    _FakeTime.now = 105.0

    usage = {"prompt_tokens": 5000, "completion_tokens": 40000, "total_tokens": 45000,
             "reasoning_tokens": 0, "estimated": False}
    answer = "这是一段八个字的正文"
    stats = rag._compose_stats("m", [], answer, usage, t0=100.0, ttft_ms=1000)

    assert stats["tps"] == 2.5, "应为 10 tok / 4s = 2.5，而不是 40000/4 = 10000"


def test_compose_stats_tps_uses_real_body_tokens_when_reasoning_reported(monkeypatch):


    class _FakeTime:
        now = 100.0

        @staticmethod
        def perf_counter():
            return _FakeTime.now

    monkeypatch.setattr(rag, "time", _FakeTime)
    _FakeTime.now = 105.0
    usage = {"prompt_tokens": 5000, "completion_tokens": 400, "total_tokens": 5400,
             "reasoning_tokens": 300, "estimated": False}
    stats = rag._compose_stats("m", [], "正文很短", usage, t0=100.0, ttft_ms=1000)
    assert stats["tps"] == 25.0
    assert stats["reasoning_tokens"] == 300


def test_compose_stats_tps_none_when_all_reasoning(monkeypatch):


    class _FakeTime:
        now = 100.0

        @staticmethod
        def perf_counter():
            return _FakeTime.now

    monkeypatch.setattr(rag, "time", _FakeTime)
    _FakeTime.now = 105.0
    usage = {"prompt_tokens": 5000, "completion_tokens": 900, "total_tokens": 5900,
             "reasoning_tokens": 900, "estimated": False}
    stats = rag._compose_stats("m", [], "", usage, t0=100.0, ttft_ms=1000)
    assert stats["tps"] is None


def test_merge_usage_sums_reasoning_tokens_and_or_estimated():
    acc = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150,
           "reasoning_tokens": 30, "estimated": True}
    u = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150,
         "reasoning_tokens": 0, "estimated": False}
    merged = providers._merge_usage(acc, u)
    assert merged["reasoning_tokens"] == 30
    assert merged["estimated"] is True, "任一轮为估算值，合计即应标注为估算"


def test_continuation_disabled_stops_after_one_round(monkeypatch):
    lines = [
        _line({"choices": [{"delta": {"content": "只有一段"}, "finish_reason": "length"}]}),
        "data: [DONE]",
    ]
    out, fake = _collect_seq([lines], monkeypatch, cont=0)
    assert "".join(p for p, _ in out) == "只有一段"
    assert len(fake.payloads) == 1


def test_continuation_failure_keeps_partial_answer(monkeypatch):

    first = [
        _line({"choices": [{"delta": {"content": "前半段"}, "finish_reason": "length"}]}),
        "data: [DONE]",
    ]

    class _ErrClient:
        def __init__(self):
            self.n = 0

        def stream(self, *args, **kwargs):
            self.n += 1
            if self.n == 1:
                return _cm(_FakeResponse(first))
            return _cm(_FakeResponse([], status=500))

    fake = _ErrClient()
    monkeypatch.setattr(providers, "shared_http_client", lambda: fake)

    async def run():
        return [(p, u) async for p, u in providers._stream_sse("http://fake", "", {}, 3)]

    out = asyncio.run(run())
    assert "".join(p for p, _ in out) == "前半段"
    assert fake.n == 2, "第一次截断后续写一次，失败即收尾"


def test_stream_content_think_only_emits_hint(monkeypatch):
    lines = [
        _line({"choices": [{"delta": {"content": "<think>长篇推理</think>"}}]}),
        "data: [DONE]",
    ]
    out, _ = _collect(lines, monkeypatch)
    assert "未收到回答正文" in "".join(out)
    assert "长篇推理" not in "".join(out)


def test_default_max_tokens_follows_settings():
    assert providers._default_max_tokens({"extra": {}}) == 4096
    assert providers._default_max_tokens({"extra": {"max_tokens": 8192}}) == 8192
    assert providers._default_max_tokens({"extra": {"max_tokens": "bad"}}) == 4096
    assert providers._default_max_tokens({"extra": {"max_tokens": 0}}) == 0


def test_max_tokens_zero_omits_field(monkeypatch):

    conf = {"base_url": "http://x", "api_key": "", "model": "m",
            "extra": {"max_tokens": 0, "max_continuations": 0}}
    monkeypatch.setattr(providers, "_conf", lambda section: conf)
    captured = {}

    def fake_stream(url, key, payload, cont):
        captured.update(payload)
        captured["_cont"] = cont

        async def gen():
            if False:
                yield "", None
        return gen()

    monkeypatch.setattr(providers, "_stream_sse", fake_stream)
    asyncio.run(providers.llm_chat([{"role": "user", "content": "hi"}], stream=True))
    assert "max_tokens" not in captured
    assert captured["_cont"] == 0


def test_max_continuations_clamped():
    assert providers._max_continuations({"extra": {}}) == 4
    assert providers._max_continuations({"extra": {"max_continuations": 0}}) == 0
    assert providers._max_continuations({"extra": {"max_continuations": 99}}) == 10
    assert providers._max_continuations({"extra": {"max_continuations": "bad"}}) == 4




def test_build_web_query_uses_history_without_local_chunks(monkeypatch):

    seen = {}

    async def fake_llm(messages, **kwargs):
        seen["prompt"] = messages[0]["content"]
        return "道德经 第十六章 分段 思想", {
            "prompt_tokens": 1, "completion_tokens": 1,
            "total_tokens": 2, "estimated": False,
        }

    monkeypatch.setattr(rag, "llm_chat", fake_llm)
    history = [
        {"role": "user", "content": "《道德经》第十六章讲了什么"},
        {"role": "assistant", "content": "讲致虚极、守静笃与归根复命"},
    ]
    q, _ = asyncio.run(rag.build_web_query("那它分几段", [], history=history))
    assert seen, "有对话历史时必须调用模型构造检索式，不能直接抠关键词"
    assert "《道德经》第十六章" in seen["prompt"]
    assert "对话历史" in seen["prompt"]
    assert q == "道德经 第十六章 分段 思想"


def test_fallback_web_query_resolves_pronoun_from_history():
    q = rag._fallback_web_query(
        "它主要讲了什么", [],
        history=[{"role": "user", "content": "介绍一下《道德经》第十六章"}],
    )
    assert "道德经" in q


def test_build_context_reserves_space_for_web_results():
    local = [{"text": "本地" * 600, "source": None} for _ in range(6)]
    web = [{"text": "网页证据", "source": "web", "url": "https://example.com/a"}]
    ctx = rag.build_context(local + web, {"triples": []}, max_chars=3000)
    assert "网页证据" in ctx, "本地分块不能把联网证据全挤掉"
    assert "https://example.com/a" in ctx


def test_chat_stream_surfaces_hint_when_model_returns_no_text(monkeypatch, kb_id):

    from fastapi.testclient import TestClient

    from app.main import app

    async def fake_llm(messages, **kwargs):
        if kwargs.get("stream"):
            async def gen():
                yield providers._empty_output_hint(500, "length"), None
            return gen()
        return "独立检索词", None

    monkeypatch.setattr(rag, "llm_chat", fake_llm)
    with TestClient(app) as client:
        r = client.post(
            "/api/chat", json={"query": "复杂问题", "mode": "natural", "kb_id": kb_id}
        )
        assert r.status_code == 200
        assert "未收到回答正文" in r.text
        assert "生成 token" in r.text
