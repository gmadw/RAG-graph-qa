#!/usr/bin/env python3
"""评测运行器：对 golden JSONL 执行线上同一套检索/生成链路，落 eval_runs 与 JSON 报告。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import authz, config, db, prompts, rag  # noqa: E402
from evals import judge  # noqa: E402
from evals.metrics import aggregate, citation_support, recall_at_k, doc_recall_at_k, mrr_at_k, ndcg_at_k  # noqa: E402

ROOT = BACKEND.parent
EVALS_DIR = BACKEND / "evals"


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), stderr=subprocess.DEVNULL
        ).decode().strip()
    except Exception:
        return ""


def _load_dataset(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        obj = json.loads(line)
        if obj.get("question"):
            rows.append(obj)
    return rows


def run_suite(dataset: str | Path, *, kb: int | None = None, mode: str | None = None,
              limit: int | None = None, no_generate: bool = True,
              snapshot_id: int | None = None, out: str | Path | None = None,
              use_judge: bool = False) -> dict:
    db.init_db()
    prompts.ensure_seeded()
    rows = _load_dataset(Path(dataset))
    if limit:
        rows = rows[:limit]
    if not rows:
        raise ValueError("数据集为空")

    snapshot = None
    cfg_override = None
    if snapshot_id is not None:
        row = db.get_conn().execute(
            "SELECT * FROM config_snapshots WHERE id=?", (snapshot_id,)
        ).fetchone()
        if not row:
            raise ValueError(f"配置快照 {snapshot_id} 不存在")
        snapshot = dict(row)
        after = json.loads(snapshot.get("after_json") or "{}")
        merged = config.get_settings()
        merged.update({k: v for k, v in after.items() if isinstance(v, dict) and k in merged})
        cfg_override = merged

    t_start = time.perf_counter()
    case_metrics = []
    judge_meta = []
    if cfg_override is not None:
        config.set_settings_override(cfg_override)
    try:
        async def _run_all():
            for case in rows:
                t0 = time.perf_counter()
                q = str(case["question"])
                scope = authz.narrow_scope(
                    authz.AccessScope.all(), case.get("kb_id") if case.get("kb_id") is not None else kb
                )
                eff_mode = mode or "hybrid"
                chunks, gctx, _aux, _web = await rag.retrieve(q, mode_override=eff_mode, scope=scope)
                chunk_ids = [c.get("chunk_id") for c in chunks]
                doc_ids = [c.get("doc_id") for c in chunks]
                gold_chunks = case.get("gold_chunk_ids") or []
                gold_docs = case.get("gold_doc_ids") or []
                item = {
                    "id": case.get("id"),
                    "expect_answerable": case.get("expect_answerable", True),
                    "recall@6": recall_at_k(chunk_ids, gold_chunks, 6),
                    "doc_recall@6": doc_recall_at_k(doc_ids, gold_docs, 6),
                    "mrr@10": mrr_at_k(chunk_ids, gold_chunks, 10),
                    "ndcg@10": ndcg_at_k(chunk_ids, gold_chunks, 10),
                    "total_tokens": 0,
                }
                if not no_generate:
                    answer, refs, stats = "", [], {}
                    async for ev in rag.answer_stream_events(q, [], mode_override=eff_mode, scope=scope):
                        data = ev.get("data") or {}
                        if ev["event"] == "delta":
                            answer += str(data.get("text") or "")
                        elif ev["event"] == "meta":
                            refs = data.get("refs") or []
                        elif ev["event"] == "stats":
                            stats = data
                    sup, cov = citation_support(answer, refs)
                    abstained = ("暂无相关信息" in answer or "未找到足够信息" in answer or not answer.strip())
                    item.update({
                        "citation_support_rate": sup,
                        "citation_coverage": cov,
                        "abstained": abstained,
                        "total_tokens": int(stats.get("total_tokens") or 0),
                    })
                    if use_judge:
                        res = await judge.judge_faithfulness(answer, refs)
                        if res is not None:
                            item["faithfulness"] = res["score"]
                            judge_meta.append(res)
                item["latency_ms"] = round((time.perf_counter() - t0) * 1000)
                case_metrics.append(item)
        asyncio.run(_run_all())
    finally:
        config.set_settings_override(None)

    metrics = aggregate(case_metrics)
    cfg = config.get_settings()
    index_version = str(db.get_setting("index.active_embed_tag") or config.embed_tag(cfg))
    prompt_hash = prompts.prompt_hash_all()
    model_sig = f"{cfg.get('llm', {}).get('provider', '')}::{cfg.get('llm', {}).get('model', '')}"
    now = time.time()
    with db.write_lock:
        conn = db.get_conn()
        cur = conn.execute(
            "INSERT INTO eval_runs(kind,git_sha,index_version,prompt_hash,model_sig,kb_id,"
            "dataset,metrics,gate_passed,gate_detail,config_snapshot_id,created_at,finished_at) "
            "VALUES('golden',?,?,?,?,?,?,?,NULL,'{}',?,?,?)",
            (_git_sha(), index_version, prompt_hash, model_sig, kb,
             str(dataset), json.dumps(metrics, ensure_ascii=False), snapshot_id, now, now),
        )
        conn.commit()
        run_id = cur.lastrowid
    from app import audit
    audit.audit_event("eval.run", resource_type="eval_run", resource_id=run_id, kb_id=kb,
                      params={"dataset": str(dataset)[:160], "mode": mode or "hybrid",
                              "cases": len(rows), "prompt_hash": prompt_hash,
                              "snapshot_id": snapshot_id,
                              "recall_at_6": metrics.get("recall_at_6")})
    report = {
        "run_id": run_id, "dataset": str(dataset), "mode": mode or "hybrid",
        "no_generate": no_generate, "snapshot_id": snapshot_id,
        "git_sha": _git_sha(), "index_version": index_version,
        "prompt_hash": prompt_hash, "model_sig": model_sig,
        "duration_ms": round((time.perf_counter() - t_start) * 1000),
        "metrics": metrics, "cases": case_metrics,
        "judge": ({"model": judge_meta[0]["model"], "prompt_hash": judge_meta[0]["prompt_hash"],
                   "cases": len(judge_meta)} if judge_meta else None),
    }
    if out:
        out_path = Path(out)
    else:
        reports = EVALS_DIR / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        out_path = reports / f"eval-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{run_id}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_path"] = str(out_path)
    return report


def main():
    parser = argparse.ArgumentParser(description="运行 golden 评测集")
    parser.add_argument("--dataset", default=str(EVALS_DIR / "golden" / "baseline.jsonl"))
    parser.add_argument("--kb", type=int, default=None)
    parser.add_argument("--mode", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--no-generate", action="store_true", default=True)
    parser.add_argument("--generate", dest="no_generate", action="store_false")
    parser.add_argument("--snapshot-id", type=int, default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--judge", action="store_true", help="启用 LLM 裁判计算 faithfulness")
    args = parser.parse_args()
    report = run_suite(
        args.dataset, kb=args.kb, mode=args.mode, limit=args.limit,
        no_generate=args.no_generate, snapshot_id=args.snapshot_id, out=args.out,
        use_judge=args.judge,
    )
    print(json.dumps({"run_id": report["run_id"], "metrics": report["metrics"],
                      "report_path": report["report_path"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
