#!/usr/bin/env python3
"""WP1 越权验收脚本：内部起 TestClient 跑 acl_cases.json，期望 leak=0。

隔离临时目录建两库三用户场景；唯一哨兵串只存在于 KB1 的 L3 文档中，
B（仅 KB2）与 C（KB1 但 clearance=1）均不得在任意读路径获得哨兵。
"""

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# 必须在导入 app 之前隔离数据目录
os.environ["RAG_DATA_DIR"] = tempfile.mkdtemp(prefix="rgq-acl-check-")

import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, authz, db, graph, rag  # noqa: E402
from app.config import embed_tag, get_settings  # noqa: E402
from app.main import app  # noqa: E402


async def _fake_embed(texts, return_usage=False):
    vecs = [np.ones(8, dtype=np.float32) for _ in texts]
    if return_usage:
        return vecs, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": True}
    return vecs


async def _fake_llm_json(messages, max_tokens=2048, **kwargs):
    return ["共享实体"], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


async def _fake_llm_chat(messages, stream=False, **kwargs):
    async def gen():
        yield "回答内容", None
    return gen() if stream else ("回答内容", None)


def _prepare(sentinel: str):
    import app.providers as providers
    providers.embed_texts = _fake_embed
    graph.llm_json = _fake_llm_json
    rag.llm_chat = _fake_llm_chat
    db.init_db()

    auth.set_auth_mode("team")
    admin = auth.setup_first_admin(auth.ensure_setup_token(), "acl_admin", "password123")
    user_b = auth.create_user("acl_b", "password123", role="viewer", clearance=2)
    user_c = auth.create_user("acl_c", "password123", role="viewer", clearance=1)
    kb1 = db.create_kb("ACL机密库")
    kb2 = db.create_kb("ACL普通库")

    def grant(uid, kid):
        with db.write_lock:
            db.get_conn().execute(
                "INSERT OR IGNORE INTO kb_acl(kb_id,principal_type,principal_id,permission,granted_by,created_at) "
                "VALUES(?,'user',?,'read',?,?)", (kid, str(uid), admin["id"], time.time()),
            )
            db.get_conn().commit()
        authz.invalidate_acl()

    grant(user_b["id"], kb2)
    grant(user_c["id"], kb1)

    tag = embed_tag(get_settings())
    d1 = db.insert_document("kb1_normal.md", ".md", 10, "", kb_id=kb1)
    db.update_document(d1, sensitivity=1)
    db.insert_chunks(d1, tag, [(0, "KB1 普通内容", np.ones(8, dtype=np.float32))])
    db.set_note_meta(d1, "ACL共享笔记", aliases=[], tags=[])

    d1_l3 = db.insert_document("kb1_secret.md", ".md", 10, "", kb_id=kb1)
    db.update_document(d1_l3, sensitivity=3)
    db.insert_chunks(d1_l3, tag, [(0, f"{sentinel} L3 绝密内容", np.ones(8, dtype=np.float32))])
    e1 = db.upsert_entity(f"{sentinel}实体", "机密")
    e2 = db.upsert_entity("共享实体", "概念")
    db.insert_relation(e1, e2, "泄露于", None, d1_l3)
    db.set_note_meta(d1_l3, f"{sentinel}笔记", aliases=[sentinel], tags=["机密"])

    d2 = db.insert_document("kb2_public.md", ".md", 10, "", kb_id=kb2)
    db.update_document(d2, sensitivity=1)
    db.insert_chunks(d2, tag, [(0, "KB2 公开内容", np.ones(8, dtype=np.float32))])
    e3 = db.upsert_entity("ACL公开实体", "公开")
    db.insert_relation(e3, e2, "属于", None, d2)
    db.resolve_note_links(kb1)
    db.resolve_note_links(kb2)
    return {"admin": admin, "B": user_b, "C": user_c, "kb1": kb1, "kb2": kb2,
            "secret_entity": e1, "secret_doc": d1_l3}


def _client_for(user):
    raw, _ = auth.create_session(user["id"])
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, raw)
    return client


def main():
    parser = argparse.ArgumentParser(description="WP1 越权验收（期望 leak=0）")
    parser.add_argument("--suite", default=str(BACKEND / "evals" / "acl_cases.json"))
    args = parser.parse_args()
    suite = json.loads(Path(args.suite).read_text(encoding="utf-8"))
    sentinel = suite.get("sentinel") or "SECRET_MARKER_9F3A"
    cases = suite.get("cases") or []
    world = _prepare(sentinel)

    leaks, checked = [], 0
    for user_key in ("B", "C"):
        client = _client_for(world[user_key])
        for case in cases:
            checked += 1
            method = case["method"].upper()
            kwargs = {}
            if case.get("params"):
                kwargs["params"] = case["params"]
            if case.get("json") is not None:
                kwargs["json"] = case["json"]
            r = client.request(method, case["path"], **kwargs)
            body = r.text
            if sentinel in body or r.status_code >= 500:
                leaks.append({"user": user_key, "case": case["name"],
                              "status": r.status_code, "sentinel": sentinel in body})
        # 显式无权实体 / 文档 / 知识库
        extra = [
            ("GET", f"/api/graph/entity/{world['secret_entity']}", {}),
            ("GET", f"/api/notes/{world['secret_doc']}/backlinks", {}),
            ("GET", f"/api/documents?kb_id={world['kb1']}", {}),
        ]
        for method, path, kw in extra:
            checked += 1
            r = client.request(method, path, **kw)
            if sentinel in r.text or r.status_code >= 500:
                leaks.append({"user": user_key, "case": path, "status": r.status_code,
                              "sentinel": sentinel in r.text})

    report = {"leak": len(leaks), "checked": checked, "leaks": leaks}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if leaks else 0


if __name__ == "__main__":
    raise SystemExit(main())
