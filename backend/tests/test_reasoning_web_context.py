"""回归：推理模型空输出 + 联网检索上下文。

覆盖两类真实故障：
1) 本地/推理模型把内容放在 reasoning_content 或 <think> 里，只认 content 会导致
   「引用正常、耗时很久、回答全空」；
2) 纯联网模式没有本地检索资料时，联网检索式曾直接退化为抠当前问题关键词，
   多轮追问完全丢掉上下文。
"""
import asyncio
import json
from contextlib import asynccontextmanager

from app import providers, rag


# ---------- 假 HTTP 流 ----------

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
    """按调用次序返回不同的 SSE 行，用于验证自动续写。"""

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


# ---------- 推理模型兼容 ----------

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
    """推理模型只输出思考时先自动续写；仍无正文才给诊断，且不倒出思维链。"""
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
    """finish_reason=length 时带着已写内容继续请求，正文首尾相接。"""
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
    # 续写请求必须带上已生成内容 + 继续指令，否则模型会从头重写
    msgs = fake.payloads[1]["messages"]
    assert msgs[-2] == {"role": "assistant", "content": "第一段"}
    assert "继续" in msgs[-1]["content"]


def test_usage_is_summed_across_continuations(monkeypatch):
    """多轮续写的 prompt 会重复计费，用量必须累加而不是只留最后一轮。"""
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
    """SiliconFlow 等服务商每个分块都带 usage，且是「截至当前的累计值」。

    逐块相加会把用量放大几十倍（曾把 1 万 prompt 算成 22 万、速率虚高上千
    tok/s）：同一轮内必须以最后一个快照为准。
    """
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
    """OpenAI include_usage 风格（仅末块带 usage、choices 为空）口径不变。"""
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
    # 无 details 字段（非推理模型 / Embedding）时归零，不报错
    assert providers._norm_usage({"prompt_tokens": 5, "completion_tokens": 2})["reasoning_tokens"] == 0
    assert providers._norm_usage({"input_tokens": 5, "output_tokens": 2})["reasoning_tokens"] == 0


def test_compose_stats_tps_excludes_reasoning_tokens(monkeypatch):
    """tok/s 是正文输出速度：思考 token 花在首字之前，不能除以更短的正文窗口。"""

    class _FakeTime:
        now = 100.0

        @staticmethod
        def perf_counter():
            return _FakeTime.now

    monkeypatch.setattr(rag, "time", _FakeTime)
    usage = {"prompt_tokens": 5000, "completion_tokens": 1000, "total_tokens": 6000,
             "reasoning_tokens": 800, "estimated": False}
    _FakeTime.now = 105.0  # 生成结束时刻，t0=100 → latency 5000ms
    stats = rag._compose_stats("m", [], "正文", usage, t0=100.0, ttft_ms=1000)
    # latency = 5000ms，gen = 5000 - 1000（首字前是思考阶段）= 4000ms
    assert stats["gen_ms"] == 4000
    assert stats["tps"] == 50.0, "应为 (1000-800)/4s = 50 tok/s，而不是 1000/4s = 250"
    assert stats["reasoning_tokens"] == 800


def test_compose_stats_tps_falls_back_without_reasoning_breakdown(monkeypatch):
    """供应商不拆分思考 token 时，速度改按可见正文估算（与前端实时速率同口径）。

    这也是对 usage 口径异常的兜底：即使 completion_tokens 被供应商算错/放大，
    速度也只由用户实际看到的正文决定，不会出现天价 tok/s。
    """

    class _FakeTime:
        now = 100.0

        @staticmethod
        def perf_counter():
            return _FakeTime.now

    monkeypatch.setattr(rag, "time", _FakeTime)
    _FakeTime.now = 105.0
    # 模拟 usage 异常放大：completion 远超正文实际 token 量
    usage = {"prompt_tokens": 5000, "completion_tokens": 40000, "total_tokens": 45000,
             "reasoning_tokens": 0, "estimated": False}
    answer = "这是一段八个字的正文"  # 10 个 CJK 字 → 估算 10 token
    stats = rag._compose_stats("m", [], answer, usage, t0=100.0, ttft_ms=1000)
    # gen 窗口 = 5s 总耗时 - 1s 首字 = 4s
    assert stats["tps"] == 2.5, "应为 10 tok / 4s = 2.5，而不是 40000/4 = 10000"


def test_compose_stats_tps_uses_real_body_tokens_when_reasoning_reported(monkeypatch):
    """供应商回报思考 token 时，用真实正文 token 数（c - rt）而非字符估算。"""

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
    assert stats["tps"] == 25.0  # (400-300) tok / 4s（5s 总耗时 - 1s 首字）
    assert stats["reasoning_tokens"] == 300


def test_compose_stats_tps_none_when_all_reasoning(monkeypatch):
    """completion 全是思考 token（或正文为空）时不显示速度，而不是 0.0。"""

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
    """续写轮失败（如追加历史后超出上下文）不能把已有正文一起丢掉。"""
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
    assert providers._default_max_tokens({"extra": {"max_tokens": 0}}) == 0  # 0 = 不限制


def test_max_tokens_zero_omits_field(monkeypatch):
    """max_tokens=0 时不传该字段，交给服务端（llama.cpp 可一直生成到上下文用满）。"""
    conf = {"base_url": "http://x", "api_key": "", "model": "m",
            "extra": {"max_tokens": 0, "max_continuations": 0}}
    monkeypatch.setattr(providers, "_conf", lambda section: conf)
    captured = {}

    def fake_stream(url, key, payload, cont):
        captured.update(payload)
        captured["_cont"] = cont

        async def gen():
            if False:  # pragma: no cover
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


# ---------- 联网检索上下文 ----------

def test_build_web_query_uses_history_without_local_chunks(monkeypatch):
    """纯联网模式（无本地资料）也必须结合对话历史构造检索式。"""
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
    """端到端：纯模型模式下模型只有思考、没有正文时，用户看到诊断而非空白气泡。"""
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
