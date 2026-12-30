"""L3 托管准入/退出：按任务失败率与最近评测状态自动降级，并审计状态切换。"""

from __future__ import annotations

import datetime
import time

from . import approvals, audit, db

FAILED_LIMIT_24H = 3
DAILY_LIMIT = 3
WINDOW_DAYS = 14


def l3_status(now: float | None = None) -> dict:
    """返回 L3 托管状态；准入需 14 天无单日超额且最近评测通过，退出触发自动关闭。"""
    now = time.time() if now is None else float(now)
    conn = db.get_conn()
    failed_24h = conn.execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='job.failed' AND ts>?", (now - 86400,)
    ).fetchone()["c"]
    daily = conn.execute(
        "SELECT COUNT(*) c, MIN(ts) first_ts FROM audit_log "
        "WHERE action='job.failed' AND ts>?", (now - WINDOW_DAYS * 86400,)
    ).fetchone()
    last_eval = conn.execute(
        "SELECT id, gate_passed FROM eval_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    last_passed = bool(last_eval["gate_passed"]) if last_eval else None

    reasons = []
    if failed_24h > FAILED_LIMIT_24H:
        reasons.append(f"24 小时内 {failed_24h} 次任务失败（上限 {FAILED_LIMIT_24H}）")
    if last_passed is False:
        reasons.append("最近一次评测未通过")
    if daily["c"] > WINDOW_DAYS * DAILY_LIMIT:
        reasons.append(f"{WINDOW_DAYS} 天任务失败累计 {daily['c']} 次")
    managed = not reasons
    return {
        "managed": managed,
        "dual_approval": approvals.dual_approval_required(),
        "eval_ready": last_passed is not None,
        "job_failed_24h": int(failed_24h),
        "job_failed_14d": int(daily["c"]),
        "last_eval_id": last_eval["id"] if last_eval else None,
        "last_eval_passed": last_passed,
        "reason": "；".join(reasons),
    }


def check_managed(now: float | None = None) -> dict:
    """供调度器每 tick 调用；状态变化写审计，托管关闭时阻止自动动作。"""
    st = l3_status(now)
    prev = db.get_setting("authority.l3_managed")
    if prev != st["managed"]:
        db.set_setting("authority.l3_managed", st["managed"])
        audit.audit_event(
            "authority.l3_downgrade" if not st["managed"] else "authority.l3_restore",
            decision="deny" if not st["managed"] else "allow",
            result="error" if not st["managed"] else "ok",
            error=st["reason"] if not st["managed"] else "",
            params={"job_failed_24h": st["job_failed_24h"],
                    "last_eval_passed": st["last_eval_passed"]},
        )
    return st


def guard_managed_action(action: str, *, now: float | None = None) -> None:
    st = check_managed(now)
    if not st["managed"]:
        audit.audit_event(
            "authority.managed_denied", decision="deny", result="error",
            error="L3 托管已自动降级：" + st["reason"],
            params={"action": action},
        )
        raise PermissionError("L3 托管已自动降级：" + st["reason"])


def daily_failed_counts(now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    out = {}
    for i in range(WINDOW_DAYS):
        day = (datetime.datetime.fromtimestamp(now) - datetime.timedelta(days=i)).strftime("%Y-%m-%d")
        start = datetime.datetime.strptime(day, "%Y-%m-%d").timestamp()
        out[day] = db.get_conn().execute(
            "SELECT COUNT(*) c FROM audit_log WHERE action='job.failed' AND ts>=? AND ts<?",
            (start, start + 86400),
        ).fetchone()["c"]
    return out
