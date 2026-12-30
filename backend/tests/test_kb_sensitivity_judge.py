"""补齐交付缺口：知识库默认密级入口、出域密级判定与 evals/judge.py 裁判。"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import audit, authz, config, db, policy
from app.main import app
from evals import judge, run_eval


def test_kb_sensitivity_entry_and_egress_enforcement(kb_id):
    cfg = config.get_settings()
    cloud = json.loads(json.dumps(cfg))
    cloud["llm"] = {**cloud["llm"], "provider": "siliconflow_free",
                    "base_url": "https://api.siliconflow.cn/v1", "model": "Qwen/Qwen2.5-7B-Instruct"}
    config.set_settings_override(cloud)
    try:
        with TestClient(app) as client:
            # 未设置机密库：云端端点可用，仅提示 L1 可用
            before = client.get("/api/health").json()["egress"]
            assert before["local_ready"] is False
            assert before["confidential_kbs"] == 0

            # 新建知识库可直接设默认密级，机密库自动启用 strict 脱敏
            r = client.post("/api/kbs", json={"name": "机密资料库", "default_sensitivity": 2})
            assert r.status_code == 200
            sec_kb = r.json()["id"]
            row = db.get_kb(sec_kb)
            assert row["default_sensitivity"] == 2
            assert row["redaction_policy"] == "strict"
            assert client.get("/api/health").json()["egress"]["confidential_kbs"] >= 1
            with pytest.raises(policy.EgressBlocked) as ei:
                policy.egress_check(2, section="llm", cfg=cloud)
            assert "本地模型" in str(ei.value)

            # 升密同步提升存量低密级文档；降密不下调已标注文档
            did = db.insert_document("old.txt", ".txt", 10, "", kb_id=kb_id)
            assert db.get_document(did)["sensitivity"] == 1
            up = client.put(f"/api/kbs/{kb_id}", json={
                "name": "普通库", "default_sensitivity": 3})
            assert up.status_code == 200 and up.json()["upgraded_docs"] == 1
            assert db.get_document(did)["sensitivity"] == 3
            down = client.put(f"/api/kbs/{kb_id}", json={"name": "普通库", "default_sensitivity": 1})
            assert down.status_code == 200 and down.json()["upgraded_docs"] == 0
            assert db.get_document(did)["sensitivity"] == 3
            assert any(x["action"] == "kb.sensitivity.update" for x in audit.query_events()["events"])

            # 非法密级拒绝
            assert client.put(f"/api/kbs/{kb_id}", json={
                "name": "普通库", "default_sensitivity": 9}).status_code == 400
    finally:
        config.set_settings_override(None)


def test_judge_faithfulness_and_run_eval_integration(monkeypatch, tmp_path, kb_id):
    calls = []

    async def fake_llm_json(messages, **kwargs):
        calls.append(messages[0]["content"])
        return {"score": 0.5, "reason": "部分陈述为解释性说明"}

    monkeypatch.setattr("app.providers.llm_json", fake_llm_json)
    res = asyncio.run(judge.judge_faithfulness("结论[1]", [{"n": 1, "text": "原文"}]))
    assert res and res["score"] == 0.5 and res["prompt_hash"] == judge.PROMPT_HASH
    assert "结论[1]" in calls[0] and "原文" in calls[0]

    async def broken(messages, **kwargs):
        return {"unexpected": True}

    monkeypatch.setattr("app.providers.llm_json", broken)
    assert asyncio.run(judge.judge_faithfulness("结论[1]", [])) is None

    # run_eval --judge 在 --generate 下产出 faithfulness 与裁判元数据
    async def fake_gen(messages, **kwargs):
        async def gen():
            yield "被资料支持的回答[1]", None
        return gen()

    async def fake_retrieve(q, **kwargs):
        return ([{"chunk_id": 11, "doc_id": db.list_documents(kb_id)[0]["id"] if db.list_documents(kb_id) else 1,
                  "text": "被资料支持的原文", "score": 1.0}],
                {"triples": [], "entities": [], "narrative": "", "notes": "", "paths": []},
                {"total_tokens": 0}, {"enabled": False, "count": 0, "error": "", "query": ""})

    import app.rag as rag
    monkeypatch.setattr(rag, "llm_chat", fake_gen)
    monkeypatch.setattr(rag, "retrieve", fake_retrieve)
    monkeypatch.setattr("app.providers.llm_json", fake_llm_json)
    ds = tmp_path / "case.jsonl"
    ds.write_text(json.dumps({"id": "q1", "question": "问题", "expect_answerable": True},
                             ensure_ascii=False) + "\n", encoding="utf-8")
    report = run_eval.run_suite(ds, no_generate=False, use_judge=True, out=tmp_path / "r.json")
    assert report["judge"] and report["judge"]["prompt_hash"] == judge.PROMPT_HASH
    assert report["cases"][0]["faithfulness"] == 0.5
