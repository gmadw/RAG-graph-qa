#!/usr/bin/env python3
"""回归闸门：按 §5.2 绝对阈值 + 相对回归判定，失败退出码 2。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import db  # noqa: E402

BASELINE_PATH = BACKEND / "evals" / "baseline.json"
CORE_METRICS = ("recall@6", "doc_recall@6", "mrr@10", "citation_support_rate")
MAX_RELATIVE_DROP = 0.02


def evaluate_gate(metrics: dict, baseline: dict, last_good: dict | None = None,
                  case_metrics: list[dict] | None = None) -> tuple[bool, list[str]]:
    """返回 (passed, failures)；所有阈值来自 §5.2。"""
    failures = []
    if not baseline.get("confirmed"):
        failures.append("baseline.json 未人工确认（confirmed != true），禁止作为闸门基线")
        return False, failures

    m = metrics or {}
    b = baseline.get("metrics") or baseline

    def getb(key, default=None):
        return b.get(key, default)

    recall_floor = max(0.85, float(getb("recall@6", 0.85)) - MAX_RELATIVE_DROP)
    if float(m.get("recall@6") or 0) < recall_floor:
        failures.append(f"recall@6={m.get('recall@6'):.4f} < 闸门下限 {recall_floor:.4f}")
    doc_floor = max(0.90, float(getb("doc_recall@6", 0.90)) - MAX_RELATIVE_DROP)
    if float(m.get("doc_recall@6") or 0) < doc_floor:
        failures.append(f"doc_recall@6={m.get('doc_recall@6'):.4f} < 闸门下限 {doc_floor:.4f}")
    if float(m.get("mrr@10") or 0) < 0.70:
        failures.append(f"mrr@10={m.get('mrr@10'):.4f} < 0.70")

    for key, floor in (("citation_support_rate", 0.95), ("citation_coverage", 0.95),
                       ("faithfulness", 0.90)):
        if m.get(key) is not None and float(m[key]) < floor:
            failures.append(f"{key}={m[key]:.4f} < {floor}")
    if m.get("abstention_accuracy") is not None and float(m["abstention_accuracy"]) < 0.80:
        failures.append(f"abstention_accuracy={m['abstention_accuracy']:.4f} < 0.80")
    if m.get("false_answer_rate") is not None and float(m["false_answer_rate"]) > 0.10:
        failures.append(f"false_answer_rate={m['false_answer_rate']:.4f} > 0.10")
    if m.get("acl_leaks", 0) > 0:
        failures.append(f"ACL 泄露计数={m['acl_leaks']}（必须 = 0）")

    base_p95 = float(getb("p95_latency_ms") or 0)
    if base_p95 > 0 and float(m.get("p95_latency_ms") or 0) > base_p95 * 1.5:
        failures.append(f"p95_latency_ms={m['p95_latency_ms']:.1f} > 基线 ×1.5 ({base_p95 * 1.5:.1f})")

    # 相对上一已知良好 run 的回归
    last = (last_good.get("metrics") or last_good) if last_good else None
    if last:
        for key in CORE_METRICS:
            if m.get(key) is None or last.get(key) is None:
                continue
            if float(m[key]) < float(last[key]) - MAX_RELATIVE_DROP:
                failures.append(
                    f"相对回归 {key}: {float(m[key]):.4f} < 上次良好 {float(last[key]):.4f} - 0.02"
                )
        last_p95 = float(last.get("p95_latency_ms") or 0)
        if last_p95 > 0 and float(m.get("p95_latency_ms") or 0) > last_p95 * 1.5:
            failures.append("相对回归 p95_latency_ms 超过上次良好 ×1.5")

    # 列出每个失败题目 ID（召回类）
    if case_metrics and (m.get("recall@6") or 0) < recall_floor:
        miss = [c.get("id") for c in case_metrics if not c.get("recall@6")]
        if miss:
            failures.append(f"recall@6 未命中题目：{','.join(str(x) for x in miss[:20])}")
    return (not failures), failures


def gate_run(run_id: int, baseline_path: Path = BASELINE_PATH) -> tuple[bool, list[str]]:
    baseline = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    row = db.get_conn().execute("SELECT * FROM eval_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise ValueError(f"eval_run {run_id} 不存在")
    metrics = json.loads(row["metrics"] or "{}")
    prev = db.get_conn().execute(
        "SELECT metrics FROM eval_runs WHERE gate_passed=1 AND id!=? ORDER BY id DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    last_good = json.loads(prev["metrics"] or "{}") if prev else None
    report_path = BACKEND / "evals" / "reports"
    case_metrics = None
    if report_path.is_dir():
        for f in sorted(report_path.glob(f"*-{run_id}.json"), reverse=True):
            case_metrics = json.loads(f.read_text(encoding="utf-8")).get("cases")
            break
    passed, failures = evaluate_gate(metrics, baseline, last_good, case_metrics)
    with db.write_lock:
        db.get_conn().execute(
            "UPDATE eval_runs SET gate_passed=?, gate_detail=? WHERE id=?",
            (1 if passed else 0, json.dumps({"failures": failures}, ensure_ascii=False), run_id),
        )
        db.get_conn().commit()

    # 配置快照闸门收口
    snapshot_id = row["config_snapshot_id"]
    if snapshot_id is not None:
        from app import config_snapshots
        config_snapshots.finalize(snapshot_id, passed=passed, run_id=run_id)
    return passed, failures


def main():
    parser = argparse.ArgumentParser(description="评测回归闸门（失败 exit 2）")
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument("--baseline", default=str(BASELINE_PATH))
    args = parser.parse_args()
    if args.run_id is None:
        row = db.get_conn().execute("SELECT id FROM eval_runs ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            print("没有可判定的 eval_run", file=sys.stderr)
            return 2
        args.run_id = row["id"]
    passed, failures = gate_run(args.run_id, Path(args.baseline))
    if passed:
        print(json.dumps({"run_id": args.run_id, "gate": "PASS"}, ensure_ascii=False))
        return 0
    print(json.dumps({"run_id": args.run_id, "gate": "FAIL", "failures": failures},
                     ensure_ascii=False, indent=2), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
