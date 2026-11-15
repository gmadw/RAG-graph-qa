"""回归：客户端中途断开 SSE，后台生成仍应跑完并把完整回答写库。

旧实现把生成放在 StreamingResponse 的生成器里，切页 / 预览面板重建导致
连接断开时生成器被取消，只留下「本轮回答未完成」占位。
"""
import asyncio

from app import db, rag
from app.main import ChatIn, chat


def _consume_until_assistant(chat_id, loops=100):
    for _ in range(loops):
        msgs = db.get_messages(chat_id)
        if any(m["role"] == "assistant" for m in msgs):
            return msgs
    return db.get_messages(chat_id)


def test_generation_survives_client_disconnect(monkeypatch, kb_id):
    async def fake_events(query, history, **kwargs):
        yield {"event": "meta", "data": {"refs": []}}
        await asyncio.sleep(0.01)
        yield {"event": "delta", "data": {"text": "第一段"}}
        await asyncio.sleep(0.01)
        yield {"event": "delta", "data": {"text": "第二段"}}
        yield {"event": "done", "data": {}}

    monkeypatch.setattr(rag, "answer_stream_events", fake_events)

    async def scenario():
        resp = await chat(ChatIn(query="切页中断测试", kb_id=kb_id))
        chat_id = int(resp.headers["X-Chat-Id"])
        it = resp.body_iterator
        first = await it.__anext__()
        assert first.startswith("event: chat")
        # 模拟浏览器切页 / 预览面板重建：只关闭响应生成器，不取消后台任务
        await it.aclose()
        for _ in range(100):
            await asyncio.sleep(0.01)
            msgs = db.get_messages(chat_id)
            if any(m["role"] == "assistant" for m in msgs):
                return chat_id, msgs
        return chat_id, db.get_messages(chat_id)

    chat_id, msgs = asyncio.run(scenario())
    assert msgs[-1]["role"] == "assistant"
    assert msgs[-1]["content"] == "第一段第二段", "断开连接不应把回答截断成占位"


def test_placeholder_only_when_model_returns_nothing(monkeypatch, kb_id):
    """没有任何正文时仍写占位，便于用户区分「模型无输出」与「连接中断」。"""
    async def fake_events(query, history, **kwargs):
        yield {"event": "meta", "data": {"refs": []}}
        yield {"event": "done", "data": {}}

    monkeypatch.setattr(rag, "answer_stream_events", fake_events)

    async def scenario():
        resp = await chat(ChatIn(query="空输出测试", kb_id=kb_id))
        chat_id = int(resp.headers["X-Chat-Id"])
        # 正常读完整个流
        async for _chunk in resp.body_iterator:
            pass
        return chat_id

    chat_id = asyncio.run(scenario())
    msgs = _consume_until_assistant(chat_id, loops=1)
    assert msgs[-1]["role"] == "assistant"
    assert "本轮回答未完成" in msgs[-1]["content"]
