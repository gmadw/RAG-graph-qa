
import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException, Request, Query
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from . import approvals, authority, bm25, db, config, config_snapshots, documents, folder_source, graph, jobs, monitor, notes, policy, prompts, rag, scheduler, auth, authz, audit
from .providers import test_section, list_models, ProviderError

ROOT = Path(__file__).resolve().parent.parent.parent
FRONTEND = ROOT / "frontend"

if os.environ.get("RAG_FRONTEND"):
    FRONTEND = Path(os.environ["RAG_FRONTEND"])



_BACKGROUND_TASKS: set = set()

app = FastAPI(title="RAG Graph QA", version="1.0.0")
audit.APP_VERSION = app.version
app.add_middleware(
    CORSMiddleware,




    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
    allow_origins=[o.strip() for o in os.environ.get("RAG_CORS_ORIGINS", "").split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(authz.AccessDenied)
async def access_denied_handler(request: Request, exc: authz.AccessDenied):
    audit.audit_event(
        "acl.denied", actor=getattr(request.state, "principal", None),
        decision="deny", result="error", error=exc.message,
        tool=request.url.path, params={"method": request.method},
    )
    return JSONResponse({"error": exc.message}, status_code=exc.status)


@app.middleware("http")
async def frontend_no_cache(request, call_next):

    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/") or path.endswith(
        (".html", ".js", ".css", ".map")
    ):
        if "cache-control" not in {k.lower() for k in response.headers}:
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.middleware("http")
async def jobs_inline_drain(request, call_next):
    """测试/同步排空模式：在响应返回前真实消费 ingestion_jobs，保持与生产同一条队列链路。"""
    response = await call_next(request)
    if jobs.inline_mode() and request.method != "GET":
        try:
            await asyncio.to_thread(jobs.drain)
        except Exception as e:
            print(f"[jobs] inline 排空异常：{e}", flush=True)
    return response


@app.middleware("http")
async def auth_guard(request, call_next):
    """team 模式无有效凭证的 /api/* 一律 401；single 模式注入本机管理员。"""
    principal = auth.principal_from_request(request)
    request.state.principal = principal
    path = request.url.path
    if auth.auth_mode() == "team" and path.startswith("/api/") and request.method != "OPTIONS":
        public = (
            "/api/health", "/api/auth/login", "/api/auth/setup", "/api/auth/logout",
        )
        if path not in public and principal is None:
            audit.audit_event(
                "acl.denied", decision="deny", result="error",
                error="未认证或凭证无效", tool=path, params={"method": request.method},
            )
            return JSONResponse({"error": "未登录或凭证无效"}, status_code=401)
    scope_token = authz.set_scope(authz.scope_for(principal))
    principal_token = authz.set_principal(principal)
    try:
        return await call_next(request)
    finally:
        authz.reset_principal(principal_token)
        authz.reset_scope(scope_token)


@app.middleware("http")
async def trace_context(request, call_next):
    """X-Trace-Id 透传/生成、写入 contextvars 并回写响应头；必须位于最外层。"""
    token = audit.set_trace_id(request.headers.get("X-Trace-Id"))
    tid = audit.get_trace_id()
    try:
        response = await call_next(request)
    finally:
        audit.reset_trace_id(token)
    response.headers["X-Trace-Id"] = tid
    return response


ALLOWED_SUFFIXES = folder_source.SUPPORTED_SUFFIXES


@app.on_event("startup")
def startup():
    db.init_db()
    from . import bm25, prompts
    if not bm25.init_runtime():
        print("[degraded] SQLite 不支持 FTS5，已回退向量+图谱两路检索", flush=True)
    prompts.ensure_seeded()
    _register_job_handlers()
    if not jobs.inline_mode():
        recovered = jobs.recover()
        if recovered:
            print(f"[jobs] 启动恢复：已重新入队 {recovered} 篇未完成任务", flush=True)
    jobs.start_worker()
    scheduler.start()
    setup_token = auth.ensure_setup_token()
    if setup_token:
        print("\n" + "=" * 62)
        print("  [team 模式] 尚未创建管理员，一次性初始化令牌（30 分钟有效）：")
        print(f"  {setup_token}")
        print("  请调用 POST /api/auth/setup 提交 setup_token + username + password")
        print("=" * 62 + "\n", flush=True)


@app.on_event("shutdown")
def shutdown():
    scheduler.stop()
    jobs.stop_worker()



@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


def _set_session_cookie(response, request: Request, raw: str):
    response.set_cookie(
        auth.SESSION_COOKIE, raw, httponly=True, samesite="lax", path="/",
        secure=_is_https(request), max_age=auth.SESSION_TTL,
    )


def _principal(request: Request | None):
    if request is None:
        return authz.Principal.single()
    p = getattr(request.state, "principal", None)
    return p if p is not None else authz.Principal.single()


def _scope(request: Request) -> authz.AccessScope:
    return authz.scope_for(_principal(request))


def _kb_scope(request: Request, kb_id: int | None) -> authz.AccessScope:
    """显式 kb_id 不在可读集合时 404（不暴露库是否存在）；未指定时取整个 scope。"""
    s = _scope(request)
    if kb_id is None:
        return s
    if not authz.can_read_kb(s, kb_id):
        raise HTTPException(404, "知识库不存在或无权访问")
    return authz.narrow_scope(s, kb_id)


def _require_kb_admin(request: Request, kb_id: int):
    p = _principal(request)
    authz.require_admin(p)
    return p


def _write_kb(request: Request, kb_id: int):
    if kb_id is None:
        raise HTTPException(400, "知识库不存在")
    authz.require_kb_write(_principal(request), kb_id)


def _expected_confirm(request_type: str, payload: dict) -> str:
    """确认文本由服务端推导，客户端无法自定义降低复认证强度。"""
    if request_type in ("kb.delete", "kb.acl.admin"):
        kb = db.get_kb(payload.get("kb_id"))
        return (kb or {}).get("name") or ""
    if request_type == "doc.batch_delete":
        return f"删除{len(payload.get('doc_ids') or [])}篇文档"
    if request_type == "doc.sensitivity.high":
        doc = db.get_document(payload.get("doc_id"))
        return (doc or {}).get("filename") or ""
    if request_type == "audit.export":
        return str(payload.get("month") or "")
    return ""


def _approval_guard(p, request_type: str, payload: dict, approval_id: int | None,
                    *, reauth_password: str | None = None,
                    confirm_text: str | None = None) -> dict:
    """返回证据包；team 模式强制审批/复认证，single 模式保留审计与证据包。"""
    if p.auth_mode != "team":
        return approvals.auto_evidence(request_type, payload)
    if approval_id:
        approvals.consume(approval_id, request_type=request_type, payload=payload, actor=p)
    elif reauth_password is not None or confirm_text is not None:
        user = auth.get_user(p.user_id) if p.user_id else None
        approver = {**(user or {}), "role": p.role, "id": p.user_id}
        res = approvals.request(
            request_type, payload, requested_by=approver,
            reauth_password=reauth_password or "", confirm_text=confirm_text or "",
            expected_confirm=_expected_confirm(request_type, payload),
        )
        if res["status"] != "approved":
            raise HTTPException(409, "复认证已通过，等待其他管理员批准（30 分钟内有效）")
    else:
        raise HTTPException(
            409, "该动作属高危操作：请先复认证申请 approval_id，或携带已批准的 approval_id"
        )
    return approvals.auto_evidence(request_type, payload)


class ApprovalIn(BaseModel):
    request_type: str
    payload: dict = Field(default_factory=dict)
    reauth_password: str
    confirm_text: str


class ApprovalDecideIn(BaseModel):
    approve: bool
    reason: str = ""


@app.post("/api/approvals")
def create_approval(body: ApprovalIn, request: Request):
    p = _principal(request)
    authz.require_admin(p)
    user = auth.get_user(p.user_id) if p.user_id else None
    approver = {**(user or {}), "role": p.role, "id": p.user_id}
    try:
        return approvals.request(
            body.request_type, body.payload, requested_by=approver,
            reauth_password=body.reauth_password, confirm_text=body.confirm_text,
            expected_confirm=_expected_confirm(body.request_type, body.payload),
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except PermissionError as e:
        raise HTTPException(403, str(e))


@app.get("/api/approvals")
def list_approvals(request: Request, limit: int = 50):
    authz.require_admin(_principal(request))
    return approvals.list_approvals(limit=limit)


@app.post("/api/approvals/{approval_id}/decide")
def decide_approval(approval_id: int, body: ApprovalDecideIn, request: Request):
    p = _principal(request)
    authz.require_admin(p)
    user = auth.get_user(p.user_id) if p.user_id else None
    approver = {**(user or {}), "role": p.role, "id": p.user_id}
    try:
        return approvals.decide(approval_id, approver=approver,
                                approve=body.approve, reason=body.reason)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e))


def _doc_for_write(request: Request, doc_id: int):
    doc = db.get_document(doc_id, scope=_scope(request))
    if not doc:
        raise HTTPException(404, "文档不存在或无权访问")
    _write_kb(request, doc.get("kb_id"))
    return doc


def _chat_accessible(request: Request, chat_id: int):
    p = _principal(request)
    chat = db.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "会话不存在")
    s = authz.scope_for(p)
    if chat.get("kb_id") is not None and not authz.can_read_kb(s, chat["kb_id"]):
        raise HTTPException(404, "会话不存在或无权访问")
    if p.auth_mode == "team" and not p.is_admin and chat.get("user_id") != p.user_id:
        raise HTTPException(404, "会话不存在或无权访问")
    return chat


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or \
        (request.headers.get("x-forwarded-proto") or "").lower() == "https"


class SetupIn(BaseModel):
    setup_token: str
    username: str
    password: str


class LoginIn(BaseModel):
    username: str
    password: str


class UserIn(BaseModel):
    username: str
    password: str
    role: str = "viewer"
    clearance: int = 0
    display_name: str = ""


class UserPatchIn(BaseModel):
    role: str | None = None
    clearance: int | None = None
    disabled: bool | None = None
    display_name: str | None = None


class PasswordResetIn(BaseModel):
    password: str


class TokenIn(BaseModel):
    label: str = ""
    scopes: dict
    expires_at: float | None = None
    user_id: int | None = None


class AclIn(BaseModel):
    entries: list[dict]
    approval_id: int | None = None
    reauth_password: str | None = None
    confirm_text: str | None = None


@app.post("/api/auth/setup")
def auth_setup(body: SetupIn, request: Request):
    try:
        admin = auth.setup_first_admin(body.setup_token, body.username, body.password)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    raw, expires = auth.create_session(admin["id"])
    resp = JSONResponse({"ok": True, "user": {
        "id": admin["id"], "username": admin["username"], "role": admin["role"],
        "clearance": admin["clearance"],
    }})
    _set_session_cookie(resp, request, raw)
    return resp


@app.post("/api/auth/login")
def auth_login(body: LoginIn, request: Request):
    user = auth.authenticate(body.username, body.password)
    if not user:
        raise HTTPException(401, "用户名或密码错误")
    raw, expires = auth.create_session(user["id"])
    resp = JSONResponse({"ok": True, "user": {
        "id": user["id"], "username": user["username"], "role": user["role"],
        "clearance": user["clearance"],
    }})
    _set_session_cookie(resp, request, raw)
    return resp


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    raw = request.cookies.get(auth.SESSION_COOKIE)
    p = _principal(request)
    auth.revoke_session(raw)
    audit.audit_event("auth.logout", actor=p, tool=request.url.path)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.SESSION_COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def auth_me(request: Request):
    p = _principal(request)
    scope = authz.scope_for(p)
    return {
        "auth_mode": auth.auth_mode(),
        "principal": {
            "user_id": p.user_id, "username": p.username, "role": p.role,
            "clearance": p.clearance, "agent_id": p.agent_id,
        },
        "scope": {
            "kb_ids": sorted(scope.kb_ids), "clearance": scope.clearance,
            "is_admin": scope.is_admin, "signature": scope.signature,
        },
        "setup_required": auth.auth_mode() == "team" and auth.user_count() == 0,
    }


@app.get("/api/health")
def health(probe: int = 0):
    conn = db.get_conn()
    now = time.time()
    chain = audit.verify_chain()
    last = conn.execute("SELECT MAX(ts) FROM audit_log").fetchone()[0]
    wal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    rerank_fails = conn.execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='rerank.failed' AND ts>?",
        (now - 300,),
    ).fetchone()["c"]
    job_failed_24h = conn.execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action='job.failed' AND ts>?", (now - 86400,)
    ).fetchone()["c"]
    breaches = scheduler.sync_breaches()
    anon_breaches = [{k: v for k, v in b.items() if k != "name"} for b in breaches]
    local = policy.local_ready()
    cfg = config.get_settings()
    latest_eval = conn.execute(
        "SELECT id, gate_passed, created_at FROM eval_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    job_counts = jobs.counts()
    idx_status = conn.execute(
        "SELECT COUNT(*) c FROM ingestion_jobs WHERE kind='reembed' AND status IN ('pending','running')"
    ).fetchone()["c"]
    return {
        "version": app.version,
        "auth_mode": auth.auth_mode(),
        "db": {"ok": True, "wal": wal, "user_version": db.SCHEMA_VERSION},
        "scheduler": {
            "last_tick": db.get_setting("scheduler.last_tick"),
            "jobs_pending": job_counts["pending"] + job_counts["running"],
            "jobs_failed_24h": job_failed_24h,
        },
        "sync": {
            "breaches": anon_breaches,
            "last_ok": {str(r["kb_id"]): r["last_ok_at"] for r in conn.execute(
                "SELECT kb_id, last_ok_at FROM sync_state WHERE last_ok_at IS NOT NULL"
            ).fetchall()},
        },
        "index": {"pending_reembed": idx_status,
                  "active_embed_tag": config.active_embed_tag(cfg)},
        "evals": {
            "latest_run": latest_eval["id"] if latest_eval else None,
            "latest_passed": bool(latest_eval["gate_passed"]) if latest_eval else None,
            "stale_days": round((now - latest_eval["created_at"]) / 86400, 2) if latest_eval else None,
        },
        "egress": {
            "provider_class": {s: local[s]["class"] for s in policy.SECTIONS},
            "local_ready": local["all_local"],
            "confidential_kbs": local["confidential_kbs"],
            "sections": local,
            "unacknowledged_cloud": policy.unacknowledged_cloud(cfg),
            "ollama_reachable": policy.probe_local_endpoint("llm") if probe else None,
        },
        "citations": {"mode": (cfg.get("citations") or {}).get("mode", "warn")},
        "monitor": monitor.drift_status(now),
        "jobs": {
            "mode": "inline" if jobs.inline_mode() else "worker",
            "pending": job_counts["pending"] + job_counts["running"],
            "failed": job_counts["error"],
            "counts": job_counts,
        },
        "audit": {
            "chain_ok": chain["ok"], "checked": chain["checked"],
            "first_bad_id": chain["first_bad_id"], "last_ts": last,
        },
        "degraded": {
            "rerank_failed_5m": rerank_fails,
            "fts5_available": bm25.available(),
            "bm25_enabled": bool((cfg.get("retrieval") or {}).get("bm25_enabled", True)) and bm25.available(),
            "bm25_fallback": not bm25.available(),
        },
        "sync_breaches": anon_breaches,
        "authority": authority.l3_status(),
        "setup_required": auth.auth_mode() == "team" and auth.user_count() == 0,
    }


@app.get("/api/jobs")
def list_jobs(status: str | None = None, limit: int = 50, request: Request = None):
    if _principal(request).auth_mode == "team":
        authz.require_admin(_principal(request))
    return {"counts": jobs.counts(), "jobs": jobs.list_jobs(limit=limit, status=status),
            "handlers": list(jobs.handlers())}


@app.get("/api/index/status")
def index_status(request: Request = None):
    cfg = config.get_settings()
    pending = db.get_conn().execute(
        "SELECT COUNT(*) c FROM ingestion_jobs WHERE kind='reembed' AND status IN ('pending','running')"
    ).fetchone()["c"]
    return {
        "active_embed_tag": config.active_embed_tag(cfg),
        "configured_embed_tag": config.embed_tag(cfg),
        "pending_embed_tag": str(db.get_setting("index.pending_embed_tag") or ""),
        "pending_reembed": pending,
    }


def _audit_ts(value: str | None):
    if value is None or not str(value).strip():
        return None
    raw = str(value).strip()
    try:
        return float(raw)
    except ValueError:
        try:
            import datetime
            return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            raise HTTPException(400, "时间参数须为 Unix 秒或 ISO 时间")


@app.get("/api/audit")
def query_audit(request: Request, from_: str | None = Query(None, alias="from"), to: str | None = None,
                actor: str | None = None, action: str | None = None,
                decision: str | None = None, trace_id: str | None = None,
                page: int = 1, page_size: int = 50):
    authz.require_admin(_principal(request))
    return audit.query_events(
        ts_from=_audit_ts(from_), ts_to=_audit_ts(to),
        actor=actor, action=action, decision=decision, trace_id=trace_id,
        page=page, page_size=page_size,
    )


@app.get("/api/audit/verify")
def verify_audit_api(request: Request):
    authz.require_admin(_principal(request))
    report = audit.coverage_report()
    return {"ok": audit.verify_chain()["ok"] and report["ok"], **report}


@app.get("/api/audit/export")
def export_audit_api(month: str, request: Request, reauth_password: str | None = None):
    p = _principal(request)
    authz.require_admin(p)
    try:
        if p.auth_mode == "team":
            user = auth.get_user(p.user_id) if p.user_id else None
            try:
                approvals.verify_reauth(user, reauth_password or "", month, month)
            except PermissionError as e:
                raise HTTPException(403, str(e))
        path, count = audit.export_month_jsonl(month, actor=p)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return FileResponse(path, media_type="application/x-ndjson",
                        filename=f"audit-{month}.jsonl",
                        headers={"X-Audit-Count": str(count)})


@app.post("/api/audit/archive")
def archive_audit_api(month: str, request: Request, reauth_password: str | None = None):
    p = _principal(request)
    authz.require_admin(p)
    if p.auth_mode == "team":
        user = auth.get_user(p.user_id) if p.user_id else None
        try:
            approvals.verify_reauth(user, reauth_password or "", month, month)
        except PermissionError as e:
            raise HTTPException(403, str(e))
    try:
        return audit.archive_month(month, actor=p)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/users")
def list_users(request: Request):
    authz.require_admin(_principal(request))
    return [{"id": u["id"], "username": u["username"], "display_name": u["display_name"],
             "role": u["role"], "clearance": u["clearance"], "disabled": u["disabled"],
             "created_at": u["created_at"]}
            for u in db.get_conn().execute("SELECT * FROM users ORDER BY id").fetchall()]


@app.post("/api/users")
def create_user_api(body: UserIn, request: Request):
    p = _principal(request)
    authz.require_admin(p)
    try:
        user = auth.create_user(body.username, body.password, role=body.role,
                                clearance=body.clearance, display_name=body.display_name,
                                actor=p)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": user["id"], "username": user["username"]}


@app.patch("/api/users/{user_id}")
def patch_user_api(user_id: int, body: UserPatchIn, request: Request):
    p = _principal(request)
    authz.require_admin(p)
    try:
        user = auth.update_user(
            user_id, role=body.role, clearance=body.clearance,
            disabled=body.disabled, display_name=body.display_name, actor=p,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not user:
        raise HTTPException(404, "用户不存在")
    return {"ok": True}


@app.post("/api/users/{user_id}/reset-password")
def reset_password_api(user_id: int, body: PasswordResetIn, request: Request):
    p = _principal(request)
    authz.require_admin(p)
    try:
        ok = auth.reset_password(user_id, body.password, actor=p)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not ok:
        raise HTTPException(404, "用户不存在")
    return {"ok": True}


@app.get("/api/tokens")
def list_tokens_api(request: Request):
    p = _principal(request)
    if p.auth_mode == "team" and not p.is_admin and p.user_id is None:
        raise HTTPException(403, "需要管理员权限")
    rows = auth.list_api_tokens(None if p.is_admin else p.user_id)
    return [{k: r[k] for k in ("id", "user_id", "label", "scopes", "expires_at",
                               "revoked_at", "last_used_at", "created_at")}
            for r in rows]


@app.post("/api/tokens")
def create_token_api(body: TokenIn, request: Request):
    p = _principal(request)
    uid = body.user_id if (body.user_id and p.is_admin) else p.user_id
    if uid is None:
        raise HTTPException(400, "single 模式需通过 auth_admin.py 发行令牌")
    if body.user_id and not p.is_admin and body.user_id != p.user_id:
        raise HTTPException(403, "不能为其他用户签发令牌")
    try:
        raw, row = auth.issue_api_token(uid, label=body.label, scopes=body.scopes,
                                        expires_at=body.expires_at, actor=p)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": row["id"], "token": raw, "scopes": json.loads(row["scopes"])}


@app.delete("/api/tokens/{token_id}")
def revoke_token_api(token_id: int, request: Request):
    p = _principal(request)
    row = auth.get_api_token(token_id)
    if not row:
        raise HTTPException(404, "令牌不存在")
    if not p.is_admin and row["user_id"] != p.user_id:
        raise HTTPException(403, "无权撤销该令牌")
    auth.revoke_api_token(token_id, actor=p)
    return {"ok": True}


@app.get("/api/kbs/{kb_id}/acl")
def get_kb_acl(kb_id: int, request: Request):
    p = _principal(request)
    authz.require_kb_read(authz.scope_for(p), kb_id)
    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    rows = db.get_conn().execute(
        "SELECT principal_type,principal_id,permission,granted_by,created_at "
        "FROM kb_acl WHERE kb_id=? ORDER BY principal_type,principal_id,permission",
        (kb_id,),
    ).fetchall()
    return [dict(r) for r in rows]


@app.put("/api/kbs/{kb_id}/acl")
def put_kb_acl(kb_id: int, body: AclIn, request: Request):
    p = _principal(request)
    if not p.is_admin:
        perms = db.get_conn().execute(
            "SELECT permission FROM kb_acl WHERE kb_id=? "
            "AND ((principal_type='user' AND principal_id=?) OR (principal_type='role' AND principal_id=?))",
            (kb_id, str(p.user_id or ""), p.role),
        ).fetchall()
        if not any(r["permission"] == "admin" for r in perms):
            raise HTTPException(403, "需要知识库管理员或系统管理员权限")
    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    valid = {("user", "read"), ("user", "write"), ("user", "admin"),
             ("role", "read"), ("role", "write"), ("role", "admin")}
    entries = []
    for e in body.entries:
        ptype, pid, perm = e.get("principal_type"), str(e.get("principal_id") or ""), e.get("permission")
        if (ptype, perm) not in valid or not pid:
            raise HTTPException(400, "ACL 条目格式非法")
        if ptype == "user":
            if not pid.isdigit() or not auth.get_user(int(pid)):
                raise HTTPException(400, f"用户 {pid} 不存在")
        entries.append((kb_id, ptype, pid, perm, p.user_id, time.time()))
    after_entries = [
        {"principal_type": e[1], "principal_id": e[2], "permission": e[3]} for e in entries
    ]
    evidence = {}
    if any(x["permission"] == "admin" for x in after_entries):
        evidence = _approval_guard(
            p, "kb.acl.admin", {"kb_id": kb_id, "entries": after_entries},
            body.approval_id, reauth_password=body.reauth_password,
            confirm_text=body.confirm_text,
        )
    with db.write_lock:
        conn = db.get_conn()
        before = [dict(r) for r in conn.execute("SELECT * FROM kb_acl WHERE kb_id=?", (kb_id,)).fetchall()]
        conn.execute("DELETE FROM kb_acl WHERE kb_id=?", (kb_id,))
        conn.executemany(
            "INSERT OR IGNORE INTO kb_acl(kb_id,principal_type,principal_id,permission,granted_by,created_at) "
            "VALUES(?,?,?,?,?,?)", entries,
        )
        conn.commit()
    authz.invalidate_acl()
    audit.audit_event("kb.acl.update", actor=p, resource_type="knowledge_base",
                      resource_id=kb_id, kb_id=kb_id,
                      params={"before": before, "after": after_entries,
                              "approval_id": body.approval_id,
                              "evidence": {"affected_principals": evidence.get("affected_principals")}
                              if evidence else {}})
    return {"ok": True, "entries": len(entries)}




@app.get("/api/presets")
def presets():
    return config.PRESETS


class ProviderAckIn(BaseModel):
    provider: str
    reviewer: str
    reviewed_at: str
    source_url: str = ""
    training: str = ""
    retention: str = ""
    region: str = ""
    subprocessors: str = ""
    verdict: str = ""


@app.get("/api/providers/acks")
def get_provider_acks(request: Request):
    authz.require_admin(_principal(request))
    return {"acks": policy.provider_acks(),
            "unacknowledged_cloud": policy.unacknowledged_cloud()}


@app.post("/api/providers/acks")
def put_provider_ack(body: ProviderAckIn, request: Request):
    authz.require_admin(_principal(request))
    return {"ok": True, "ack": policy.set_provider_ack(
        body.provider, reviewer=body.reviewer, reviewed_at=body.reviewed_at,
        source_url=body.source_url, training=body.training, retention=body.retention,
        region=body.region, subprocessors=body.subprocessors, verdict=body.verdict,
    )}


@app.get("/api/settings")
def get_settings(request: Request):
    if _principal(request).auth_mode == "team":
        authz.require_admin(_principal(request))
    return config.mask_settings(config.get_settings())


class SettingsIn(BaseModel):
    llm: dict | None = None
    embedding: dict | None = None
    rerank: dict | None = None
    ocr: dict | None = None
    graph: dict | None = None
    retrieval: dict | None = None
    ontology: dict | None = None
    auth: dict | None = None
    security: dict | None = None
    audit: dict | None = None
    sync: dict | None = None
    scheduler: dict | None = None
    redaction: dict | None = None
    evals: dict | None = None
    monitor: dict | None = None


@app.put("/api/settings")
def put_settings(cfg: SettingsIn, request: Request):
    p = _principal(request)
    if p.auth_mode == "team":
        authz.require_admin(p)
    data = cfg.model_dump(exclude_none=True)
    auth_cfg = data.pop("auth", None)
    sec_cfg = data.pop("security", None)
    if auth_cfg is not None:
        if "mode" not in auth_cfg:
            raise HTTPException(400, "auth 设置仅支持 mode")
        try:
            auth.set_auth_mode(auth_cfg["mode"], actor=p)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if auth.auth_mode() == "single" and not is_loopback_host(str(request.client.host if request.client else "")):
            raise HTTPException(400, "非本机访问不能切换为 single 模式")
    if sec_cfg is not None:
        allowed_sec = {"policy_version", "local_endpoints", "dual_approval", "egress_enforce"}
        if not set(sec_cfg).issubset(allowed_sec):
            raise HTTPException(400, "security 设置仅支持 policy_version/local_endpoints/dual_approval/egress_enforce")
        if "policy_version" in sec_cfg:
            db.set_setting("security.policy_version", str(sec_cfg["policy_version"])[:40])
            audit.audit_event("security.policy_version.update", actor=p,
                              params={"policy_version": str(sec_cfg["policy_version"])[:40]})
        if "local_endpoints" in sec_cfg:
            raw = sec_cfg["local_endpoints"]
            val = [str(x).strip() for x in raw.split(",")] if isinstance(raw, str) else [str(x) for x in (raw or [])]
            val = [x for x in val if x][:50]
            db.set_setting("security.local_endpoints", val)
            audit.audit_event("security.local_endpoints.update", actor=p,
                              params={"endpoints": val})
        if "dual_approval" in sec_cfg:
            db.set_setting("security.dual_approval", bool(sec_cfg["dual_approval"]))
            audit.audit_event("security.dual_approval.update", actor=p,
                              params={"dual_approval": bool(sec_cfg["dual_approval"])})
        if "egress_enforce" in sec_cfg:
            db.set_setting("security.egress_enforce", bool(sec_cfg["egress_enforce"]))
            audit.audit_event("security.egress_enforce.update", actor=p,
                              params={"egress_enforce": bool(sec_cfg["egress_enforce"])})
    audit_cfg = data.pop("audit", None)
    if audit_cfg is not None:
        if "retention_days" in audit_cfg:
            try:
                days = int(audit_cfg["retention_days"])
            except (TypeError, ValueError):
                raise HTTPException(400, "audit.retention_days 须为整数")
            if days < 180:
                raise HTTPException(400, "日志留存不得低于 180 天")
            old_days = audit.retention_days()
            db.set_setting("audit.retention_days", days)
            audit.audit_event("audit.retention.update", actor=p,
                              params={"before": old_days, "after": days})
        if "auto_prune" in audit_cfg:
            enabled = bool(audit_cfg["auto_prune"])
            old_prune = audit.auto_prune()
            db.set_setting("audit.auto_prune", enabled)
            audit.audit_event("audit.auto_prune.update", actor=p,
                              params={"before": old_prune, "after": enabled})
            if enabled:
                audit.prune_old(actor=p)
        elif "retention_days" not in audit_cfg:
            raise HTTPException(400, "audit 设置仅支持 retention_days/auto_prune")
    before = config.get_settings()
    gating = bool(data) and config_snapshots.gating_active() and config_snapshots.golden_dataset_path().is_file()
    if gating:
        candidate = {**before, **{k: {**before.get(k, {}), **v}
                                 for k, v in data.items() if isinstance(v, dict)}}
        snap = config_snapshots.snapshot_if_high_risk(before, candidate, p.user_id)
        if snap is not None:
            audit.audit_event("config.candidate_created", actor=p,
                              resource_type="config_snapshot", resource_id=snap["id"],
                              params={"diffs": snap["sections"]})
            return {
                "ok": True, "eval_required": True, "snapshot_id": snap["id"],
                "settings": config.mask_settings(before), "auth_mode": auth.auth_mode(),
            }
    saved = config.save_settings(data) if data else config.get_settings()
    if data:
        after = config.get_settings()
        snap = config_snapshots.snapshot_if_high_risk(before, after, p.user_id)
        if snap is not None:
            # 无人工确认基线：应用但标记 unverified
            with db.write_lock:
                db.get_conn().execute(
                    "UPDATE config_snapshots SET status='unverified' WHERE id=?", (snap["id"],)
                )
                db.get_conn().commit()
            audit.audit_event("config.unverified", actor=p, resource_type="config_snapshot",
                              resource_id=snap["id"], params={"sections": sorted(after.keys())})
        if config.embed_tag(before) != config.embed_tag(after):
            config_snapshots.begin_embedding_transition(config.embed_tag(after), actor=p)
        audit.audit_event("settings.update", actor=p,
                          params={"sections": sorted(data.keys())})
    return {"ok": True, "settings": config.mask_settings(saved), "auth_mode": auth.auth_mode()}


@app.post("/api/settings/test/{section}")
async def test_conn(section: str, request: Request):
    if _principal(request).auth_mode == "team":
        authz.require_admin(_principal(request))
    if section not in ("llm", "embedding", "rerank", "ocr"):
        raise HTTPException(400, "section 必须是 llm/embedding/rerank/ocr")
    return await test_section(section)


@app.get("/api/settings/models/{section}")
async def probe_models(section: str, request: Request):

    if _principal(request).auth_mode == "team":
        authz.require_admin(_principal(request))
    if section not in ("llm", "embedding", "rerank", "ocr"):
        raise HTTPException(400, "section 必须是 llm/embedding/rerank/ocr")
    try:
        return await list_models(section)
    except ProviderError as e:
        return {"ok": False, "models": [], "error": str(e)}




class KbIn(BaseModel):
    name: str

    description: str | None = None

    source_dir: str | None = None
    redaction_policy: str | None = None
    default_sensitivity: int | None = None


def _sensitivity_level(value, *, allow_none=False) -> int | None:
    if value is None and allow_none:
        return None
    try:
        level = int(value)
    except (TypeError, ValueError):
        raise HTTPException(400, "密级须为 1（L1 普通）、2（L2 机密）或 3（L3 绝密）")
    if level not in (1, 2, 3):
        raise HTTPException(400, "密级须为 1（L1 普通）、2（L2 机密）或 3（L3 绝密）")
    return level


@app.get("/api/kbs")
def list_kbs(request: Request):
    scope = _scope(request)
    return [kb for kb in db.list_kbs() if kb["id"] in scope.kb_ids]


@app.post("/api/kbs")
async def create_kb(body: KbIn, request: Request):
    authz.require_admin(_principal(request))
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "知识库名称不能为空")
    if len(name) > 60:
        raise HTTPException(400, "知识库名称过长（最多 60 字）")
    source_dir = ""
    if (body.source_dir or "").strip():
        try:
            source_dir = str(folder_source.normalize_dir(body.source_dir))
        except ValueError as e:
            raise HTTPException(400, str(e))
    from . import redaction
    policy = redaction.normalize_policy(body.redaction_policy or "off")
    if body.redaction_policy and policy != str(body.redaction_policy).lower():
        raise HTTPException(400, "redaction_policy 须为 off/basic/strict")
    sensitivity = _sensitivity_level(body.default_sensitivity) if body.default_sensitivity is not None else 1
    if sensitivity >= 2 and body.redaction_policy is None:
        policy = "strict"
    kb_id = db.create_kb(name, body.description or "", source_dir,
                         redaction_policy=policy, default_sensitivity=sensitivity)
    audit.audit_event("kb.create", actor=_principal(request), tool=request.url.path,
                      resource_type="knowledge_base", resource_id=kb_id, kb_id=kb_id,
                      params={"name": name, "source_dir": bool(source_dir),
                              "redaction_policy": policy, "default_sensitivity": sensitivity})
    if not source_dir:
        return {"ok": True, "id": kb_id}
    try:
        result = await asyncio.to_thread(folder_source.sync_kb, kb_id,
                                         trigger="manual_scan", actor=_principal(request) if request else None)
    except (ValueError, OSError) as e:

        return {"ok": True, "id": kb_id, "source_dir": source_dir, "scan_error": str(e)}
    batch_id = audit.new_trace_id()
    for doc_id in result.pop("process_ids"):
        jobs.enqueue("ingest", doc_id=doc_id, kb_id=kb_id,
                     payload={"trigger": "folder_create"}, actor=_principal(request),
                     batch_id=batch_id)
    return {"ok": True, "id": kb_id, "scan": result}


@app.put("/api/kbs/{kb_id}")
def update_kb(kb_id: int, body: KbIn, request: Request):
    authz.require_admin(_principal(request))
    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "知识库名称不能为空")
    if len(name) > 60:
        raise HTTPException(400, "知识库名称过长（最多 60 字）")
    from . import redaction
    policy = None
    if body.redaction_policy is not None:
        policy = redaction.normalize_policy(body.redaction_policy)
        if policy != str(body.redaction_policy).lower():
            raise HTTPException(400, "redaction_policy 须为 off/basic/strict")
    sensitivity = _sensitivity_level(body.default_sensitivity, allow_none=True)
    before = db.get_kb(kb_id)
    upgraded_docs = 0
    if sensitivity is not None and sensitivity > int(before.get("default_sensitivity") or 1):
        # 库升密时存量文档不得滞留在更低密级（fail-closed）；降密不自动下调单篇密级
        with db.write_lock:
            conn = db.get_conn()
            cur = conn.execute(
                "UPDATE documents SET sensitivity=? WHERE kb_id=? AND sensitivity < ?",
                (sensitivity, kb_id, sensitivity),
            )
            upgraded_docs = cur.rowcount
            conn.commit()
    db.rename_kb(kb_id, name, body.description, redaction_policy=policy,
                 default_sensitivity=sensitivity)
    after = db.get_kb(kb_id)
    audit.audit_event("kb.update", actor=_principal(request), tool=request.url.path,
                      resource_type="knowledge_base", resource_id=kb_id, kb_id=kb_id,
                      params={"before": {k: before.get(k) for k in ("name", "description", "redaction_policy", "default_sensitivity")},
                              "after": {k: after.get(k) for k in ("name", "description", "redaction_policy", "default_sensitivity")},
                              "upgraded_docs": upgraded_docs})
    if sensitivity is not None and sensitivity != int(before.get("default_sensitivity") or 1):
        authz.invalidate_acl()
        audit.audit_event("kb.sensitivity.update", actor=_principal(request),
                          tool=request.url.path, resource_type="knowledge_base",
                          resource_id=kb_id, kb_id=kb_id,
                          params={"before": before.get("default_sensitivity"),
                                  "after": sensitivity, "upgraded_docs": upgraded_docs})
    return {"ok": True, "upgraded_docs": upgraded_docs}


@app.delete("/api/kbs/{kb_id}")
def delete_kb(kb_id: int, request: Request, approval_id: int | None = None,
              reauth_password: str | None = None, confirm_text: str | None = None):
    p = _principal(request)
    authz.require_admin(p)
    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    if db.count_kbs() <= 1:
        raise HTTPException(400, "至少需要保留一个知识库")
    payload = {"kb_id": kb_id}
    evidence = _approval_guard(p, "kb.delete", payload, approval_id,
                               reauth_password=reauth_password, confirm_text=confirm_text)
    before = {"kb": db.get_kb(kb_id), "documents": len(db.list_documents(kb_id)),
              "approval_id": approval_id,
              "evidence": {k: evidence.get(k) for k in ("documents", "chunks", "entities", "backup_path")}}
    removed = db.delete_kb(kb_id)
    authz.invalidate_acl()
    audit.audit_event("kb.delete", actor=p, resource_type="knowledge_base",
                      resource_id=kb_id, kb_id=kb_id, params=before)
    return {"ok": True, "removed_docs": removed}


@app.post("/api/kbs/{kb_id}/source/scan")
async def scan_kb_source(kb_id: int, request: Request):

    _write_kb(request, kb_id)
    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    try:
        result = await asyncio.to_thread(folder_source.sync_kb, kb_id,
                                         trigger="manual_scan", actor=_principal(request) if request else None)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    batch_id = audit.new_trace_id()
    for doc_id in result.pop("process_ids"):
        jobs.enqueue("ingest", doc_id=doc_id, kb_id=kb_id,
                     payload={"trigger": "manual_scan"}, actor=_principal(request),
                     batch_id=batch_id)
    return {"ok": True, **result}


@app.get("/api/kbs/{kb_id}/sync-status")
def kb_sync_status(kb_id: int, request: Request = None):
    _kb_scope(request, kb_id)
    st = scheduler.status(kb_id)
    if st is None:
        raise HTTPException(404, "知识库不存在或无权访问")
    return st


@app.get("/api/sync/status")
def all_sync_status(request: Request = None):
    scope = _scope(request)
    return [s for s in scheduler.all_status() if s["kb_id"] in scope.kb_ids]


@app.get("/api/fs/dirs")
def browse_dirs(path: str = "", request: Request = None):
    p = _principal(request) if request is not None else authz.Principal.single()
    team = p.auth_mode == "team"
    allowed_roots = []
    if team:
        raw_roots = [r.strip() for r in os.environ.get("RAG_FS_ROOTS", "").split(";") if r.strip()]
        if not raw_roots:
            raise HTTPException(
                403, "team 模式未配置 RAG_FS_ROOTS（分号分隔的绝对路径），默认禁止浏览服务器目录"
            )
        for r in raw_roots:
            try:
                rp = Path(r).expanduser().resolve()
                if rp.is_dir():
                    allowed_roots.append(rp)
            except OSError:
                continue
        if not allowed_roots:
            raise HTTPException(403, "RAG_FS_ROOTS 中的目录均不存在")
    raw = (path or "").strip().strip('"').strip("'")
    if raw:
        try:
            cur = Path(raw).expanduser().resolve()
        except OSError:
            raise HTTPException(400, "路径无法解析")
        if team and not any(cur == root or root in cur.parents for root in allowed_roots):
            raise HTTPException(403, "目录超出 RAG_FS_ROOTS 允许范围")
        if not cur.is_dir():
            raise HTTPException(400, f"目录不存在：{cur}")
    else:
        cur = allowed_roots[0] if team else (Path.home() if Path.home().is_dir() else Path("/"))
    roots = [str(r) for r in allowed_roots] if team else []
    if not team:
        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                drive = Path(f"{letter}:\\")
                try:
                    if drive.exists():
                        roots.append(str(drive))
                except OSError:
                    continue
        else:
            roots = ["/"]
    dirs = []
    try:
        entries = sorted(cur.iterdir(), key=lambda p: p.name.lower())
    except PermissionError:
        raise HTTPException(403, "没有权限访问该目录")
    except OSError as e:
        raise HTTPException(400, str(e))
    for entry in entries:
        try:
            if entry.is_dir() and not entry.name.startswith("."):
                dirs.append({"name": entry.name, "path": str(entry)})
        except OSError:
            continue
    return {
        "path": str(cur),
        "parent": str(cur.parent) if cur.parent != cur and (
            not team or any(cur.parent == r or r in cur.parent.parents for r in allowed_roots)
        ) else "",
        "dirs": dirs,
        "roots": roots,
    }





MAX_UPLOAD_FILES = 20
MAX_UPLOAD_MB = int(os.environ.get("RAG_MAX_UPLOAD_MB", "100"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024


@app.post("/api/documents/upload")
async def upload(files: list[UploadFile] = File(...), kb_id: int | None = None,
                 request: Request = None):
    p = _principal(request) if request is not None else authz.Principal.single()
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(413, f"单次最多上传 {MAX_UPLOAD_FILES} 个文件，请分批导入")
    if kb_id is None:
        visible = sorted(_scope(request).kb_ids) if request is not None else [k["id"] for k in db.list_kbs()]
        kb_id = visible[0] if visible else None
    _write_kb(request, kb_id)
    if not db.kb_exists(kb_id):
        raise HTTPException(400, "指定的知识库不存在")
    kb_default_sens = int((db.get_kb(kb_id) or {}).get("default_sensitivity") or 0)


    rejected = []
    prepared = []
    for f in files:

        safe_name = Path((f.filename or "upload").replace("\\", "/")).name or "upload"
        suffix = Path(safe_name).suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            rejected.append(safe_name)
            continue
        prepared.append((f, safe_name))
    if rejected and not prepared:
        raise HTTPException(
            400, f"不支持的文件类型：{ '、'.join(rejected[:5]) }{'…' if len(rejected) > 5 else ''}，"
                 "仅支持 pdf/docx/md/txt 与常见图片格式"
        )
    saved_ids = []
    skipped = []
    for f, safe_name in prepared:
        suffix = Path(safe_name).suffix.lower()
        doc_id = db.insert_document(safe_name, suffix, 0, "", kb_id=kb_id)
        if kb_default_sens:
            db.update_document(doc_id, sensitivity=kb_default_sens)
        dest = db.document_path_for(kb_id, doc_id, safe_name)
        size = 0
        hasher = hashlib.sha256()
        try:
            with open(dest, "wb") as out:
                while True:
                    buf = await f.read(1024 * 256)
                    if not buf:
                        break
                    size += len(buf)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            413,
                            f"文件 {safe_name} 超过单文件上限 {MAX_UPLOAD_MB}MB，已中止保存",
                        )
                    hasher.update(buf)
                    out.write(buf)
        except HTTPException:

            db.delete_document(doc_id)
            try:
                dest.unlink()
            except OSError:
                pass
            raise
        except Exception:

            db.delete_document(doc_id)
            try:
                dest.unlink()
            except OSError:
                pass
            raise HTTPException(500, f"文件 {safe_name} 保存失败")
        content_hash = hasher.hexdigest()
        dup = db.find_document_by_hash(content_hash, kb_id=kb_id)
        if dup:

            db.delete_document(doc_id)
            try:
                dest.unlink()
            except OSError:
                pass
            skipped.append({"filename": safe_name, "existing_id": dup["id"]})
            continue
        db.update_document(doc_id, size=size, content_hash=content_hash)
        saved_ids.append(doc_id)
    batch_id = audit.new_trace_id()
    for doc_id in saved_ids:
        jobs.enqueue("ingest", doc_id=doc_id, kb_id=kb_id,
                     payload={"trigger": "upload"}, actor=p, batch_id=batch_id)
    audit.audit_event("doc.upload", actor=p, tool=request.url.path if request else "/api/documents/upload",
                      kb_id=kb_id, resource_type="document", resource_id=saved_ids[0] if saved_ids else "",
                      params={"files": len(saved_ids), "skipped": len(skipped),
                              "rejected": len(rejected), "names": [x[1] for x in prepared][:20]})
    return {"ok": True, "doc_ids": saved_ids, "skipped": skipped, "rejected": rejected}


async def _process_one(doc_id: int):
    await documents.process_document(doc_id)
    await _post_graph_tasks(doc_id, kb_finalize=False)


async def _finalize_kb_notes(kb_id):

    try:
        if db.note_link_stats(kb_id)["notes"]:
            edges = notes.link_notes(kb_id)
            if edges:
                print(f"[notes] 知识库#{kb_id} 双链边：{edges} 条")
    except Exception as e:
        print(f"[notes] 知识库#{kb_id} 双链重建失败（已忽略）：{e}")


async def _post_graph_tasks(doc_id: int, *, kb_finalize: bool = True):

    try:
        merged = await graph.detect_aliases_for_doc(doc_id)
        if merged:
            print(f"[graph] 文档#{doc_id} 实体消解：合并 {merged} 个别名实体")
        described = await graph.describe_entities_for_doc(doc_id)
        if described:
            print(f"[graph] 文档#{doc_id} 实体描述：生成 {described} 条")
        if config.get_settings().get("graph", {}).get("completion"):
            added = await graph.complete_graph_for_doc(doc_id)
            if added:
                print(f"[graph] 文档#{doc_id} 图谱补全：新增 {added} 条推断关系")
    except Exception as e:
        print(f"[graph] 文档#{doc_id} 图谱后处理失败（已忽略）：{e}")
    if kb_finalize:
        kb_id = (db.get_document(doc_id) or {}).get("kb_id")
        await _finalize_kb_notes(kb_id)


@app.get("/api/chunks/{chunk_id}/source")
def chunk_source(chunk_id: int, request: Request):
    s = _scope(request)
    c = db.get_chunk(chunk_id)
    if not c or not db.doc_visible(c.get("doc_id"), s):
        raise HTTPException(404, "分块不存在或无权访问")
    doc = db.get_document(c["doc_id"])
    body = (db.get_document_text(c["doc_id"]) or {}).get("text") or ""
    text = c.get("text") or ""
    cs, ce = int(c.get("char_start") if c.get("char_start") is not None else -1), \
             int(c.get("char_end") if c.get("char_end") is not None else -1)
    if body and cs >= 0 and ce > cs and body[cs:ce] == text:
        before, after = body[max(0, cs - 500):cs], body[ce:ce + 500]
    else:
        before, after, cs, ce = "", "", -1, -1
    return {
        "doc_id": c["doc_id"],
        "filename": doc["filename"] if doc else "",
        "page_no": c.get("page_no"),
        "char_start": cs, "char_end": ce,
        "quote_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "snippet_before": before, "snippet_text": text, "snippet_after": after,
    }


class DocSensitivityIn(BaseModel):
    sensitivity: int
    approval_id: int | None = None
    reauth_password: str | None = None
    confirm_text: str | None = None


@app.get("/api/documents")
def list_docs(kb_id: int | None = None, request: Request = None):
    return db.list_documents(kb_id, scope=_kb_scope(request, kb_id))


@app.patch("/api/documents/{doc_id}")
def patch_doc_sensitivity(doc_id: int, body: DocSensitivityIn, request: Request):
    p = _principal(request)
    doc = db.get_document(doc_id, scope=_scope(request))
    if not doc:
        raise HTTPException(404, "文档不存在或无权访问")
    if p.auth_mode == "team":
        perms = db.get_conn().execute(
            "SELECT permission FROM kb_acl WHERE kb_id=? AND "
            "((principal_type='user' AND principal_id=?) OR (principal_type='role' AND principal_id=?))",
            (doc.get("kb_id"), str(p.user_id or ""), p.role),
        ).fetchall()
        if not p.is_admin and not any(r["permission"] == "admin" for r in perms):
            raise HTTPException(403, "需要知识库管理员权限才能修改密级")
    if body.sensitivity < 0 or body.sensitivity > 3:
        raise HTTPException(400, "文档密级须为 0–3")
    old = int(doc.get("sensitivity") or 0)
    if body.sensitivity >= 2:
        _approval_guard(p, "doc.sensitivity.high",
                        {"doc_id": doc_id, "sensitivity": body.sensitivity},
                        body.approval_id, reauth_password=body.reauth_password,
                        confirm_text=body.confirm_text)
    db.update_document(doc_id, sensitivity=body.sensitivity)
    authz.invalidate_acl()
    audit.audit_event("doc.sensitivity.update", actor=p, resource_type="document",
                      resource_id=doc_id, kb_id=doc.get("kb_id"),
                      params={"before": old, "after": body.sensitivity,
                              "approval_id": body.approval_id})
    return {"ok": True, "sensitivity": body.sensitivity}


class BatchDeleteIn(BaseModel):
    doc_ids: list[int]
    approval_id: int | None = None
    reauth_password: str | None = None
    confirm_text: str | None = None


@app.post("/api/documents/batch-delete")
def batch_delete_docs(body: BatchDeleteIn, request: Request):
    p = _principal(request)
    ids = sorted({int(x) for x in body.doc_ids if str(x).isdigit()})
    if not ids:
        raise HTTPException(400, "请选择要删除的文档")
    docs = [_doc_for_write(request, did) for did in ids]
    kb_total = {}
    kb_del = {}
    for d in docs:
        kid = d.get("kb_id")
        if kid is not None:
            if kid not in kb_total:
                kb_total[kid] = len(db.list_documents(kid))
            kb_del[kid] = kb_del.get(kid, 0) + 1
    clearing = any(kb_total.get(k, 0) <= n for k, n in kb_del.items())
    if len(ids) > 10 or clearing:
        _approval_guard(p, "doc.batch_delete", {"doc_ids": ids}, body.approval_id,
                        reauth_password=body.reauth_password, confirm_text=body.confirm_text)
    for did in ids:
        db.delete_document(did)
    audit.audit_event("doc.batch_delete", actor=p, tool=request.url.path,
                      resource_type="document", resource_id=ids[0],
                      params={"doc_ids": ids, "count": len(ids),
                              "clearing_library": clearing, "approval_id": body.approval_id})
    return {"ok": True, "deleted": len(ids)}


@app.delete("/api/documents/{doc_id}")
def del_doc(doc_id: int, request: Request):
    doc = _doc_for_write(request, doc_id)
    db.delete_document(doc_id)
    audit.audit_event("doc.delete", actor=_principal(request), tool=request.url.path,
                      resource_type="document", resource_id=doc_id, kb_id=doc.get("kb_id"),
                      params={"trigger": "manual", "filename": doc.get("filename") or ""})
    return {"ok": True}


@app.post("/api/documents/{doc_id}/reprocess")
async def reprocess_doc(doc_id: int, request: Request):

    doc = _doc_for_write(request, doc_id)
    path = db.resolve_document_path(doc)
    if not path.exists():
        if (doc.get("source_path") or "").strip():
            raise HTTPException(400, "原文件已不在文件夹原位，请重新扫描或检查该目录")
        raise HTTPException(400, "原始文件已丢失，请重新上传")
    db.reset_document_for_reprocess(doc_id)
    job_id = jobs.enqueue("reprocess", doc_id=doc_id, kb_id=doc.get("kb_id"),
                          payload={"trigger": "manual_reprocess"}, actor=_principal(request))
    audit.audit_event("doc.reprocess", actor=_principal(request), tool=request.url.path,
                      resource_type="document", resource_id=doc_id, kb_id=doc.get("kb_id"),
                      params={"job_id": job_id, "trigger": "manual"})
    return {"ok": True, "job_id": job_id}


@app.post("/api/documents/{doc_id}/graph")
async def rebuild_graph(doc_id: int, request: Request):
    doc = _doc_for_write(request, doc_id)
    if doc["status"] != "done":
        raise HTTPException(400, "文档尚未处理完成，无法构建图谱")
    db.update_document(doc_id, status="processing", stage="构建知识图谱", error="")
    job_id = jobs.enqueue("graph", doc_id=doc_id, kb_id=doc.get("kb_id"),
                          payload={"trigger": "manual_graph"}, actor=_principal(request))
    audit.audit_event("doc.graph_rebuild", actor=_principal(request), tool=request.url.path,
                      resource_type="document", resource_id=doc_id, kb_id=doc.get("kb_id"),
                      params={"job_id": job_id, "trigger": "manual"})
    return {"ok": True, "job_id": job_id}


async def _job_ingest(job: dict) -> dict:
    doc_id = job.get("doc_id")
    if doc_id is None:
        return {"skipped": True}
    await _process_one(doc_id)
    kb_id = (db.get_document(doc_id) or {}).get("kb_id")
    batch_id = job.get("batch_id") or ""
    if batch_id:
        remaining = db.get_conn().execute(
            "SELECT COUNT(*) c FROM ingestion_jobs WHERE batch_id=? AND kb_id IS ? "
            "AND status IN ('pending','running') AND id!=?",
            (batch_id, kb_id, job["id"]),
        ).fetchone()["c"]
        if remaining:
            return {"doc_id": doc_id, "finalized": False}
    await _finalize_kb_notes(kb_id)
    return {"doc_id": doc_id, "finalized": True}


async def _job_graph(job: dict) -> dict:
    doc_id = job.get("doc_id")
    if doc_id is None:
        return {"skipped": True}
    count = await graph.build_graph_for_doc(doc_id, force=True)
    await _post_graph_tasks(doc_id, kb_finalize=False)
    db.update_document(doc_id, status="done", stage="", error="", triple_count=count)
    await _finalize_kb_notes((db.get_document(doc_id) or {}).get("kb_id"))
    return {"doc_id": doc_id, "triples": count}


def _job_relink(job: dict) -> dict:
    payload = json.loads(job.get("payload") or "{}")
    targets = payload.get("kb_ids") if "kb_ids" in payload else [payload.get("kb_id")]
    total = {"backfilled": 0, "resolved": 0, "edges": 0}
    for kid in targets:
        total["backfilled"] += notes.backfill_notes(kid)
        total["resolved"] += db.resolve_note_links(kid)
        total["edges"] += notes.link_notes(kid)
    return total


async def _job_reembed(job: dict) -> dict:
    import numpy as np
    from . import providers

    doc_id = job.get("doc_id")
    payload = json.loads(job.get("payload") or "{}")
    tag = str(payload.get("embed_tag") or "").strip()
    if not tag:
        raise ValueError("reembed 任务缺少 embed_tag")
    rows = db.get_conn().execute(
        "SELECT id, text FROM chunks WHERE doc_id=? ORDER BY chunk_index", (doc_id,)
    ).fetchall()
    if not rows:
        return {"chunks": 0, "embed_tag": tag}
    vectors = await providers.embed_texts([r["text"] or "" for r in rows])
    if len(vectors) != len(rows):
        raise RuntimeError("reembed 返回的向量数量与分块数不一致")
    with db.write_lock:
        conn = db.get_conn()
        conn.executemany(
            "UPDATE chunks SET vector=?, embed_tag=? WHERE id=?",
            [(np.asarray(v, dtype=np.float32).tobytes(), tag, r["id"])
             for r, v in zip(rows, vectors)],
        )
        conn.execute("UPDATE documents SET embed_tag=? WHERE id=?", (tag, doc_id))
        conn.commit()
    db.invalidate_search_cache()
    return {"chunks": len(rows), "embed_tag": tag}


def _register_job_handlers():
    jobs.register_handler("ingest", _job_ingest)
    jobs.register_handler("reprocess", _job_ingest)
    jobs.register_handler("graph", _job_graph)
    jobs.register_handler("relink", _job_relink)
    jobs.register_handler("reembed", _job_reembed)


_register_job_handlers()

@app.get("/api/graph")
def get_graph(limit: int = 300, q: str = "", kb_id: int | None = None, request: Request = None):
    return db.graph_data(limit=limit, query=q.strip() or None, scope=_kb_scope(request, kb_id))


@app.get("/api/graph/stats")
def graph_stats_api(kb_id: int | None = None, request: Request = None):
    s = _kb_scope(request, kb_id)
    out = db.graph_stats(scope=s)
    if _principal(request).auth_mode == "team":
        out.update(db.note_link_stats(scope=s))
    else:
        out.update(db.note_link_stats(kb_id))
    return out


@app.get("/api/graph/read")
async def graph_read_api(q: str = "", kb_id: int | None = None, hops: int = 2, request: Request = None):

    from . import graph_context
    try:
        g = await graph_context.read_graph(
            q.strip(), hops=max(1, min(hops, 3)), scope=_kb_scope(request, kb_id)
        )
    except ProviderError as e:
        raise HTTPException(502, f"实体链接失败：{e}")
    return {
        "narrative": g["narrative"],
        "entities": g["entities"],
        "paths": g["paths"],
        "communities": g["communities"],
        "triples": g["triples"][:30],
        "stats": g.get("stats") or {"entities": 0, "relations": 0},
    }




@app.get("/api/notes")
def list_notes(kb_id: int | None = None, request: Request = None):
    s = _kb_scope(request, kb_id)
    return {
        "notes": db.notes_in_kb(scope=s),
        "stats": db.note_link_stats(scope=s),
        "unresolved": db.unresolved_links(scope=s, limit=20),
    }


@app.get("/api/notes/{doc_id}/backlinks")
def note_backlinks_api(doc_id: int, request: Request):
    s = _scope(request)
    meta = db.get_note_meta(doc_id)
    if not meta or not db.doc_visible(doc_id, s):
        raise HTTPException(404, "文档不存在或无权访问")
    if not meta.get("title"):
        raise HTTPException(400, "该文档不是 Markdown 笔记，没有双链信息")
    return {
        "meta": meta,
        "backlinks": db.note_backlinks(doc_id, limit=50, scope=s),
        "outlinks": db.note_outlinks(doc_id, limit=100, scope=s),
    }


class RelinkIn(BaseModel):
    kb_id: int | None = None


@app.post("/api/notes/relink")
def relink_notes(body: RelinkIn, request: Request):
    p = _principal(request)
    if body.kb_id is not None:
        _write_kb(request, body.kb_id)
        targets = [body.kb_id]
    elif p.auth_mode == "team":
        targets = [kid for kid in sorted(_scope(request).kb_ids)
                   if authz.can_write_kb(p, kid)]
    else:
        targets = [None]
    job_ids = [
        jobs.enqueue("relink", kb_id=kid, payload={"kb_ids": [kid]},
                     actor=p, replace_pending=False)
        for kid in targets
    ]
    if jobs.inline_mode():
        jobs.drain()
        total = {"backfilled": 0, "resolved": 0, "edges": 0}
        for jid in job_ids:
            res = jobs.last_result(jid) or {}
            for k in total:
                total[k] += int(res.get(k) or 0)
        return {"ok": True, **total, "stats": db.note_link_stats(body.kb_id)}
    return {"ok": True, "job_ids": job_ids, "stats": db.note_link_stats(body.kb_id)}


@app.get("/api/graph/entity/{entity_id}")
def entity_api(entity_id: int, kb_id: int | None = None, request: Request = None):
    d = db.entity_detail(entity_id, scope=_kb_scope(request, kb_id))
    if not d:
        raise HTTPException(404, "实体不存在或无权访问")
    return d




class ChatIn(BaseModel):
    chat_id: int | None = None


    query: str = Field(..., min_length=1, max_length=8000)
    mode: str | None = None
    kb_id: int | None = None
    web: bool | None = False

    reasoning: str | None = None


def _prepare_chat_sync(body: ChatIn, p: authz.Principal, scope: authz.AccessScope):

    query = body.query.strip()
    kb_id = body.kb_id
    if body.chat_id:
        chat_row = db.get_chat(body.chat_id)
        if not chat_row:
            body.chat_id = None
        else:
            if p.auth_mode == "team" and not p.is_admin and chat_row.get("user_id") != p.user_id:
                raise HTTPException(404, "会话不存在或无权访问")
            if chat_row.get("kb_id") is not None and not authz.can_read_kb(scope, chat_row["kb_id"]):
                raise HTTPException(404, "会话不存在或无权访问")
            kb_id = chat_row.get("kb_id") or kb_id
    if kb_id is not None and not authz.can_read_kb(scope, kb_id):
        raise HTTPException(404, "知识库不存在或无权访问")
    if kb_id is None:
        ids = sorted(scope.kb_ids)
        kb_id = ids[0] if ids else None
    if not body.chat_id:
        body.chat_id = db.create_chat(query[:24], kb_id=kb_id,
                                      user_id=p.user_id if p.auth_mode == "team" else None)
    history = db.get_messages(body.chat_id)
    db.add_message(body.chat_id, "user", query)
    return kb_id, history


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request = None):
    query = body.query.strip()
    if not query:
        raise HTTPException(400, "问题不能为空")
    p = _principal(request)
    scope = _kb_scope(request, body.kb_id)
    kb_id, history = await asyncio.to_thread(_prepare_chat_sync, body, p, scope)
    scope = authz.narrow_scope(scope, kb_id)


    queue: asyncio.Queue = asyncio.Queue()
    _DONE = object()

    async def produce():
        from . import citations
        answer_parts, refs, stats, msg_id, citation_report = [], [], None, None, None
        try:
            async for ev in rag.answer_stream_events(
                query, history, mode_override=body.mode, scope=scope, web=bool(body.web),
                reasoning=(body.reasoning or None),
            ):
                await queue.put(ev)
                if ev["event"] == "meta":
                    refs = ev["data"].get("refs", [])
                elif ev["event"] == "stats":
                    stats = ev["data"]
                elif ev["event"] == "delta":
                    answer_parts.append(ev["data"]["text"])
                elif ev["event"] == "replace":
                    answer_parts = [ev["data"]["text"]]
                elif ev["event"] == "citation_report":
                    citation_report = ev["data"]
        except Exception as e:
            await queue.put({"event": "error", "data": {"message": str(e)[:300]}})
        finally:

            try:
                text = "".join(answer_parts)
                if text.strip():
                    msg_id = db.add_message(body.chat_id, "assistant", text, refs, stats=stats)
                    if citation_report is not None:
                        citations.store_verification(msg_id, citation_report)
                        if citation_report.get("replaced"):
                            audit.audit_event(
                                "citation.replace", actor=p, resource_type="message",
                                resource_id=msg_id, kb_id=kb_id,
                                params={
                                    "mode": citation_report.get("mode"),
                                    "invalid_refs": len(citation_report.get("invalid_refs") or []),
                                    "uncited": len(citation_report.get("uncited_sentences") or []),
                                    "unsupported": len(citation_report.get("unsupported") or []),
                                },
                            )
                else:
                    msg_id = db.add_message(
                        body.chat_id, "assistant",
                        "（本轮回答未完成：模型未返回内容或生成被中断，请重新提问）", [],
                    )
            except Exception:
                pass
            audit.audit_event(
                "chat.ask", actor=p, tool=request.url.path if request else "/api/chat",
                resource_type="chat", resource_id=body.chat_id, kb_id=kb_id,
                params={
                    "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest()[:16],
                    "query_chars": len(query),
                    "mode": body.mode or (config.get_settings().get("retrieval") or {}).get("mode", "hybrid"),
                    "refs": len(refs),
                    "web": bool(body.web),
                    "message_id": msg_id,
                    "verification": (
                        {"mode": citation_report.get("mode"),
                         "passed": citation_report.get("passed"),
                         "replaced": bool(citation_report.get("replaced"))}
                        if citation_report else None
                    ),
                },
            )
            await queue.put({"event": "end", "data": {
                "chat_id": body.chat_id, "message_id": msg_id, "kb_id": kb_id}})
            await queue.put(_DONE)

    task = asyncio.create_task(produce())
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    async def gen():


        yield f"event: chat\ndata: {json.dumps({'chat_id': body.chat_id, 'kb_id': kb_id}, ensure_ascii=False)}\n\n"
        while True:
            ev = await queue.get()
            if ev is _DONE:
                break
            yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"



    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                                      "X-Chat-Id": str(body.chat_id)})


@app.get("/api/chats")
def chats(request: Request, all: bool = False):
    p = _principal(request)
    include_all = bool(all and p.is_admin)
    return db.list_chats(
        user_id=p.user_id if p.auth_mode == "team" else None,
        scope=_scope(request) if p.auth_mode == "team" else None,
        include_all=include_all,
    )


class FeedbackIn(BaseModel):
    message_id: int
    vote: int


@app.post("/api/feedback")
async def feedback(body: FeedbackIn, request: Request):

    def _sync():
        msg = db.get_message(body.message_id)
        if not msg or msg["role"] != "assistant":
            raise HTTPException(400, "消息不存在或不是助手回答")
        _chat_accessible(request, msg["chat_id"])
        query = db.prev_user_query(msg["chat_id"], body.message_id)
        vote = 1 if body.vote >= 0 else -1
        items = [
            (msg["chat_id"], body.message_id, r["chunk_id"], query, vote)
            for r in msg["refs"]
            if isinstance(r, dict) and r.get("chunk_id")
        ]
        return db.add_feedback_bulk(items)

    recorded = await asyncio.to_thread(_sync)
    return {"ok": True, "recorded": recorded}


@app.get("/api/chats/{chat_id}/messages")
def chat_messages(chat_id: int, request: Request):
    _chat_accessible(request, chat_id)
    from . import citations
    msgs = db.get_messages(chat_id)
    for m in msgs:
        if m.get("role") == "assistant" and m.get("id"):
            v = citations.verification_for_message(m["id"])
            if v is not None:
                m["verification"] = v
    return msgs


@app.delete("/api/chats/{chat_id}")
def del_chat(chat_id: int, request: Request):
    _chat_accessible(request, chat_id)
    db.delete_chat(chat_id)
    return {"ok": True}




class RetrieveIn(BaseModel):
    query: str = Field(..., min_length=1, max_length=8000)
    mode: str | None = None
    kb_id: int | None = None
    web: bool = False


@app.post("/api/retrieve-preview")
async def retrieve_preview(body: RetrieveIn, request: Request):
    scope = _kb_scope(request, body.kb_id)
    try:
        chunks, gctx, _aux, web_ctx = await rag.retrieve(
            body.query, mode_override=body.mode, scope=scope,
            web=bool(body.web)
        )
    except policy.EgressBlocked as e:
        return JSONResponse({"error": str(e)}, status_code=403)
    except ProviderError as e:
        audit.audit_event("retrieve.preview", actor=_principal(request), tool=request.url.path,
                          decision="deny", result="error", error=str(e)[:500],
                          params={"query_sha256": hashlib.sha256(
                              (body.query or "").encode("utf-8")).hexdigest()[:16],
                                  "mode": body.mode})
        return JSONResponse({"error": str(e)}, status_code=502)
    audit.audit_event(
        "retrieve.preview", actor=_principal(request), tool=request.url.path,
        resource_type="knowledge_base", resource_id=body.kb_id or "", kb_id=body.kb_id,
        params={"query_sha256": hashlib.sha256((body.query or "").encode("utf-8")).hexdigest()[:16],
                "query_chars": len(body.query or ""), "mode": body.mode or "hybrid",
                "chunks": len(chunks), "web": bool(body.web)},
    )
    return {
        "chunks": [
            {
                "n": i,
                "doc": (c.get("title") or c.get("url") or "网页")
                       if c.get("source") == "web" else _doc_name(c["doc_id"], scope=_scope(request)),
                "score": round(float(c.get("score", 0)), 4),
                "text": c["text"][:600],
                "url": c.get("url"),
                "source": c.get("source"),
            }
            for i, c in enumerate(chunks, 1)
        ],
        "graph_entities": gctx.get("entities", []),
        "graph_triples": gctx.get("triples", [])[:30],
        "graph_narrative": (gctx.get("narrative") or "")[:2000],
        "graph_paths": [p.get("text") for p in (gctx.get("paths") or [])][:8],
        "notes": (gctx.get("notes") or "")[:1500],
        "web": web_ctx,
    }


class EvalRunIn(BaseModel):
    dataset: str | None = None
    kb_id: int | None = None
    mode: str | None = None
    limit: int | None = None
    no_generate: bool = True
    snapshot_id: int | None = None


class PromptDraftIn(BaseModel):
    content: str


@app.get("/api/evals")
def list_evals(request: Request, limit: int = 50):
    authz.require_admin(_principal(request))
    rows = db.get_conn().execute(
        "SELECT id,git_sha,index_version,prompt_hash,model_sig,kb_id,dataset,metrics,"
        "gate_passed,gate_detail,config_snapshot_id,created_at FROM eval_runs "
        "ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),),
    ).fetchall()
    return [{**dict(r), "metrics": json.loads(r["metrics"] or "{}"),
             "gate_detail": json.loads(r["gate_detail"] or "{}")} for r in rows]


@app.get("/api/evals/{run_id}")
def get_eval(run_id: int, request: Request):
    authz.require_admin(_principal(request))
    row = db.get_conn().execute("SELECT * FROM eval_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "评测记录不存在")
    d = dict(row)
    d["metrics"] = json.loads(d.get("metrics") or "{}")
    d["gate_detail"] = json.loads(d.get("gate_detail") or "{}")
    return d


@app.post("/api/evals/run")
async def run_eval_api(body: EvalRunIn, request: Request):
    authz.require_admin(_principal(request))
    from evals import gate, run_eval
    kwargs = {
        "kb": body.kb_id, "mode": body.mode, "limit": body.limit,
        "no_generate": body.no_generate, "snapshot_id": body.snapshot_id,
    }
    if body.dataset:
        dataset = Path(body.dataset).resolve()
        evals_root = (Path(__file__).resolve().parent.parent / "evals").resolve()
        if evals_root not in dataset.parents and dataset != evals_root:
            raise HTTPException(400, "数据集必须位于 backend/evals 目录内")
        kwargs["dataset"] = dataset
    try:
        kwargs.setdefault("dataset", config_snapshots.golden_dataset_path())
        report = await asyncio.to_thread(run_eval.run_suite, **kwargs)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))
    gate_result = None
    if body.snapshot_id is not None:
        passed, failures = gate.gate_run(report["run_id"])
        gate_result = {"passed": passed, "failures": failures}
    return {
        "ok": True, "run_id": report["run_id"], "metrics": report["metrics"],
        "report_path": report["report_path"], "gate": gate_result,
    }


@app.get("/api/config/snapshots")
def list_snapshots(request: Request, limit: int = 50):
    authz.require_admin(_principal(request))
    rows = db.get_conn().execute(
        "SELECT id,section,before_json,after_json,status,eval_run_id,changed_by,created_at,resolved_at "
        "FROM config_snapshots ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),),
    ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/prompts")
def list_prompts(request: Request):
    authz.require_admin(_principal(request))
    from . import prompts
    rows = db.get_conn().execute(
        "SELECT id,name,version,sha256,status,created_at,activated_at "
        "FROM prompt_versions ORDER BY name,version DESC"
    ).fetchall()
    return {"versions": [dict(r) for r in rows], "active_hash": prompts.prompt_hash_all()}


@app.post("/api/prompts/{name}/versions")
def create_prompt_version(name: str, body: PromptDraftIn, request: Request):
    p = _principal(request)
    authz.require_admin(p)
    from . import prompts
    try:
        ver = prompts.create_draft(name, body.content, p.user_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": ver["id"], "version": ver["version"], "sha256": ver["sha256"]}


class PromptRollbackIn(BaseModel):
    version: int | None = None


@app.post("/api/prompts/{name}/rollback")
def rollback_prompt(name: str, body: PromptRollbackIn | None = None, request: Request = None):
    p = _principal(request)
    authz.require_admin(p)
    from . import prompts
    try:
        ver = prompts.rollback(name, version=(body.version if body else None), actor=p)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": ver["id"], "version": ver["version"], "sha256": ver["sha256"]}


@app.post("/api/config/snapshots/{snapshot_id}/rollback")
def rollback_config(snapshot_id: int, request: Request):
    p = _principal(request)
    authz.require_admin(p)
    try:
        snap = config_snapshots.rollback(snapshot_id, actor=p)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": snap["id"], "status": snap["status"],
            "active_embed_tag": config.active_embed_tag(config.get_settings())}


@app.post("/api/index/embedding/rollback")
def rollback_embedding(request: Request):
    p = _principal(request)
    authz.require_admin(p)
    return {"ok": True, **config_snapshots.abort_embedding_transition(actor=p)}


def _doc_name(doc_id: int, scope=None) -> str:

    if not doc_id:
        return "图谱洞察"
    d = db.get_document(doc_id, scope=scope)
    return d["filename"] if d else f"文档#{doc_id}"


app.mount("/static", StaticFiles(directory=str(FRONTEND / "static")), name="static")
