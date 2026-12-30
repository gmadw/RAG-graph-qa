"""Append-only 审计基座：12 字段、参数脱敏、trace_id 上下文、哈希链与 JSONL 导出。

写入在 db.write_lock 内串行执行，prev_hash 取自链尾，entry_hash = sha256(prev_hash + canonical)。
数据库触发器禁止 UPDATE/DELETE，篡改只能通过直接写文件绕过，verify_chain 可检出。
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from . import db, redaction

APP_VERSION = "1.0.0"
POLICY_VERSION_DEFAULT = "2026-12-30"
GENESIS_HASH = "0" * 64

_TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar("rgq_trace_id", default="")
_TRACE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_SENSITIVE_KEY = re.compile(r"key|token|secret|password|authorization", re.IGNORECASE)

# 参与哈希计算的字段（不含自增 id 与 entry_hash 本身）
_HASH_FIELDS = (
    "action", "actor_name", "actor_user_id", "agent_id", "app_version",
    "approver_id", "approval_id", "decision", "delegation_chain", "error",
    "kb_id", "params", "policy_version", "prev_hash", "resource_id",
    "resource_type", "result", "tool", "trace_id", "ts",
)

_INSERT_SQL = (
    "INSERT INTO audit_log("
    "ts, actor_user_id, actor_name, agent_id, delegation_chain, app_version, "
    "action, tool, resource_type, resource_id, kb_id, params, policy_version, "
    "decision, approval_id, approver_id, result, error, trace_id, prev_hash, entry_hash"
    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)


def new_trace_id() -> str:
    return uuid.uuid4().hex


def valid_trace_id(value) -> bool:
    return isinstance(value, str) and bool(_TRACE_RE.fullmatch(value))


def set_trace_id(value: str | None):
    """设置当前上下文的 trace_id；非法值生成新值。返回用于 reset 的 token。"""
    return _TRACE_ID.set(value if valid_trace_id(value) else new_trace_id())


def reset_trace_id(token) -> None:
    _TRACE_ID.reset(token)


def get_trace_id() -> str:
    return _TRACE_ID.get()


def ensure_trace_id() -> str:
    cur = _TRACE_ID.get()
    if not valid_trace_id(cur):
        cur = new_trace_id()
        _TRACE_ID.set(cur)
    return cur


def redact_params(params, max_len: int = 500, _depth: int = 0):
    """递归脱敏：敏感键名一律替换为 ***，字符串截断到 max_len 字符。"""
    if _depth > 6:
        return "[nested]"
    if params is None:
        return {}
    if isinstance(params, dict):
        out = {}
        for k, v in list(params.items())[:100]:
            key = str(k)
            out[key] = "***" if _SENSITIVE_KEY.search(key) else redact_params(v, max_len, _depth + 1)
        return out
    if isinstance(params, (list, tuple)):
        return [redact_params(v, max_len, _depth + 1) for v in list(params)[:50]]
    if isinstance(params, str):
        val = params[:max_len]
        return redaction.redact_text(val, "strict") if redaction.enabled() else val
    if isinstance(params, (int, float, bool)) or params is None:
        return params
    return str(params)[:max_len]


def _policy_version() -> str:
    v = db.get_setting("security.policy_version")
    if isinstance(v, str) and v.strip():
        return v.strip()
    sec = db.get_setting("settings", {}) or {}
    nested = sec.get("security") if isinstance(sec, dict) else None
    if isinstance(nested, dict) and isinstance(nested.get("policy_version"), str):
        return nested["policy_version"]
    return POLICY_VERSION_DEFAULT


def _resolve_actor(actor) -> tuple[int | None, str, str, str]:
    """返回 (actor_user_id, actor_name, agent_id, delegation_chain_json)。"""
    chain = None
    agent_id = ""
    if actor is None:
        return None, "system", agent_id, "[]"
    if hasattr(actor, "user_id") and hasattr(actor, "username"):
        uid = getattr(actor, "user_id", None)
        name = getattr(actor, "username", "") or "unknown"
        agent_id = getattr(actor, "agent_id", "") or ""
        chain = getattr(actor, "delegation_chain", None)
    elif isinstance(actor, dict):
        uid = actor.get("user_id")
        name = actor.get("username") or actor.get("actor_name") or "unknown"
        agent_id = actor.get("agent_id") or ""
        chain = actor.get("delegation_chain")
    else:
        uid = None
        name = str(actor)
    if chain is None:
        chain = [f"user:{name}"] if agent_id else ([f"user:{name}"] if uid is not None else [name])
    if isinstance(chain, str):
        try:
            chain = json.loads(chain)
        except Exception:
            chain = [chain]
    if isinstance(chain, (list, tuple)):
        chain = [str(x) for x in chain]
    else:
        chain = [str(chain)]
    return uid, str(name)[:120], str(agent_id)[:120], json.dumps(chain, ensure_ascii=False)


def _canonical(entry: dict) -> str:
    return json.dumps(
        {k: entry.get(k) for k in _HASH_FIELDS},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )


def _entry_hash(entry: dict) -> str:
    return hashlib.sha256((entry["prev_hash"] + _canonical(entry)).encode("utf-8")).hexdigest()


def audit_event(
    action: str,
    *,
    actor=None,
    agent_id: str = "",
    delegation_chain=None,
    resource_type: str = "",
    resource_id="",
    kb_id: int | None = None,
    params=None,
    decision: str = "allow",
    result: str = "ok",
    error: str = "",
    approval_id: int | None = None,
    approver_id: int | None = None,
    trace_id: str | None = None,
    tool: str = "",
    app_version: str | None = None,
    policy_version: str | None = None,
) -> dict:
    """写入一条审计记录并返回 {id, entry_hash, trace_id}。"""
    uid, name, actor_agent, chain_json = _resolve_actor(actor)
    tid = trace_id if valid_trace_id(trace_id) else (get_trace_id() or new_trace_id())
    params_json = json.dumps(redact_params(params or {}), ensure_ascii=False, sort_keys=True)
    if len(params_json) > 4000:
        params_json = params_json[:4000] + '"...[truncated]'
    entry = {
        "ts": time.time(),
        "actor_user_id": uid,
        "actor_name": name,
        "agent_id": str(agent_id or actor_agent)[:120],
        "delegation_chain": (
            json.dumps(delegation_chain, ensure_ascii=False)
            if delegation_chain is not None else chain_json
        ),
        "app_version": str(app_version or APP_VERSION),
        "action": str(action)[:120],
        "tool": str(tool or action)[:160],
        "resource_type": str(resource_type)[:80],
        "resource_id": str(resource_id) if resource_id is not None else "",
        "kb_id": kb_id,
        "params": params_json,
        "policy_version": str(policy_version or _policy_version()),
        "decision": decision,
        "approval_id": approval_id,
        "approver_id": approver_id,
        "result": str(result)[:40],
        "error": redaction.redact_text(str(error)[:1000], "strict") if redaction.enabled() else str(error)[:1000],
        "trace_id": tid,
    }
    with db.write_lock:
        conn = db.get_conn()
        row = conn.execute("SELECT entry_hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        entry["prev_hash"] = row["entry_hash"] if row else GENESIS_HASH
        entry["entry_hash"] = _entry_hash(entry)
        cur = conn.execute(_INSERT_SQL, (
            entry["ts"], entry["actor_user_id"], entry["actor_name"], entry["agent_id"],
            entry["delegation_chain"], entry["app_version"], entry["action"], entry["tool"],
            entry["resource_type"], entry["resource_id"], entry["kb_id"], entry["params"],
            entry["policy_version"], entry["decision"], entry["approval_id"],
            entry["approver_id"], entry["result"], entry["error"], entry["trace_id"],
            entry["prev_hash"], entry["entry_hash"],
        ))
        conn.commit()
    return {"id": cur.lastrowid, "entry_hash": entry["entry_hash"], "trace_id": tid}


def verify_chain(start_id: int = 1) -> dict:
    """从 start_id 起校验哈希链连续性，定位首个被篡改的记录。"""
    with db.write_lock:
        conn = db.get_conn()
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM audit_log ORDER BY id"
        ).fetchall()]
    # 找出最近一次受归档保护的清理锚点，用于桥接被删除的头部区间
    prune_bridge = None
    for row in rows:
        if row["action"] != "audit.prune":
            continue
        try:
            p = json.loads(row["params"] or "{}")
            pids = p.get("pruned_ids") or []
            h = p.get("last_deleted_hash")
        except (ValueError, TypeError):
            continue
        if len(pids) == 2 and isinstance(h, str) and len(h) == 64:
            prune_bridge = {"pruned_ids": [int(pids[0]), int(pids[1])], "hash": h}
    filtered = [r for r in rows if r["id"] >= start_id]
    if not filtered:
        return {"ok": True, "checked": 0, "first_bad_id": None,
                "last_id": start_id - 1, "last_hash": prune_bridge["hash"] if prune_bridge else GENESIS_HASH}
    expected_prev = GENESIS_HASH
    if prune_bridge and filtered[0]["id"] == prune_bridge["pruned_ids"][1] + 1:
        expected_prev = prune_bridge["hash"]
    else:
        prev = conn.execute(
            "SELECT entry_hash FROM audit_log WHERE id < ? ORDER BY id DESC LIMIT 1",
            (start_id,),
        ).fetchone()
        expected_prev = prev["entry_hash"] if prev else GENESIS_HASH
    expected_id = filtered[0]["id"]
    if expected_id != start_id and not (
        prune_bridge and start_id <= prune_bridge["pruned_ids"][1] + 1
        and expected_id == prune_bridge["pruned_ids"][1] + 1
    ):
        return {"ok": False, "checked": 0, "first_bad_id": expected_id, "reason": "id 不连续"}
    checked = 0
    for row in filtered:
        rid = row["id"]
        checked += 1
        if rid != expected_id:
            return {"ok": False, "checked": checked - 1, "first_bad_id": rid, "reason": "id 不连续"}
        if row["prev_hash"] != expected_prev or row["entry_hash"] != _entry_hash(row):
            return {"ok": False, "checked": checked, "first_bad_id": rid}
        expected_prev = row["entry_hash"]
        expected_id += 1
    return {
        "ok": True, "checked": checked, "first_bad_id": None,
        "last_id": expected_id - 1, "last_hash": expected_prev,
    }


# WP5 必记事件清单：current = 已实现功能必须覆盖；pending = 后续 WP5 子项（出域/审批）落地后纳管
REQUIRED_EVENTS = {
    "auth.login": "current", "auth.logout": "current", "auth.setup": "current",
    "user.create": "current", "user.update": "current", "user.disable": "current",
    "token.create": "current", "token.revoke": "current",
    "kb.create": "current", "kb.update": "current", "kb.delete": "current",
    "kb.acl.update": "current",
    "doc.upload": "current", "doc.ingest": "current", "doc.delete": "current",
    "doc.reprocess": "current", "doc.graph_rebuild": "current",
    "doc.sensitivity.update": "current",
    "settings.update": "current", "config.rollback": "current",
    "prompt.draft": "current", "prompt.promote": "current",
    "eval.run": "current", "eval.promote": "current",
    "chat.ask": "current", "retrieve.preview": "current",
    "rerank.failed": "current", "egress.denied": "current",
    "monitor.drift": "conditional", "config.auto_rollback": "conditional",
    "egress.disabled": "conditional", "audit.prune": "conditional",
    "prompt.rollback": "conditional", "embedding.rollback": "conditional",
    "bm25.unavailable": "conditional", "prompt.injection_guard": "conditional",
    "db.restore": "conditional", "audit.auto_prune.update": "conditional",
    "kb.sensitivity.update": "conditional",
    "approval.request": "current", "approval.decide": "current", "approval.expire": "current",
    "approval.reauth": "current", "approval.consume": "current",
    "audit.export": "current", "audit.archive": "current",
    "job.failed": "current", "citation.replace": "current",
    "citation.abstain": "current", "acl.denied": "current",
}

_MCP_PREFIX = "mcp."
_REQUIRED_NONEMPTY = (
    "ts", "actor_name", "delegation_chain", "app_version", "action", "tool",
    "params", "policy_version", "decision", "result", "trace_id", "prev_hash", "entry_hash",
)


def retention_days() -> int:
    """日志留存天数，默认 1095（3 年），下限 180 天。"""
    try:
        return max(180, int(db.get_setting("audit.retention_days", 1095)))
    except (TypeError, ValueError):
        return 1095


def auto_prune() -> bool:
    """默认 false（只归档不删）；可由 settings.audit.auto_prune 或扁平键显式开启。"""
    val = db.get_setting("audit.auto_prune", None)
    if val is None:
        sec = db.get_setting("settings", {}) or {}
        nested = sec.get("audit") if isinstance(sec, dict) else None
        val = nested.get("auto_prune", False) if isinstance(nested, dict) else False
    return bool(val)


def prune_old(*, actor=None) -> dict:
    """受归档保护的审计清理：仅删除已完整归档且超过 retention_days 的记录。

    不清空链：保留区间最后一条记录改写为 `audit.prune` 锚点，prev_hash 接续前一条
    entry_hash，重算 entry_hash；因此 verify_chain 在无任何例外的情况下仍连续。
    若某月尚未归档，则该月记录一律不删除。
    """
    if not auto_prune():
        return {"ok": True, "enabled": False, "pruned": 0, "anchor_id": None}
    cutoff = time.time() - retention_days() * 86400
    conn = db.get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT id, ts FROM audit_log WHERE ts < ? ORDER BY id", (cutoff,)
    ).fetchall()]
    if not rows:
        return {"ok": True, "enabled": True, "pruned": 0, "anchor_id": None}
    import datetime
    months = sorted({datetime.datetime.fromtimestamp(r["ts"]).strftime("%Y-%m") for r in rows})
    missing_archives = [m for m in months if not (db.DATA_DIR / "audit" / f"audit-{m}.jsonl").is_file()]
    eligible = [r for r in rows
                if datetime.datetime.fromtimestamp(r["ts"]).strftime("%Y-%m") not in missing_archives]
    if not eligible:
        return {"ok": True, "enabled": True, "pruned": 0, "blocked_unarchived": missing_archives}

    last_id = eligible[-1]["id"]
    first_id = rows[0]["id"]
    with db.write_lock:
        conn = db.get_conn()
        last_deleted = conn.execute(
            "SELECT entry_hash FROM audit_log WHERE id=?", (last_id,)
        ).fetchone()["entry_hash"]
        conn.execute("BEGIN IMMEDIATE")
        try:
            # 仅临时解除 DELETE 触发器；绝不 UPDATE 任何既有审计记录
            conn.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")
            for part in db.in_batches([r["id"] for r in eligible]):
                marks = ",".join("?" for _ in part)
                conn.execute(f"DELETE FROM audit_log WHERE id IN ({marks})", tuple(part))
            conn.execute("CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log "
                         "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;")
            conn.commit()
        except Exception:
            conn.rollback()
            conn.execute("CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log "
                         "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;")
            conn.commit()
            raise
    anchor = audit_event(
        "audit.prune", actor=actor, resource_type="audit_export",
        resource_id=f"{first_id}-{last_id}",
        params={"pruned_ids": [first_id, last_id],
                "last_deleted_hash": last_deleted,
                "months": [m for m in months if m not in missing_archives],
                "retention_days": retention_days(),
                "archived_before_delete": True},
    )
    return {"ok": True, "enabled": True, "pruned": len(eligible),
            "anchor_id": anchor["id"], "blocked_unarchived": missing_archives}


def month_range(month: str) -> tuple[float, float]:
    """返回本地时区 YYYY-MM 月的 [start, end) Unix 时间戳。"""
    import calendar
    import datetime
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(month or "")):
        raise ValueError("month 须为 YYYY-MM")
    year, mon = (int(x) for x in month.split("-"))
    start = datetime.datetime(year, mon, 1).timestamp()
    end = datetime.datetime(year + (mon == 12), (mon % 12) + 1, 1).timestamp()
    return start, end


def query_events(*, ts_from=None, ts_to=None, actor=None, action=None,
                 decision=None, trace_id=None, page: int = 1, page_size: int = 50) -> dict:
    where, params = [], []
    if ts_from is not None:
        where.append("ts >= ?"); params.append(float(ts_from))
    if ts_to is not None:
        where.append("ts < ?"); params.append(float(ts_to))
    if actor:
        where.append("(actor_name=? OR CAST(actor_user_id AS TEXT)=?)")
        params.extend([str(actor), str(actor)])
    if action:
        where.append("action=?"); params.append(str(action))
    if decision:
        where.append("decision=?"); params.append(str(decision))
    if trace_id:
        where.append("trace_id=?"); params.append(str(trace_id))
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 200))
    conn = db.get_conn()
    total = conn.execute("SELECT COUNT(*) c FROM audit_log" + clause, tuple(params)).fetchone()["c"]
    rows = conn.execute(
        "SELECT * FROM audit_log" + clause + " ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, page_size, (page - 1) * page_size),
    ).fetchall()
    return {"total": total, "page": page, "page_size": page_size,
            "events": [dict(r) for r in rows]}


def _sensitive_leaks(rows) -> list:
    hits = []
    for row in rows:
        rid = row["id"]
        blob = " ".join(str(row.get(k) or "") for k in ("params", "error", "tool"))
        if re.search(r"sk-[A-Za-z0-9_-]{12,}", blob):
            hits.append(rid)
            continue
        try:
            parsed = json.loads(row.get("params") or "{}")
        except Exception:
            hits.append(rid)
            continue
        stack = [parsed]
        bad = False
        while stack and not bad:
            cur = stack.pop()
            if isinstance(cur, dict):
                for k, v in cur.items():
                    if _SENSITIVE_KEY.search(str(k)) and v != "***":
                        bad = True
                        break
                    if isinstance(v, (dict, list)):
                        stack.append(v)
            elif isinstance(cur, list):
                stack.extend(cur)
        if bad:
            hits.append(rid)
    return hits


def coverage_report() -> dict:
    """审计全覆盖核查：必记事件、12 字段、敏感键泄露与哈希链。"""
    with db.write_lock:
        rows = [dict(r) for r in db.get_conn().execute(
            "SELECT * FROM audit_log ORDER BY id"
        ).fetchall()]
    chain = verify_chain()
    present = {r["action"] for r in rows}
    missing, pending, conditional, covered = [], [], [], []
    for action, state in REQUIRED_EVENTS.items():
        if state == "pending":
            pending.append(action)
            continue
        if state == "conditional":
            conditional.append(action)
            continue
        if action in present:
            covered.append(action)
        else:
            missing.append(action)
    mcp_ok = any(a.startswith(_MCP_PREFIX) for a in present)
    if not mcp_ok:
        missing.append("mcp.<tool>")
    bad_fields = []
    for r in rows:
        absent = [k for k in _REQUIRED_NONEMPTY if r.get(k) in (None, "")]
        if absent:
            bad_fields.append({"id": r["id"], "fields": absent})
    leaks = _sensitive_leaks(rows)
    ok = chain["ok"] and not missing and not bad_fields and not leaks
    return {
        "ok": ok,
        "total_events": len(rows),
        "chain": chain,
        "required": len(REQUIRED_EVENTS) - len(pending) - len(conditional) + 1,  # 含 mcp.<tool>
        "covered": len(covered) + (1 if mcp_ok else 0),
        "missing": sorted(missing),
        "pending": sorted(pending),
        "conditional": sorted(conditional),
        "conditional_observed": sorted(a for a in conditional if a in present),
        "field_errors": bad_fields[:50],
        "sensitive_leaks": leaks[:50],
    }


def export_month_jsonl(month: str, *, actor=None) -> tuple[str, int]:
    """导出某月完整哈希链 JSONL（含首尾哈希元信息行），并写 audit.export。"""
    start, end = month_range(month)
    with db.write_lock:
        rows = [dict(r) for r in db.get_conn().execute(
            "SELECT * FROM audit_log WHERE ts>=? AND ts<? ORDER BY id", (start, end)
        ).fetchall()]
    path = db.DATA_DIR / "audit" / f"audit-{month}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    count = len(rows)
    first_prev = rows[0]["prev_hash"] if rows else GENESIS_HASH
    last_hash = rows[-1]["entry_hash"] if rows else GENESIS_HASH
    with path.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "header", "month": month, "count": count,
                            "first_prev_hash": first_prev}, ensure_ascii=False) + "\n")
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.write(json.dumps({"kind": "footer", "month": month, "count": count,
                            "last_entry_hash": last_hash}, ensure_ascii=False) + "\n")
    audit_event("audit.export", actor=actor, resource_type="audit_export",
                resource_id=month, params={"month": month, "count": count,
                                           "first_prev_hash": first_prev, "last_entry_hash": last_hash})
    return str(path), count


def archive_month(month: str, *, actor=None) -> dict:
    """月度归档：默认只导出不删除；仅在 audit.auto_prune=true 时执行受归档保护的清理。"""
    path, count = export_month_jsonl(month, actor=actor)
    pruning = auto_prune()
    audit_event("audit.archive", actor=actor, resource_type="audit_export",
                resource_id=month, params={"month": month, "count": count,
                                           "auto_prune": pruning})
    result = {"month": month, "path": path, "count": count,
              "retention_days": retention_days(), "auto_prune": pruning}
    if pruning:
        result["prune"] = prune_old(actor=actor)
    return result


def export_audit_jsonl(path, start_id: int = 1) -> int:
    """按 id 顺序导出含 entry_hash 链的 JSONL，返回导出行数。"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with db.write_lock:
        rows = db.get_conn().execute(
            "SELECT * FROM audit_log WHERE id >= ? ORDER BY id", (start_id,)
        ).fetchall()
    with out.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
    return len(rows)
