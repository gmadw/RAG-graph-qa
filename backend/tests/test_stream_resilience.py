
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

    async def fake_events(query, history, **kwargs):
        yield {"event": "meta", "data": {"refs": []}}
        yield {"event": "done", "data": {}}

    monkeypatch.setattr(rag, "answer_stream_events", fake_events)

    async def scenario():
        resp = await chat(ChatIn(query="空输出测试", kb_id=kb_id))
        chat_id = int(resp.headers["X-Chat-Id"])

        async for _chunk in resp.body_iterator:
            pass
        return chat_id

    chat_id = asyncio.run(scenario())
    msgs = _consume_until_assistant(chat_id, loops=1)
    assert msgs[-1]["role"] == "assistant"
    assert "本轮回答未完成" in msgs[-1]["content"]
