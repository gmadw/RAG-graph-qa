"""每日指标聚合、golden 评测与漂移监控（含自动回滚）。"""

from __future__ import annotations

import datetime
import json
import os
import statistics
import time
from pathlib import Path

from . import audit, config, db

DEFAULT_THRESHOLDS = {
    "recall_drop_pp": 2.0, "recall_baseline_gap_pp": 3.0,
    "top5_sigma": 2.0, "rerank_jaccard": 0.6,
    "abstain_rise_pp": 10.0, "citation_support_min": 0.95,
    "job_failed_24h": 3,
}


def thresholds() -> dict:
    m = config.get_settings().get("monitor") or {}
    return {**DEFAULT_THRESHOLDS, **(m.get("thresholds") or {})}


def _day_bounds(day: str) -> tuple[float, float]:
    d = datetime.datetime.strptime(day, "%Y-%m-%d")
    return d.timestamp(), (d + datetime.timedelta(days=1)).timestamp()


def _metric_series(metric: str, start: float, end: float) -> list:
    start_day = datetime.datetime.fromtimestamp(start).strftime("%Y-%m-%d")
    end_day = datetime.datetime.fromtimestamp(max(start, end - 1)).strftime("%Y-%m-%d")
    rows = db.get_conn().execute(
        "SELECT day, value FROM daily_metrics WHERE metric=? AND day>=? AND day<=? ORDER BY day",
        (metric, start_day, end_day),
    ).fetchall()
    return [(r["day"], float(r["value"] or 0)) for r in rows]


def _write_metrics(day: str, values: dict) -> None:
    if not values:
        return
    with db.write_lock:
        conn = db.get_conn()
        conn.executemany(
            "INSERT INTO daily_metrics(day,metric,value,meta) VALUES(?,?,?,'{}') "
            "ON CONFLICT(day,metric) DO UPDATE SET value=excluded.value",
            [(day, k, v) for k, v in values.items() if v is not None],
        )
        conn.commit()


def _percentile(values: list, p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    idx = min(len(xs) - 1, int(round((len(xs) - 1) * p)))
    return float(xs[idx])


def aggregate_daily(day: str | None = None) -> dict:
    """从 retrieval_logs / audit_log / message_verifications 聚合当日指标。"""
    day = day or datetime.datetime.now().strftime("%Y-%m-%d")
    start, end = _day_bounds(day)
    conn = db.get_conn()
    logs = conn.execute(
        "SELECT top_scores, latency_ms FROM retrieval_logs WHERE ts>=? AND ts<?",
        (start, end),
    ).fetchall()
    top5 = []
    latencies = []
    for r in logs:
        try:
            scores = json.loads(r["top_scores"] or "[]")
        except Exception:
            scores = []
        top = scores[:5]
        top5.append(sum(float(x or 0) for x in top) / len(top) if top else 0.0)
        latencies.append(int(r["latency_ms"] or 0))

    asks = conn.execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='chat.ask' AND ts>=? AND ts<?",
        (start, end),
    ).fetchone()["c"]
    abstains = conn.execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='citation.abstain' AND ts>=? AND ts<?",
        (start, end),
    ).fetchone()["c"]
    ver = conn.execute(
        "SELECT COUNT(*) c, SUM(passed) p FROM message_verifications v "
        "JOIN messages m ON m.id=v.message_id WHERE m.created_at>=? AND m.created_at<?",
        (start, end),
    ).fetchone()
    out = {
        "retrieval_count": len(logs),
        "top5_mean_score": round(sum(top5) / len(top5), 4) if top5 else 0.0,
        "p95_latency_ms": _percentile(latencies, 0.95) if latencies else 0.0,
        "abstention_rate": round(abstains / asks, 4) if asks else 0.0,
    }
    if ver["c"]:
        out["citation_support_rate"] = round(float(ver["p"] or 0) / ver["c"], 4)
    _write_metrics(day, out)
    return out


def run_daily_eval() -> dict | None:
    """有 golden 集时跑一次评测并写入 eval_runs/daily_metrics；失败只记审计不阻断调度。"""
    cfg = config.get_settings()
    ev = cfg.get("evals") or {}
    if not ev.get("monitor_enabled", True):
        return None
    golden = Path(os.environ.get("RAG_GOLDEN_DATASET") or
                  (Path(__file__).resolve().parents[2] / "evals" / "golden" / "baseline.jsonl"))
    if not golden.is_file():
        return None
    try:
        from evals import run_eval
        report = run_eval.run_suite(
            golden, no_generate=not bool(ev.get("daily_generate", False)),
        )
        day = datetime.datetime.now().strftime("%Y-%m-%d")
        metrics = report.get("metrics") or {}
        _write_metrics(day, {
            "golden_recall_at_6": metrics.get("recall_at_6"),
            "golden_mrr_at_10": metrics.get("mrr_at_10"),
            "golden_citation_support": metrics.get("citation_support_rate"),
        })
        return report
    except Exception as e:
        audit.audit_event("monitor.eval_failed", decision="deny", result="error",
                          error=str(e)[:500])
        return None


def _auto_rollback(last_eval_ts: float) -> list:
    """若最近评测后出现配置或 prompt 变更，自动回滚并写审计。"""
    conn = db.get_conn()
    actions = []
    snap = conn.execute(
        "SELECT * FROM config_snapshots WHERE status='active' AND resolved_at>=? "
        "ORDER BY resolved_at DESC LIMIT 1", (last_eval_ts,)
    ).fetchone()
    if snap and snap["before_json"]:
        before = json.loads(snap["before_json"] or "{}")
        saved = db.get_setting("settings", {}) or {}
        for section, sec_cfg in before.items():
            if isinstance(sec_cfg, dict):
                saved[section] = {**(saved.get(section) or {}), **sec_cfg}
        db.set_setting("settings", saved)
        with db.write_lock:
            conn.execute("UPDATE config_snapshots SET status='rolled_back' WHERE id=?", (snap["id"],))
            conn.commit()
        audit.audit_event("config.auto_rollback", resource_type="config_snapshot",
                          resource_id=snap["id"], decision="deny",
                          params={"sections": sorted(before.keys()), "reason": "golden recall 漂移"})
        actions.append("config_snapshot#" + str(snap["id"]))

    pv = conn.execute(
        "SELECT * FROM prompt_versions WHERE status='active' AND activated_at>=? ORDER BY activated_at DESC LIMIT 1",
        (last_eval_ts,),
    ).fetchone()
    if pv:
        prev = conn.execute(
            "SELECT * FROM prompt_versions WHERE name=? AND version<? AND status!='draft' "
            "ORDER BY version DESC LIMIT 1", (pv["name"], pv["version"])
        ).fetchone()
        if prev:
            from . import prompts
            prompts.promote(prev["name"], prev["version"])
            actions.append(f"prompt:{pv['name']} v{pv['version']}->v{prev['version']}")
    return actions


def drift_status(now: float | None = None) -> dict:
    """按 §WP5.4 漂移规则评估状态；状态变化写 monitor.drift 审计。"""
    now = time.time() if now is None else float(now)
    th = thresholds()
    signals = []
    conn = db.get_conn()
    rolled_back = []

    # 1) golden recall@6 连续两次下降 >2pp 或低于人工确认基线 3pp
    runs = conn.execute(
        "SELECT id, metrics, created_at FROM eval_runs ORDER BY id DESC LIMIT 3"
    ).fetchall()
    recalls = []
    for r in runs:
        try:
            m = json.loads(r["metrics"] or "{}")
            recalls.append((r["id"], r["created_at"], float(m.get("recall_at_6"))))
        except (ValueError, TypeError, KeyError):
            continue
    if len(recalls) >= 2 and (recalls[0][2] - recalls[1][2]) < -th["recall_drop_pp"] / 100.0 \
            and (recalls[1][2] - recalls[2][2]) < -th["recall_drop_pp"] / 100.0:
        signals.append("golden recall@6 连续 2 次下降超过阈值")
        if runs:
            rolled_back = _auto_rollback(float(recalls[-1][1]))
    base_path = Path(os.environ.get("RAG_EVAL_BASELINE") or
                     (Path(__file__).resolve().parents[2] / "evals" / "baseline.json"))
    if recalls and base_path.is_file():
        try:
            base = json.loads(base_path.read_text(encoding="utf-8"))
            if base.get("confirmed") and "recall_at_6" in (base.get("thresholds") or {}):
                target = float(base["thresholds"]["recall_at_6"])
                if recalls[0][2] < target - th["recall_baseline_gap_pp"] / 100.0:
                    signals.append("golden recall@6 低于确认基线超过阈值")
                    if not rolled_back and runs:
                        rolled_back = _auto_rollback(float(recalls[-1][1]))
        except Exception:
            pass

    # 2) 线上 top-5 均分：近 7 日 vs 前 14 日 2σ
    cur = datetime.datetime.fromtimestamp(now)
    d7 = (cur - datetime.timedelta(days=7)).timestamp()
    d14 = (cur - datetime.timedelta(days=14)).timestamp()
    d21 = (cur - datetime.timedelta(days=21)).timestamp()
    recent = [v for _, v in _metric_series("top5_mean_score", d7, now + 1)]
    base = [v for _, v in _metric_series("top5_mean_score", d21, d14)]
    if len(recent) >= 2 and len(base) >= 2:
        mean = statistics.mean(base)
        sd = statistics.pstdev(base) or 0.01
        if statistics.mean(recent) < mean - th["top5_sigma"] * sd:
            signals.append("线上 top-5 均分低于 14 日基线 2σ")

    # 3) rerank top-3 文档集合 Jaccard
    def _jaccard(rows) -> float:
        sets = []
        for r in rows:
            try:
                d = set(str(x) for x in (json.loads(r[0] or "[]") or [])[:3])
                if d:
                    sets.append(d)
            except Exception:
                continue
        if len(sets) < 2:
            return 1.0
        cur_s, base_s = sets[0], set().union(*sets[1:])
        return len(cur_s & base_s) / max(1, len(cur_s | base_s))

    rlogs = conn.execute("SELECT rerank_docs, ts FROM retrieval_logs ORDER BY ts DESC LIMIT 200").fetchall()
    if rlogs:
        j = _jaccard([(r["rerank_docs"],) for r in rlogs if r["rerank_docs"]])
        if j < th["rerank_jaccard"]:
            signals.append("rerank top-3 文档顺序与基线 Jaccard 低于阈值")

    # 4) 拒答率较 7 日均值上升 >10pp（用当日 vs 前 7 日均值）
    abst_recent = [v for _, v in _metric_series("abstention_rate", d7, now + 1)]
    abst_base = [v for _, v in _metric_series("abstention_rate", d14, d7)]
    if abst_recent and abst_base:
        if statistics.mean(abst_recent[-1:]) - statistics.mean(abst_base) > th["abstain_rise_pp"] / 100.0:
            signals.append("拒答率较 7 日均值上升超过阈值")

    # 5) 引用支持率 < 0.95
    cites = [v for _, v in _metric_series("citation_support_rate", d7, now + 1)]
    if cites and min(cites) < th["citation_support_min"]:
        signals.append("引用支持率低于阈值")

    # 6) 同步新鲜度 SLA
    sync_cfg = config.get_settings().get("sync") or {}
    sla = float(sync_cfg.get("freshness_sla_minutes", 60)) * 60
    for r in conn.execute(
        "SELECT s.kb_id, s.last_ok_at, s.last_error FROM sync_state s "
        "JOIN knowledge_bases k ON k.id=s.kb_id WHERE k.source_dir!=''"
    ).fetchall():
        if r["last_error"] or (r["last_ok_at"] and now - r["last_ok_at"] > sla):
            signals.append(f"知识库 #{r['kb_id']} 同步新鲜度超过 SLA")
            break

    # 7) 任务失败 24h > 3
    failed_24h = conn.execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='job.failed' AND ts>?", (now - 86400,)
    ).fetchone()["c"]
    if failed_24h > th["job_failed_24h"]:
        signals.append(f"24 小时内 {failed_24h} 次任务失败")

    degraded = bool(signals)
    prev = db.get_setting("monitor.degraded")
    if prev != degraded:
        db.set_setting("monitor.degraded", degraded)
        audit.audit_event("monitor.drift", decision="deny" if degraded else "allow",
                          result="error" if degraded else "ok",
                          error="；".join(signals) if degraded else "",
                          params={"signals": signals, "auto_rolled_back": rolled_back})
    return {"degraded": degraded, "reason": "；".join(signals),
            "signals": signals, "auto_rolled_back": rolled_back}


def daily_tick(now: float | None = None) -> dict:
    """每日一次：聚合指标、golden 评测、漂移评估。"""
    now = time.time() if now is None else float(now)
    day = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    if db.get_setting("monitor.last_daily_day") == day:
        return {"skipped": True, "day": day}
    daily = aggregate_daily(day)
    ev = run_daily_eval()
    drift = drift_status(now)
    db.set_setting("monitor.last_daily_day", day)
    return {"skipped": False, "day": day, "metrics": daily,
            "eval_run": ev.get("run_id") if ev else None, "drift": drift}
