"""G2 / WP2：指标计算、闸门阈值、prompt 晋级、配置 candidate 与 embedding 切换。"""

import json
import sys

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import audit, config, config_snapshots, db, prompts
from app.main import app
from evals import gate, metrics, run_eval


def test_metrics_toy_data():
    assert metrics.recall_at_k([1, 2, 3], [3], 6) == 1.0
    assert metrics.recall_at_k([1, 2, 3], [9], 6) == 0.0
    assert metrics.mrr_at_k([1, 2, 3], [2], 10) == 0.5
    assert metrics.mrr_at_k([1, 2, 3], [9], 10) == 0.0
    assert abs(metrics.ndcg_at_k([1, 2, 3], [2], 10) - (1.0 / np.log2(3))) < 1e-6
    assert metrics.percentile([10, 20, 30, 40], 50) == 25.0
    sup, cov = metrics.citation_support("结论一 [1]。结论二 [2]。", [
        {"n": 1, "text": "结论一 的具体资料"}, {"n": 2, "text": "无关文本"},
    ])
    assert sup == 0.5 and cov == 1.0
    agg = metrics.aggregate([
        {"recall@6": 1.0, "doc_recall@6": 1.0, "mrr@10": 1.0, "ndcg@10": 1.0,
         "latency_ms": 10, "total_tokens": 5, "expect_answerable": False, "abstained": True},
        {"recall@6": 0.0, "doc_recall@6": 0.0, "mrr@10": 0.0, "ndcg@10": 0.0,
         "latency_ms": 30, "total_tokens": 3, "expect_answerable": False, "abstained": False},
    ])
    assert agg["recall@6"] == 0.5 and agg["abstention_accuracy"] == 0.5
    assert agg["false_answer_rate"] == 0.5 and agg["total_tokens"] == 8
    assert agg["p50_latency_ms"] == 20.0 and agg["p95_latency_ms"] == 29.0


def test_gate_thresholds_and_relative_regression():
    base = {"confirmed": True, "metrics": {"recall@6": 0.90, "doc_recall@6": 0.92,
                                           "p95_latency_ms": 100.0}}
    good = {"recall@6": 0.90, "doc_recall@6": 0.92, "mrr@10": 0.75,
            "p95_latency_ms": 110.0, "acl_leaks": 0}
    passed, failures = gate.evaluate_gate(good, base)
    assert passed and failures == []

    unconfirmed = {**base, "confirmed": False}
    passed, failures = gate.evaluate_gate(good, unconfirmed)
    assert not passed and any("未人工确认" in f for f in failures)

    low = {**good, "recall@6": 0.80, "doc_recall@6": 0.85}
    passed, failures = gate.evaluate_gate(low, base, case_metrics=[{"id": "q1", "recall@6": 0}])
    assert not passed and any("recall@6" in f for f in failures) and any("q1" in f for f in failures)

    regressed = {**good, "mrr@10": 0.66}
    passed, failures = gate.evaluate_gate(regressed, base, last_good=good)
    assert not passed and any("相对回归" in f for f in failures)


def test_gate_run_persists_result_and_cli_exit_code(tmp_path, monkeypatch):
    base = tmp_path / "baseline.json"
    base.write_text(json.dumps({"confirmed": True, "metrics": {
        "recall@6": 0.90, "doc_recall@6": 0.92, "p95_latency_ms": 100.0}}), encoding="utf-8")
    with db.write_lock:
        cur = db.get_conn().execute(
            "INSERT INTO eval_runs(metrics,created_at) VALUES(?,?)",
            (json.dumps({"recall@6": 0.80, "doc_recall@6": 0.92, "mrr@10": 0.80}), 1.0),
        )
        db.get_conn().commit()
        rid = cur.lastrowid
    passed, failures = gate.gate_run(rid, base)
    assert not passed and failures
    assert db.get_conn().execute("SELECT gate_passed FROM eval_runs WHERE id=?", (rid,)).fetchone()[0] == 0
    monkeypatch.setattr(sys, "argv", ["gate.py", "--run-id", str(rid), "--baseline", str(base)])
    assert gate.main() == 2


def test_promote_prompt_requires_passing_run_and_hash(tmp_path, monkeypatch):
    from evals import promote_prompt
    before = prompts.get_prompt("system")
    draft = prompts.create_draft("system", before + "\n【测试版本】")
    old_hash = prompts.prompt_hash_all()
    with db.write_lock:
        cur = db.get_conn().execute(
            "INSERT INTO eval_runs(prompt_hash,metrics,gate_passed,created_at) VALUES(?,?,?,?)",
            (old_hash, "{}", 0, 1.0),
        )
        db.get_conn().commit()
        bad_run = cur.lastrowid
    monkeypatch.setattr(sys, "argv", ["promote_prompt.py", "--name", "system",
                                      "--version", str(draft["version"]), "--run-id", str(bad_run)])
    assert promote_prompt.main() == 2
    assert prompts.active_version("system")["version"] == 1

    with db.write_lock:
        db.get_conn().execute(
            "INSERT INTO eval_runs(prompt_hash,metrics,gate_passed,created_at) VALUES(?,?,?,?)",
            ("stale-hash", "{}", 1, 2.0),
        )
        db.get_conn().commit()
        stale_run = db.get_conn().execute("SELECT MAX(id) FROM eval_runs").fetchone()[0]
    monkeypatch.setattr(sys, "argv", ["promote_prompt.py", "--name", "system",
                                      "--version", str(draft["version"]), "--run-id", str(stale_run)])
    assert promote_prompt.main() == 2

    with db.write_lock:
        db.get_conn().execute(
            "INSERT INTO eval_runs(prompt_hash,metrics,gate_passed,created_at) VALUES(?,?,?,?)",
            (old_hash, "{}", 1, 3.0),
        )
        db.get_conn().commit()
        ok_run = db.get_conn().execute("SELECT MAX(id) FROM eval_runs").fetchone()[0]
    monkeypatch.setattr(sys, "argv", ["promote_prompt.py", "--name", "system",
                                      "--version", str(draft["version"]), "--run-id", str(ok_run)])
    assert promote_prompt.main() == 0
    assert prompts.active_version("system")["version"] == draft["version"]
    assert prompts.get_prompt("system").endswith("【测试版本】")
    assert db.get_conn().execute(
        "SELECT status FROM prompt_versions WHERE name='system' AND version=1"
    ).fetchone()["status"] == "retired"


def test_run_eval_produces_report_and_eval_run(tmp_path, monkeypatch):
    async def _fake_embed(texts, return_usage=False):
        vecs = [np.ones(4, dtype=np.float32) for _ in texts]
        return (vecs, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}) if return_usage else vecs
    monkeypatch.setattr("app.providers.embed_texts", _fake_embed)
    dataset = tmp_path / "tiny.jsonl"
    dataset.write_text(json.dumps({"id": "t1", "question": "问题", "gold_chunk_ids": [1],
                                   "expect_answerable": True}), encoding="utf-8")
    out = tmp_path / "report.json"
    report = run_eval.run_suite(dataset, mode="vector", no_generate=True, out=out)
    assert report["metrics"]["cases"] == 1
    assert out.is_file()
    row = db.get_conn().execute("SELECT * FROM eval_runs WHERE id=?", (report["run_id"],)).fetchone()
    assert row["prompt_hash"] == prompts.prompt_hash_all()
    assert json.loads(row["metrics"])["cases"] == 1


def test_settings_high_risk_gate_candidate_not_applied_until_approved(tmp_path, monkeypatch):
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"confirmed": True, "metrics": {
        "recall@6": 0.0, "doc_recall@6": 0.0, "p95_latency_ms": 0}}), encoding="utf-8")
    golden = tmp_path / "golden.jsonl"
    golden.write_text(json.dumps({"id": "g1", "question": "问题", "gold_chunk_ids": []}), encoding="utf-8")
    monkeypatch.setenv("RAG_EVAL_BASELINE", str(baseline))
    monkeypatch.setenv("RAG_GOLDEN_DATASET", str(golden))
    assert config_snapshots.gating_active() is True

    before_model = config.get_settings()["llm"]["model"]
    with TestClient(app) as client:
        r = client.put("/api/settings", json={"llm": {"model": "candidate-model-v2"}})
        assert r.status_code == 200
        body = r.json()
        assert body.get("eval_required") is True
        sid = body["snapshot_id"]
        assert config.get_settings()["llm"]["model"] == before_model, "闸门未通过前配置不得生效"
        snap = db.get_conn().execute("SELECT status FROM config_snapshots WHERE id=?", (sid,)).fetchone()
        assert snap["status"] == "candidate"

        # 闸门失败 → 丢弃候选并记录 config.rollback，配置仍不变
        run = client.post("/api/evals/run", json={
            "mode": "vector", "no_generate": True, "snapshot_id": sid,
        })
        assert run.status_code == 200
        assert run.json()["gate"]["passed"] is False
        assert config.get_settings()["llm"]["model"] == before_model
        assert db.get_conn().execute(
            "SELECT COUNT(*) c FROM audit_log WHERE action='config.rollback'"
        ).fetchone()["c"] >= 1
        assert db.get_conn().execute(
            "SELECT status FROM config_snapshots WHERE id=?", (sid,)
        ).fetchone()["status"] == "rejected"


def test_embedding_pending_and_active_transition(kb_id):
    did = db.insert_document("a.md", ".md", 1, "", kb_id=kb_id)
    db.insert_chunks(did, "old::tag", [(0, "内容", None)])
    old_tag = config.active_embed_tag(config.get_settings())
    assert config_snapshots.begin_embedding_transition("new::tag") == 1
    assert db.get_setting("index.pending_embed_tag") == "new::tag"
    assert config.active_embed_tag(config.get_settings()) == old_tag, "重嵌入未完成前必须继续用旧 tag"
    with pytest.raises(ValueError):
        config_snapshots.complete_embedding_transition()
    with db.write_lock:
        db.get_conn().execute("UPDATE ingestion_jobs SET status='done' WHERE kind='reembed'")
        db.get_conn().commit()
    assert config_snapshots.complete_embedding_transition() == "new::tag"
    assert config.active_embed_tag(config.get_settings()) == "new::tag"
    assert db.get_setting("index.pending_embed_tag") == ""
    assert audit.verify_chain()["ok"] is True
