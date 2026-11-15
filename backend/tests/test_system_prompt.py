"""回归：系统提示词必须引导「理解 + 推理」，而不是逐字摘抄或直接拒答。

旧提示词「必须严格依据参考资料」+「不足就回答暂无相关信息」会让模型把
资料当成答案库做字面匹配，遇到归纳、解释、隐含结论类问题就直接放弃。
"""
import asyncio

from app import rag


def _collect(monkeypatch, **kwargs):
    captured = {}

    async def fake_rewrite(q, h):
        return q, None

    async def fake_retrieve(q, **_kwargs):
        chunks = [{"chunk_id": 1, "doc_id": 1,
                   "text": "原文片段：致虚极，守静笃。", "score": 0.9}]
        gctx = {"triples": [], "entities": [], "narrative": "", "notes": "", "paths": []}
        aux = {"prompt_tokens": 0, "completion_tokens": 0,
               "total_tokens": 0, "estimated": False}
        web = {"enabled": False, "count": 0, "error": "", "query": ""}
        return chunks, gctx, aux, web

    async def fake_llm(messages, **_kwargs):
        captured["system"] = messages[0]["content"]
        captured["user"] = messages[-1]["content"]

        async def gen():
            yield "基于理解的回答", None
        return gen()

    monkeypatch.setattr(rag, "rewrite_query", fake_rewrite)
    monkeypatch.setattr(rag, "retrieve", fake_retrieve)
    monkeypatch.setattr(rag, "llm_chat", fake_llm)

    async def run():
        return [ev async for ev in rag.answer_stream_events(
            "这篇文章分几段，每段的思想总结", [], **kwargs)]

    return captured, asyncio.run(run())


def test_system_prompt_unlocks_reasoning_instead_of_verbatim_copy():
    assert "必须严格依据" not in rag.SYSTEM_PROMPT
    assert "答案往往不在任何一条原句里" in rag.SYSTEM_PROMPT
    assert "推理链" in rag.SYSTEM_PROMPT
    assert "不编造" in rag.SYSTEM_PROMPT
    assert "片段" in rag.SYSTEM_PROMPT, "要提醒模型资料可能不是全文"
    assert "不要用一句「暂无相关信息」搪塞" in rag.SYSTEM_PROMPT
    # 联网模式口径必须一致，否则换模式又退回照本宣科
    assert "答案往往不在任何一条原句里" in rag.WEB_SYSTEM_PROMPT
    assert "必须严格依据" not in rag.WEB_SYSTEM_PROMPT


def test_answer_stream_uses_reasoning_system_prompt(monkeypatch):
    captured, events = _collect(monkeypatch)
    assert captured["system"] == rag.SYSTEM_PROMPT
    assert "【参考资料】" in captured["user"]
    assert any(ev["event"] == "delta" and ev["data"]["text"] == "基于理解的回答"
               for ev in events)


def test_web_mode_uses_web_system_prompt(monkeypatch):
    captured, _ = _collect(monkeypatch, mode_override="natural", web=True)
    assert captured["system"] == rag.WEB_SYSTEM_PROMPT
