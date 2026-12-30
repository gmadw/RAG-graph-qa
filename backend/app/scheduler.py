"""定时增量同步与新鲜度 SLA：30s tick，按 sync_state 到期扫描文件夹来源知识库。"""

from __future__ import annotations

import datetime
import json
import threading
import time

from . import approvals, audit, authority, config, db, folder_source, jobs

DEFAULT_TICK = 30.0
DEFAULT_INTERVAL_MIN = 15.0
DEFAULT_SLA_MIN = 60.0

_TICK_LOCK = threading.RLock()
_WORKER_LOCK = threading.Lock()
_STOP_EVENT: threading.Event | None = None
_THREAD: threading.Thread | None = None


def _sync_cfg() -> dict:
    cfg = config.get_settings()
    s = cfg.get("sync") or {}
    sch = cfg.get("scheduler") or {}
    return {
        "enabled": bool(s.get("enabled", True)) and bool(sch.get("enabled", True)),
        "interval_minutes": max(1.0, float(s.get("interval_minutes", DEFAULT_INTERVAL_MIN))),
        "freshness_sla_minutes": max(1.0, float(s.get("freshness_sla_minutes", DEFAULT_SLA_MIN))),
        "tick_seconds": max(1.0, float(sch.get("tick_seconds", DEFAULT_TICK))),
    }


def _state(kb_id: int) -> dict:
    row = db.get_conn().execute(
        "SELECT * FROM sync_state WHERE kb_id=?", (kb_id,)
    ).fetchone()
    return dict(row) if row else {}


def _write_state(kb_id: int, **fields) -> None:
    row = _state(kb_id)
    merged = {**row, **fields}
    with db.write_lock:
        db.get_conn().execute(
            "INSERT INTO sync_state(kb_id,last_scan_at,last_ok_at,last_error,stats,next_run_at) "
            "VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(kb_id) DO UPDATE SET last_scan_at=excluded.last_scan_at, "
            "last_ok_at=excluded.last_ok_at, last_error=excluded.last_error, "
            "stats=excluded.stats, next_run_at=excluded.next_run_at",
            (kb_id, merged.get("last_scan_at"), merged.get("last_ok_at"),
             merged.get("last_error") or "", merged.get("stats") or "{}",
             merged.get("next_run_at")),
        )
        db.get_conn().commit()


def status(kb_id: int, now: float | None = None) -> dict | None:
    """单个知识库同步状态；上传型库如实标为非同步库，不展示误导性徽标。"""
    kb = db.get_kb(kb_id)
    if not kb:
        return None
    now = time.time() if now is None else float(now)
    cfg = _sync_cfg()
    if not (kb.get("source_dir") or "").strip():
        return {
            "kb_id": kb_id, "name": kb.get("name") or "",
            "sync_type": "none", "managed": False, "label": "非同步库",
            "breached": False, "reason": "",
        }
    st = _state(kb_id)
    stats = {}
    try:
        stats = json.loads(st.get("stats") or "{}")
    except Exception:
        pass
    last_ok = st.get("last_ok_at")
    lag_min = round((now - last_ok) / 60.0, 1) if last_ok else None
    breached = (
        bool(st.get("last_error"))
        or (last_ok is not None and (now - last_ok) > cfg["freshness_sla_minutes"] * 60)
    )
    if not breached:
        pending = db.get_conn().execute(
            "SELECT MIN(created_at) oldest FROM ingestion_jobs WHERE kb_id=? "
            "AND kind IN ('ingest','reprocess') AND status IN ('pending','running')",
            (kb_id,),
        ).fetchone()
        if pending and pending["oldest"] and (now - pending["oldest"]) > cfg["freshness_sla_minutes"] * 60:
            breached = True
    return {
        "kb_id": kb_id, "name": kb.get("name") or "",
        "sync_type": "folder", "managed": True,
        "source_dir": (kb.get("source_dir") or "").strip(),
        "last_scan_at": st.get("last_scan_at"),
        "last_ok_at": last_ok,
        "last_error": st.get("last_error") or "",
        "stats": stats,
        "next_run_at": st.get("next_run_at"),
        "lag_minutes": lag_min,
        "sla_minutes": cfg["freshness_sla_minutes"],
        "interval_minutes": cfg["interval_minutes"],
        "breached": breached,
        "reason": "同步失败" if st.get("last_error") else ("超过新鲜度 SLA" if breached else ""),
    }


def all_status(now: float | None = None) -> list:
    return [s for kb in db.list_kbs() if (s := status(kb["id"], now=now))]


def sync_breaches(now: float | None = None) -> list:
    return [
        {
            "kb_id": s["kb_id"], "name": s["name"],
            "reason": s["reason"], "last_error": s["last_error"],
            "lag_minutes": s["lag_minutes"], "sla_minutes": s["sla_minutes"],
        }
        for s in all_status(now=now)
        if s.get("breached")
    ]


def _monthly_archive(now: float) -> None:
    """每月 1 日归档上月审计 JSONL（只归档不删，append-only 触发器保持生效）。"""
    d = datetime.datetime.fromtimestamp(now)
    if d.day != 1:
        return
    year = d.year - (d.month == 1)
    month = 12 if d.month == 1 else d.month - 1
    key = f"{year:04d}-{month:02d}"
    if db.get_setting("audit.last_archive_month") == key:
        return
    try:
        audit.archive_month(key)
        db.set_setting("audit.last_archive_month", key)
    except Exception as e:
        print(f"[scheduler] 审计归档失败：{e}", flush=True)


def tick(now: float | None = None, *, force: bool = False) -> dict:
    """执行一次到期扫描；单线程串行，folder_source 内部另有防重入锁。"""
    with _TICK_LOCK:
        now = time.time() if now is None else float(now)
        db.set_setting("scheduler.last_tick", now)
        approvals.expire_stale(now)
        l3 = authority.check_managed(now)
        out = {"scanned": 0, "ok": 0, "failed": 0, "enqueued": 0, "skipped": False,
               "l3_managed": l3["managed"]}
        if not force:
            if not l3["managed"]:
                out["skipped"] = True
                out["reason"] = l3["reason"]
                return out
            _monthly_archive(now)
            cfg = _sync_cfg()
            if not cfg["enabled"]:
                out["skipped"] = True
                return out
        else:
            cfg = _sync_cfg()
        interval_s = cfg["interval_minutes"] * 60.0
        for kb in db.list_kbs():
            if not (kb.get("source_dir") or "").strip():
                continue
            kid = kb["id"]
            st = _state(kid)
            next_run = st.get("next_run_at")
            if not force and next_run is not None and float(next_run) > now:
                continue
            out["scanned"] += 1
            _write_state(kid, last_scan_at=now, next_run_at=now + interval_s)
            try:
                result = folder_source.sync_kb(kid, trigger="sync")
                stats = {k: v for k, v in result.items() if k not in ("process_ids", "source_dir")}
                _write_state(kid, last_ok_at=now, last_error="",
                             stats=json.dumps(stats, ensure_ascii=False),
                             next_run_at=now + interval_s)
                batch_id = audit.new_trace_id()
                for doc_id in result.get("process_ids") or []:
                    jobs.enqueue("ingest", doc_id=doc_id, kb_id=kid,
                                 payload={"trigger": "sync"}, batch_id=batch_id)
                    out["enqueued"] += 1
                out["ok"] += 1
            except Exception as exc:
                msg = str(exc)[:500]
                _write_state(kid, last_error=msg, next_run_at=now + min(interval_s, 60.0))
                audit.audit_event("sync.failed", resource_type="knowledge_base",
                                  resource_id=kid, kb_id=kid, result="error", error=msg)
                out["failed"] += 1
        return out


def start() -> bool:
    global _STOP_EVENT, _THREAD
    if jobs.inline_mode():
        return False
    with _WORKER_LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return False
        _STOP_EVENT = threading.Event()
        _THREAD = threading.Thread(target=_loop, name="rgq-sync-scheduler", daemon=True)
        _THREAD.start()
        return True


def stop(timeout: float = 5.0) -> None:
    global _THREAD, _STOP_EVENT
    with _WORKER_LOCK:
        ev = _STOP_EVENT
        th = _THREAD
        if ev is not None:
            ev.set()
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout)
        _THREAD = None
        _STOP_EVENT = None


def _loop() -> None:
    assert _STOP_EVENT is not None
    while not _STOP_EVENT.is_set():
        try:
            tick()
            from . import monitor
            monitor.daily_tick()
        except Exception as e:
            print(f"[scheduler] tick 异常：{e}", flush=True)
        _STOP_EVENT.wait(_sync_cfg()["tick_seconds"])
