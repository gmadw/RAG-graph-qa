"""问答会话可恢复性契约：chat_id 尽早下发 + 消息时间字段。

前端切换页面 / 刷新后，靠响应头 X-Chat-Id 与首个 SSE chat 事件定位会话，
再用 /api/chats/{id}/messages 的 created_at 展示时间。任一契约变动，
问答记录都会「看不见」，因此在这里固定下来。
"""
import json

from fastapi.testclient import TestClient

from app.main import app


def _sse_events(text):
    """把 SSE 响应体拆成 [(event, data_dict)]。"""
    out = []
    for part in text.strip().split("\n\n"):
        ev, data = None, {}
        for line in part.splitlines():
            if line.startswith("event: "):
                ev = line[7:].strip()
            elif line.startswith("data: "):
                try:
                    data = json.loads(line[6:])
                except json.JSONDecodeError:
                    data = {}
        if ev:
            out.append((ev, data))
    return out


def test_chat_stream_exposes_chat_id_immediately(kb_id):
    with TestClient(app) as client:
        r = client.post("/api/chat", json={"query": "测试会话恢复", "kb_id": kb_id})
        assert r.status_code == 200
        chat_id = int(r.headers.get("X-Chat-Id") or 0)
        assert chat_id > 0, "响应头必须带 X-Chat-Id，fetch 一返回就能持久化会话归属"

        events = _sse_events(r.text)
        assert events, "SSE 流不应为空"
        assert events[0][0] == "chat", "首个事件必须是 chat：生成中断前来得及记住 chat_id"
        assert events[0][1]["chat_id"] == chat_id
        assert events[-1][0] == "end"
        assert any(e[0] == "end" and e[1]["chat_id"] == chat_id for e in events)

        chats = client.get("/api/chats").json()
        assert any(c["id"] == chat_id and c["created_at"] > 0 for c in chats)

        msgs = client.get(f"/api/chats/{chat_id}/messages").json()
        assert msgs, "问答消息必须落库，否则切页 / 刷新后无法恢复记录"
        assert all(m["created_at"] > 0 for m in msgs), "每条消息都要有发送时间"
        assert msgs[0]["role"] == "user" and msgs[0]["content"] == "测试会话恢复"


def test_existing_chat_reuses_id_and_keeps_timestamps(kb_id):
    """已有会话沿用 id，且历史消息按时间可恢复（前端 restoreLastChat 的路径）。"""
    from app import db

    cid = db.create_chat("既有会话", kb_id=kb_id)
    db.add_message(cid, "user", "先前的问题")
    db.add_message(cid, "assistant", "先前的回答")
    with TestClient(app) as client:
        r = client.post("/api/chat", json={"query": "继续追问", "chat_id": cid, "kb_id": kb_id})
        assert r.status_code == 200
        assert int(r.headers.get("X-Chat-Id") or 0) == cid
        events = _sse_events(r.text)
        assert events[0] == ("chat", {"chat_id": cid, "kb_id": kb_id})
        msgs = client.get(f"/api/chats/{cid}/messages").json()
        assert [m["content"] for m in msgs[:2]] == ["先前的问题", "先前的回答"]
        assert all(m["created_at"] > 0 for m in msgs)
