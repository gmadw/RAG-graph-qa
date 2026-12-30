"""SQLite 持久任务队列：入队、原子领取、租约、退避重试、启动恢复与单进程 worker。

任务状态保存在 ingestion_jobs：
- pending：待执行；lease_until 表示最早可执行时间（退避）。
- running：执行中；lease_until 表示租约到期时间，超时可被重新领取。
- done / error / cancelled：终态。

所有领取、租约回收、重试判定都在 db.write_lock 内完成；worker 一次只执行一个任务，
执行时注入全量 AccessScope 与独立 trace_id，避免继承 HTTP 请求的作用域。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import threading
import time

from . import audit, authz, db

LEASE_SECONDS = max(10.0, float(os.environ.get("RAG_JOB_LEASE_SECONDS", "300")))
POLL_INTERVAL = max(0.05, float(os.environ.get("RAG_JOB_POLL_INTERVAL", "0.4")))
BACKOFFS = (30.0, 120.0, 600.0)
MAX_RESULTS = 500

_HANDLERS: dict[str, callable] = {}
_RESULTS: dict[int, object] = {}
_EXEC_LOCK = threading.RLock()
_INLINE = os.environ.get("RAG_JOBS_INLINE", "").strip().lower() in ("1", "true", "yes")
_WORKER_LOCK = threading.Lock()
_STOP_EVENT: threading.Event | None = None
_WORKER_THREAD: threading.Thread | None = None


def set_inline(enabled: bool) -> None:
    """仅用于测试：由请求中间件同步排空队列，不启动后台线程。仍走完整入队/领取/落库链路。"""
    global _INLINE
    _INLINE = bool(enabled)
    if _INLINE:
        stop_worker()


def inline_mode() -> bool:
    return _INLINE


def register_handler(kind: str, fn: callable) -> None:
    """注册任务处理器；fn 可为同步或异步函数，接收 job dict，返回可 JSON 化的结果。"""
    if not kind:
        raise ValueError("kind 不能为空")
    _HANDLERS[kind] = fn


def handlers() -> tuple[str, ...]:
    return tuple(sorted(_HANDLERS))


def last_result(job_id: int):
    return _RESULTS.get(job_id)


def enqueue(
    kind: str,
    *,
    doc_id: int | None = None,
    kb_id: int | None = None,
    payload: dict | None = None,
    max_attempts: int = 3,
    actor=None,
    replace_pending: bool = True,
    batch_id: str = "",
) -> int:
    """写入一个 pending 任务；可选取消同文档尚未开始的旧任务，避免重复处理。"""
    if not kind:
        raise ValueError("任务类型不能为空")
    now = time.time()
    body = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
    with db.write_lock:
        conn = db.get_conn()
        if replace_pending and doc_id is not None:
            conn.execute(
                "UPDATE ingestion_jobs SET status='cancelled', error='superseded', finished_at=? "
                "WHERE doc_id=? AND status='pending' AND (kind IN ('ingest','reprocess') OR kind=?)",
                (now, doc_id, kind),
            )
        cur = conn.execute(
            "INSERT INTO ingestion_jobs(doc_id,kb_id,kind,status,attempts,max_attempts,"
            "batch_id,payload,error,created_at,lease_until) VALUES(?,?,?,'pending',0,?,?,?,'',?,?)",
            (doc_id, kb_id, kind, max(1, int(max_attempts)), str(batch_id or "")[:64], body, now, now),
        )
        conn.commit()
        job_id = int(cur.lastrowid)
    audit.audit_event(
        "job.enqueued", actor=actor, resource_type="ingestion_job", resource_id=job_id,
        kb_id=kb_id, params={"kind": kind, "doc_id": doc_id, "max_attempts": max_attempts},
    )
    return job_id


def _backoff(attempts: int) -> float:
    idx = max(0, min(attempts - 1, len(BACKOFFS) - 1))
    return BACKOFFS[idx]


def _expire_leases(now: float) -> int:
    """回收过期 running 租约：未超重试上限回到 pending，超限落 error 并审计。"""
    expired = []
    with db.write_lock:
        conn = db.get_conn()
        rows = conn.execute(
            "SELECT * FROM ingestion_jobs WHERE status='running' AND lease_until IS NOT NULL "
            "AND lease_until < ? ORDER BY id", (now,)
        ).fetchall()
        for r in rows:
            job = dict(r)
            attempts = int(job["attempts"] or 0) + 1
            if attempts >= int(job["max_attempts"] or 3):
                conn.execute(
                    "UPDATE ingestion_jobs SET status='error', attempts=?, error=?, finished_at=? "
                    "WHERE id=? AND status='running'",
                    (attempts, "任务租约超时且已达最大重试次数", now, job["id"]),
                )
                expired.append((job, attempts, True))
            else:
                conn.execute(
                    "UPDATE ingestion_jobs SET status='pending', attempts=?, started_at=NULL, "
                    "lease_until=?, error='租约超时后恢复重排' WHERE id=? AND status='running'",
                    (attempts, now, job["id"]),
                )
                expired.append((job, attempts, False))
        if expired:
            conn.commit()
    for job, attempts, failed in expired:
        audit.audit_event(
            "job.failed" if failed else "job.lease_expired",
            resource_type="ingestion_job", resource_id=job["id"],
            kb_id=job.get("kb_id"),
            result="error" if failed else "ok",
            error="租约超时且已达最大重试次数" if failed else "",
            params={"kind": job["kind"], "doc_id": job["doc_id"], "attempts": attempts},
        )
    return len(expired)


def claim_next(now: float | None = None) -> dict | None:
    """原子领取一个待执行任务并授予租约；同时先回收过期租约。"""
    now = time.time() if now is None else float(now)
    _expire_leases(now)
    with db.write_lock:
        conn = db.get_conn()
        row = conn.execute(
            "SELECT * FROM ingestion_jobs WHERE status='pending' "
            "AND (lease_until IS NULL OR lease_until <= ?) ORDER BY id LIMIT 1",
            (now,),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE ingestion_jobs SET status='running', started_at=?, lease_until=?, error='' "
            "WHERE id=? AND status='pending'",
            (now, now + LEASE_SECONDS, row["id"]),
        )
        conn.commit()
    job = dict(row)
    job["status"] = "running"
    job["started_at"] = now
    job["lease_until"] = now + LEASE_SECONDS
    return job


def complete(job_id: int, result=None) -> None:
    job = db.get_conn().execute(
        "SELECT * FROM ingestion_jobs WHERE id=?", (job_id,)
    ).fetchone()
    if not job:
        return
    now = time.time()
    with db.write_lock:
        cur = db.get_conn().execute(
            "UPDATE ingestion_jobs SET status='done', finished_at=?, lease_until=NULL, error='' "
            "WHERE id=? AND status='running'", (now, job_id),
        )
        db.get_conn().commit()
        if cur.rowcount == 0:
            return
    if result is not None:
        _RESULTS[int(job_id)] = result
        if len(_RESULTS) > MAX_RESULTS:
            for k in sorted(_RESULTS)[: len(_RESULTS) - MAX_RESULTS]:
                _RESULTS.pop(k, None)
    audit.audit_event(
        "job.done", resource_type="ingestion_job", resource_id=job_id,
        kb_id=job["kb_id"],
        params={"kind": job["kind"], "doc_id": job["doc_id"],
                "attempts": job["attempts"], "duration_ms": int((now - (job["started_at"] or now)) * 1000)},
    )


def fail(job_id: int, error: str, now: float | None = None) -> dict:
    """失败计数并退避重排；超过 max_attempts 落 error 且写 job.failed 审计。"""
    now = time.time() if now is None else float(now)
    row = db.get_conn().execute(
        "SELECT * FROM ingestion_jobs WHERE id=?", (job_id,)
    ).fetchone()
    if not row:
        return {"status": "missing"}
    job = dict(row)
    attempts = int(job["attempts"] or 0) + 1
    msg = str(error or "未知错误")[:500]
    exhausted = attempts >= int(job["max_attempts"] or 3)
    status = "error" if exhausted else "pending"
    lease = None if exhausted else now + _backoff(attempts)
    with db.write_lock:
        db.get_conn().execute(
            "UPDATE ingestion_jobs SET status=?, attempts=?, lease_until=?, error=?, "
            "finished_at=? WHERE id=?",
            (status, attempts, lease, msg, now if exhausted else None, job_id),
        )
        db.get_conn().commit()
    audit.audit_event(
        "job.failed" if exhausted else "job.retry",
        resource_type="ingestion_job", resource_id=job_id, kb_id=job["kb_id"],
        result="error" if exhausted else "ok",
        error=msg if exhausted else "",
        params={"kind": job["kind"], "doc_id": job["doc_id"],
                "attempts": attempts, "retry_in_s": 0 if exhausted else _backoff(attempts)},
    )
    return {"status": status, "attempts": attempts}


def _invoke(handler, job: dict):
    result = handler(job)
    if inspect.isawaitable(result):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(result)
        raise RuntimeError("异步任务处理器须在非事件循环线程中执行（asyncio.to_thread(jobs.drain)）")
    return result


def run_once(now: float | None = None) -> dict | None:
    """领取并执行一个任务；返回任务字典（含执行结果/状态），无可执行任务时返回 None。"""
    with _EXEC_LOCK:
        job = claim_next(now)
        if job is None:
            return None
        handler = _HANDLERS.get(job["kind"])
        scope_token = authz.set_scope(authz.AccessScope.all())
        trace_token = audit.set_trace_id(audit.new_trace_id())
        try:
            if handler is None:
                fail(job["id"], f"未注册的任务处理器：{job['kind']}", now)
                job["status"] = "error"
                return job
            result = _invoke(handler, job)
            complete(job["id"], result)
            job["status"] = "done"
            job["result"] = result
            return job
        except Exception as exc:
            outcome = fail(job["id"], exc, now)
            job.update(outcome)
            return job
        finally:
            audit.reset_trace_id(trace_token)
            authz.reset_scope(scope_token)


def drain(timeout: float = 120.0) -> int:
    """排空当前所有可立即执行的任务（不含退避等待中的任务）；返回已执行数量。"""
    deadline = time.time() + max(0.0, timeout)
    count = 0
    while True:
        job = run_once()
        if job is None:
            return count
        count += 1
        if time.time() >= deadline:
            return count


def recover(now: float | None = None) -> int:
    """启动恢复：回收过期租约，并为处于 pending/processing 且无活跃任务的文档补入队。"""
    now = time.time() if now is None else float(now)
    _expire_leases(now)
    rows = db.get_conn().execute(
        "SELECT d.id, d.kb_id, d.status FROM documents d WHERE d.status IN ('pending','processing') "
        "AND NOT EXISTS (SELECT 1 FROM ingestion_jobs j WHERE j.doc_id=d.id "
        "AND j.status IN ('pending','running')) ORDER BY d.id"
    ).fetchall()
    recovered = 0
    for r in rows:
        kind = "reprocess" if r["status"] == "processing" else "ingest"
        enqueue(kind, doc_id=r["id"], kb_id=r["kb_id"],
                payload={"trigger": "recovery", "doc_status": r["status"]},
                actor=None, replace_pending=False)
        audit.audit_event(
            "job.recovered", resource_type="document", resource_id=r["id"],
            kb_id=r["kb_id"], params={"kind": kind, "doc_status": r["status"]},
        )
        recovered += 1
    return recovered


def counts() -> dict:
    rows = db.get_conn().execute(
        "SELECT status, COUNT(*) c FROM ingestion_jobs GROUP BY status"
    ).fetchall()
    out = {"pending": 0, "running": 0, "done": 0, "error": 0, "cancelled": 0}
    for r in rows:
        out[r["status"]] = r["c"]
    return out


def list_jobs(limit: int = 50, status: str | None = None) -> list:
    sql = "SELECT * FROM ingestion_jobs"
    params: list = []
    if status:
        sql += " WHERE status=?"
        params.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 200)))
    return [dict(r) for r in db.get_conn().execute(sql, tuple(params)).fetchall()]


def start_worker() -> bool:
    """启动后台 worker 线程；inline 模式不启动。返回是否新启动。"""
    global _STOP_EVENT, _WORKER_THREAD
    if _INLINE:
        return False
    with _WORKER_LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return False
        _STOP_EVENT = threading.Event()
        _WORKER_THREAD = threading.Thread(target=_worker_loop, name="rgq-job-worker", daemon=True)
        _WORKER_THREAD.start()
        return True


def stop_worker(timeout: float = 5.0) -> None:
    global _WORKER_THREAD, _STOP_EVENT
    with _WORKER_LOCK:
        ev = _STOP_EVENT
        th = _WORKER_THREAD
        if ev is not None:
            ev.set()
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout)
        _WORKER_THREAD = None
        _STOP_EVENT = None


def _worker_loop() -> None:
    try:
        recover()
    except Exception as e:
        print(f"[jobs] 启动恢复失败：{e}", flush=True)
    assert _STOP_EVENT is not None
    while not _STOP_EVENT.is_set():
        try:
            if run_once() is None:
                _STOP_EVENT.wait(POLL_INTERVAL)
        except Exception as e:
            print(f"[jobs] worker 异常：{e}", flush=True)
            _STOP_EVENT.wait(POLL_INTERVAL)
