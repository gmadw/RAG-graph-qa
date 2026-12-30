"""高危动作审批与复认证：状态机、证据包、双人审批、一次性原子消费。

审批状态：pending → approved / rejected / expired → used。
双人模式（security.dual_approval 或 ≥2 个启用 admin）要求两个不同 admin 批准；
单管理员降级模式以「复认证 + 证据包 + 审计」替代第二人，并在审计中标注 degraded。
"""

from __future__ import annotations

import hashlib
import json
import time

from . import audit, auth, db

DEFAULT_TTL = 1800.0
HIGH_RISK_ACTIONS = frozenset({
    "kb.delete", "doc.batch_delete", "kb.acl.admin",
    "doc.sensitivity.high", "audit.export", "backup.full",
})


def dual_approval_required() -> bool:
    """显式设置优先；未设置时按启用管理员数量自适应（≥2 启用双人）。"""
    raw = db.get_setting("security.dual_approval")
    if raw is not None:
        return bool(raw)
    admins = db.get_conn().execute(
        "SELECT COUNT(*) c FROM users WHERE role='admin' AND disabled=0"
    ).fetchone()["c"]
    return int(admins) >= 2


def payload_digest(payload) -> str:
    text = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_admin(user) -> bool:
    return bool(user and user.get("role") == "admin" and not user.get("disabled"))


def verify_reauth(user, password: str, confirm_text: str, expected_confirm: str) -> float:
    """复认证：重新输入本人口令 + 确认文本（如知识库名），失败写拒绝审计。"""
    now = time.time()
    uid = user.get("id") if isinstance(user, dict) else None
    ok_pw = bool(user and auth.verify_password(password or "", user.get("password_hash", "")))
    ok_txt = bool(expected_confirm) and str(confirm_text or "").strip() == str(expected_confirm).strip()
    ok = ok_pw and ok_txt
    audit.audit_event(
        "approval.reauth", actor=user, decision="allow" if ok else "deny",
        result="ok" if ok else "error",
        error="" if ok else "复认证失败（口令或确认文本不匹配）",
        params={"user_id": uid, "confirm_required": bool(expected_confirm)},
    )
    if not ok:
        raise PermissionError("复认证失败：请重新输入密码与目标名称")
    return now


def auto_evidence(request_type: str, payload: dict) -> dict:
    """自动生成证据包，避免审批人重复劳动；含回滚点信息。"""
    conn = db.get_conn()
    ev: dict = {"request_type": request_type, "irreversible": True}
    if request_type == "kb.delete":
        kid = payload.get("kb_id")
        docs = conn.execute("SELECT id, filename, chunk_count FROM documents WHERE kb_id=?", (kid,)).fetchall()
        chunks = conn.execute(
            "SELECT COUNT(*) c FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE d.kb_id=?", (kid,)
        ).fetchone()["c"]
        ents = conn.execute(
            "SELECT COUNT(DISTINCT id) c FROM ("
            "SELECT r.head_id id FROM relations r JOIN documents d ON d.id=r.doc_id WHERE d.kb_id=? "
            "UNION SELECT r.tail_id id FROM relations r JOIN documents d ON d.id=r.doc_id WHERE d.kb_id=?)",
            (kid, kid),
        ).fetchone()["c"]
        backup = db.backup_db(label="pre-delete-kb")
        ev.update({
            "documents": len(docs), "chunks": chunks, "entities": ents,
            "backup_path": str(backup) if backup else "",
            "doc_list": [{"id": d["id"], "filename": d["filename"]} for d in docs[:100]],
            "rollback": "备份文件 + 审计 approval_id",
        })
    elif request_type == "doc.batch_delete":
        ids = [int(x) for x in (payload.get("doc_ids") or []) if str(x).isdigit()]
        backup = db.backup_db(label="pre-batch-delete")
        mark = ",".join("?" * len(ids)) if ids else "''"
        rows = conn.execute(
            f"SELECT id, filename, chunk_count FROM documents WHERE id IN ({mark})", tuple(ids)
        ).fetchall() if ids else []
        ev.update({
            "documents": len(rows),
            "chunks": sum(int(r["chunk_count"] or 0) for r in rows),
            "doc_list": [{"id": r["id"], "filename": r["filename"]} for r in rows[:100]],
            "backup_path": str(backup) if backup else "",
            "warning": "删除后向量、BM25、关系、实体与反链同步清理，不可恢复",
            "rollback": "备份文件 + 审计 approval_id",
        })
    elif request_type == "kb.acl.admin":
        kid = payload.get("kb_id")
        before = [dict(r) for r in conn.execute(
            "SELECT principal_type, principal_id, permission FROM kb_acl WHERE kb_id=?", (kid,)
        ).fetchall()]
        affected = len({r["principal_id"] for r in before})
        ev.update({"kb_id": kid, "before_acl": before[:100],
                   "after_acl": (payload.get("entries") or [])[:100],
                   "affected_principals": affected,
                   "rollback": "旧 ACL 快照见 before_acl"})
    elif request_type == "doc.sensitivity.high":
        did = payload.get("doc_id")
        doc = conn.execute("SELECT kb_id, filename, sensitivity FROM documents WHERE id=?", (did,)).fetchone()
        ev.update({"doc_id": did, "filename": doc["filename"] if doc else "",
                   "before_sensitivity": doc["sensitivity"] if doc else None,
                   "after_sensitivity": payload.get("sensitivity"),
                   "rollback": "按旧密级 PATCH 恢复"})
    elif request_type == "audit.export":
        month = str(payload.get("month") or "")
        try:
            from . import audit as _audit
            start, end = _audit.month_range(month)
            cnt = conn.execute("SELECT COUNT(*) c FROM audit_log WHERE ts>=? AND ts<?",
                               (start, end)).fetchone()["c"]
        except ValueError:
            cnt = 0
        ev.update({"month": month, "rows": cnt})
    elif request_type == "backup.full":
        backup = db.backup_db(label="manual-full")
        ev.update({"backup_path": str(backup) if backup else ""})
    return ev


def request(request_type: str, payload: dict, *, requested_by: dict,
            reauth_password: str, confirm_text: str, expected_confirm: str,
            ttl: float = DEFAULT_TTL, evidence: dict | None = None) -> dict:
    """发起高危动作审批；复认证必过，自动生成证据包。"""
    if request_type not in HIGH_RISK_ACTIONS:
        raise ValueError(f"未知高危动作：{request_type}")
    if not _is_admin(requested_by):
        raise PermissionError("仅管理员可发起高危动作审批")
    now = verify_reauth(requested_by, reauth_password, confirm_text, expected_confirm)
    digest = payload_digest(payload)
    ev = {**auto_evidence(request_type, payload or {}), **(evidence or {})}
    required = 2 if dual_approval_required() else 1
    uid = int(requested_by["id"])
    with db.write_lock:
        conn = db.get_conn()
        cur = conn.execute(
            "INSERT INTO approvals(request_type,payload,evidence,requested_by,status,"
            "approver_1,approver_2,required,payload_hash,reauth_at,created_at,expires_at,decided_at) "
            "VALUES(?,?,?,?,'pending',NULL,NULL,?,?,?,?,?,NULL)",
            (request_type, json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
             json.dumps(ev, ensure_ascii=False), uid, required, digest, now,
             now, now + max(60.0, float(ttl))),
        )
        conn.commit()
        aid = int(cur.lastrowid)
    audit.audit_event(
        "approval.request", actor=requested_by, resource_type="approval", resource_id=aid,
        params={"request_type": request_type, "required": required,
                "expires_in_s": int(max(60.0, float(ttl))),
                "evidence_keys": sorted(ev.keys()), "payload_hash": digest[:16]},
    )
    if required == 1:
        # 单管理员降级：复认证 + 证据包 + 审计替代第二人
        with db.write_lock:
            conn = db.get_conn()
            conn.execute(
                "UPDATE approvals SET status='approved', approver_1=?, decided_at=? WHERE id=?",
                (uid, now, aid),
            )
            conn.commit()
        audit.audit_event(
            "approval.decide", actor=requested_by, resource_type="approval", resource_id=aid,
            params={"approve": True, "degraded": True,
                    "degraded_reason": "single_admin_reauth",
                    "request_type": request_type},
        )
    return get(aid)


def get(approval_id: int) -> dict | None:
    row = db.get_conn().execute(
        "SELECT * FROM approvals WHERE id=?", (approval_id,)
    ).fetchone()
    return dict(row) if row else None


def list_approvals(limit: int = 50) -> list:
    expire_stale()
    rows = db.get_conn().execute(
        "SELECT * FROM approvals ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 200)),)
    ).fetchall()
    return [dict(r) for r in rows]


def expire_stale(now: float | None = None) -> int:
    now = time.time() if now is None else float(now)
    with db.write_lock:
        conn = db.get_conn()
        rows = conn.execute(
            "SELECT * FROM approvals WHERE status='pending' AND expires_at<?", (now,)
        ).fetchall()
        for r in rows:
            conn.execute("UPDATE approvals SET status='expired' WHERE id=?", (r["id"],))
        if rows:
            conn.commit()
    for r in rows:
        audit.audit_event("approval.expire", resource_type="approval", resource_id=r["id"],
                          params={"request_type": r["request_type"],
                                  "requested_by": r["requested_by"]})
    return len(rows)


def decide(approval_id: int, *, approver: dict, approve: bool, reason: str = "") -> dict:
    """另一个管理员批准/拒绝；自审拦截、过期拦截、双人要求两个不同 approver。"""
    if not _is_admin(approver):
        raise PermissionError("仅管理员可审批")
    expire_stale()
    uid = int(approver["id"])
    now = time.time()
    with db.write_lock:
        conn = db.get_conn()
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if not row:
            raise ValueError("审批请求不存在")
        row = dict(row)
        if row["status"] != "pending":
            raise PermissionError(f"审批请求状态不可决策：{row['status']}")
        if uid == int(row["requested_by"] or -1):
            audit.audit_event("approval.decide", actor=approver,
                              resource_type="approval", resource_id=approval_id,
                              decision="deny", result="error", error="禁止自审",
                              params={"request_type": row["request_type"]})
            raise PermissionError("禁止自审：必须由其他管理员批准")
        a1 = row["approver_1"]
        a2 = row["approver_2"]
        if a1 is not None and int(a1) == uid:
            raise PermissionError("同一管理员不可重复批准")
        if approve:
            if int(row["required"] or 1) >= 2:
                if a1 is None:
                    a1 = uid
                    status = "pending"
                else:
                    a2 = uid
                    status = "approved"
            else:
                a1 = uid
                status = "approved"
            conn.execute(
                "UPDATE approvals SET status=?, approver_1=?, approver_2=?, decided_at=? WHERE id=?",
                (status, a1, a2, now if status == "approved" else None, approval_id),
            )
        else:
            conn.execute("UPDATE approvals SET status='rejected', decided_at=? WHERE id=?",
                         (now, approval_id))
        conn.commit()
    audit.audit_event(
        "approval.decide", actor=approver, resource_type="approval", resource_id=approval_id,
        decision="allow" if approve else "deny", result="ok",
        error=reason[:500] if not approve else "",
        params={"approve": bool(approve), "request_type": row["request_type"],
                "degraded": False, "required": row["required"]},
    )
    return get(approval_id)


def consume(approval_id: int, *, request_type: str, payload: dict, actor=None) -> dict:
    """执行接口一次性原子消费审批，并校验请求类型与 payload 摘要，防盗用/调包。"""
    if not approval_id:
        raise PermissionError("高危动作需要 approval_id")
    expire_stale()
    digest = payload_digest(payload)
    now = time.time()
    with db.write_lock:
        conn = db.get_conn()
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if not row:
            raise PermissionError("审批请求不存在")
        row = dict(row)
        if row["status"] != "approved":
            raise PermissionError(f"审批未通过或已使用：{row['status']}")
        if row["request_type"] != request_type:
            raise PermissionError("审批请求类型与目标动作不匹配")
        if row["payload_hash"] and row["payload_hash"] != digest:
            raise PermissionError("审批后执行参数被修改，请重新申请审批")
        cur = conn.execute(
            "UPDATE approvals SET status='used', used_at=? WHERE id=? AND status='approved'",
            (now, approval_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise PermissionError("审批已被并发消费")
    audit.audit_event(
        "approval.consume", actor=actor, resource_type="approval", resource_id=approval_id,
        params={"request_type": request_type, "payload_hash": digest[:16]},
    )
    return row
