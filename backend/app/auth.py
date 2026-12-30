"""身份双模式（single/team）：scrypt 口令、数据库会话、API Token、一次性 setup token。

只使用标准库与既有 SQLite；凭据在库中仅保存哈希，明文仅在创建时返回一次。
参见 docs/decisions/0001-identity-acl-model.md。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from . import db, authz, audit

SESSION_COOKIE = "rgq_session"
SESSION_TTL = 7 * 86400
SETUP_TTL = 30 * 60
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DKLEN = 16384, 8, 1, 32
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,40}$")
_TOKEN_RE = re.compile(r"^rgq_(\d+)_([A-Za-z0-9_-]{16,128})$")


class InsecureListenError(RuntimeError):
    """非回环监听且仍为 single 模式时的启动拒绝。"""


def auth_mode() -> str:
    env = (os.environ.get("RAG_AUTH_MODE") or "").strip().lower()
    if env in ("single", "team"):
        return env
    mode = str(db.get_setting("auth.mode", "single") or "single").lower()
    return mode if mode in ("single", "team") else "single"


def set_auth_mode(mode: str, *, actor=None) -> str:
    mode = str(mode or "").strip().lower()
    if mode not in ("single", "team"):
        raise ValueError("auth.mode 只能是 single 或 team")
    db.set_setting("auth.mode", mode)
    audit.audit_event("auth.mode.update", actor=actor, params={"mode": mode})
    if mode == "team":
        setup = ensure_setup_token()
        if setup:
            print(f"\n[team 模式] 一次性初始化令牌（30 分钟有效）：{setup}\n", flush=True)
    return mode


def is_loopback_host(host: str) -> bool:
    return str(host or "").strip().lower().strip("[]") in ("127.0.0.1", "localhost", "::1")


def check_listen_guard(host: str) -> None:
    """非回环监听 + single 模式默认拒绝启动。"""
    if is_loopback_host(host):
        return
    if auth_mode() == "single" and os.environ.get("RAG_ALLOW_INSECURE") != "1":
        raise InsecureListenError(
            f"拒绝以 single（免登录）模式监听 {host}：当前模式任何可访问本机的客户端都拥有管理员权限。\n"
            "请先将 auth.mode 切换为 team 并初始化管理员，或仅在隔离测试环境设置 RAG_ALLOW_INSECURE=1。"
        )


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(
        str(password).encode("utf-8"), salt=salt,
        n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN,
    )
    return "scrypt${}${}${}${}${}".format(
        SCRYPT_N, SCRYPT_R, SCRYPT_P,
        base64.b64encode(salt).decode("ascii"), base64.b64encode(dk).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        parts = str(stored or "").split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        if n <= 0 or r <= 0 or p <= 0 or n > 1 << 20:
            return False
        salt = base64.b64decode(parts[4], validate=True)
        expected = base64.b64decode(parts[5], validate=True)
        dk = hashlib.scrypt(
            str(password).encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected),
        )
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def _sha256(raw: str) -> str:
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def user_count() -> int:
    return int(db.get_conn().execute("SELECT COUNT(*) FROM users").fetchone()[0])


def get_user(user_id: int):
    row = db.get_conn().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_user_by_username(username: str):
    row = db.get_conn().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return dict(row) if row else None


def validate_password(password: str) -> str:
    pw = str(password or "")
    if len(pw) < 8 or len(pw) > 256:
        raise ValueError("密码长度须为 8–256 个字符")
    return pw


def create_user(username: str, password: str, *, role: str = "viewer", clearance: int = 0,
                display_name: str = "", actor=None) -> dict:
    name = str(username or "").strip()
    if not _USERNAME_RE.fullmatch(name):
        raise ValueError("用户名须为 2–40 位字母、数字、下划线、点或短横线")
    pw = validate_password(password)
    if role not in ("admin", "editor", "viewer"):
        raise ValueError("role 只能是 admin/editor/viewer")
    clearance = int(clearance)
    if clearance < 0 or clearance > 3:
        raise ValueError("clearance 须为 0–3")
    with db.write_lock:
        conn = db.get_conn()
        if conn.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
            raise ValueError("用户名已存在")
        cur = conn.execute(
            "INSERT INTO users(username,display_name,role,clearance,password_hash,disabled,created_at) "
            "VALUES(?,?,?,?,?,0,?)",
            (name, display_name or "", role, clearance, hash_password(pw), time.time()),
        )
        conn.commit()
        uid = cur.lastrowid
    audit.audit_event("user.create", actor=actor, resource_type="user", resource_id=uid,
                      params={"username": name, "role": role, "clearance": clearance})
    return get_user(uid)


def update_user(user_id: int, *, role=None, clearance=None, disabled=None, display_name=None,
                actor=None) -> dict | None:
    user = get_user(user_id)
    if not user:
        return None
    fields, values = [], []
    if role is not None:
        if role not in ("admin", "editor", "viewer"):
            raise ValueError("role 只能是 admin/editor/viewer")
        fields.append("role=?"); values.append(role)
    if clearance is not None:
        c = int(clearance)
        if c < 0 or c > 3:
            raise ValueError("clearance 须为 0–3")
        fields.append("clearance=?"); values.append(c)
    if disabled is not None:
        fields.append("disabled=?"); values.append(1 if disabled else 0)
    if display_name is not None:
        fields.append("display_name=?"); values.append(str(display_name)[:80])
    if fields:
        with db.write_lock:
            db.get_conn().execute(f"UPDATE users SET {','.join(fields)} WHERE id=?", [*values, user_id])
            db.get_conn().commit()
        authz.invalidate_acl()
        audit.audit_event("user.update", actor=actor, resource_type="user", resource_id=user_id,
                          params={"role": role, "clearance": clearance, "disabled": disabled})
        if disabled is not None:
            audit.audit_event("user.disable", actor=actor, resource_type="user",
                              resource_id=user_id, params={"disabled": bool(disabled)})
    return get_user(user_id)


def reset_password(user_id: int, password: str, *, actor=None) -> bool:
    if not get_user(user_id):
        return False
    pw = validate_password(password)
    with db.write_lock:
        db.get_conn().execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(pw), user_id))
        db.get_conn().commit()
    audit.audit_event("user.password_reset", actor=actor, resource_type="user", resource_id=user_id)
    return True


def authenticate(username: str, password: str, *, tool: str = "/api/auth/login") -> dict | None:
    user = get_user_by_username(str(username or "").strip())
    ok = bool(user and not user["disabled"] and verify_password(password, user["password_hash"]))
    audit.audit_event(
        "auth.login", actor=user, decision="allow" if ok else "deny",
        result="ok" if ok else "error",
        error="" if ok else "用户名或密码错误",
        params={"username": str(username or "")[:120]}, tool=tool,
    )
    return user if ok else None


def create_session(user_id: int, ttl: int = SESSION_TTL) -> tuple[str, float]:
    raw = secrets.token_urlsafe(32)
    now = time.time()
    expires = now + ttl
    with db.write_lock:
        db.get_conn().execute(
            "INSERT INTO sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",
            (_sha256(raw), user_id, now, expires),
        )
        db.get_conn().commit()
    return raw, expires


def get_user_by_session(raw_token: str | None) -> dict | None:
    if not raw_token:
        return None
    row = db.get_conn().execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>? AND u.disabled=0",
        (_sha256(raw_token), time.time()),
    ).fetchone()
    return dict(row) if row else None


def revoke_session(raw_token: str | None) -> bool:
    if not raw_token:
        return False
    with db.write_lock:
        cur = db.get_conn().execute(
            "UPDATE sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
            (time.time(), _sha256(raw_token)),
        )
        db.get_conn().commit()
    return cur.rowcount > 0


def ensure_setup_token() -> str | None:
    """team 模式且无用户时生成一次性 setup token（30 分钟）；明文仅返回给启动日志。"""
    if auth_mode() != "team" or user_count() > 0:
        return None
    raw = "rgq_setup_" + secrets.token_urlsafe(24)
    db.set_setting("auth.setup", {
        "token_hash": _sha256(raw), "expires_at": time.time() + SETUP_TTL,
        "created_at": time.time(),
    })
    return raw


def consume_setup_token(raw: str) -> bool:
    if auth_mode() != "team" or user_count() > 0:
        return False
    saved = db.get_setting("auth.setup") or {}
    expected = saved.get("token_hash") or ""
    if not expected or time.time() > float(saved.get("expires_at") or 0):
        return False
    if not hmac.compare_digest(_sha256(str(raw or "")), expected):
        audit.audit_event("auth.setup", decision="deny", result="error",
                          error="setup token 无效或已过期", params={"username": ""})
        return False
    db.set_setting("auth.setup", {})
    return True


def setup_first_admin(setup_token: str, username: str, password: str) -> dict:
    """原子地消费 setup token 并创建首个管理员；存量会话归该管理员。"""
    name = str(username or "").strip()
    if not _USERNAME_RE.fullmatch(name):
        raise ValueError("用户名须为 2–40 位字母、数字、下划线、点或短横线")
    pw = validate_password(password)
    with db.write_lock:
        if not consume_setup_token(setup_token):
            raise PermissionError("初始化令牌无效、已过期或管理员已存在")
        admin = create_user(name, pw, role="admin", clearance=3, actor=None)
        conn = db.get_conn()
        conn.execute("UPDATE chats SET user_id=? WHERE user_id IS NULL", (admin["id"],))
        conn.commit()
    audit.audit_event("auth.setup", actor=admin, resource_type="user", resource_id=admin["id"],
                      params={"username": admin["username"], "role": "admin"})
    return admin


def validate_scopes(scopes: dict, creator: authz.Principal) -> dict:
    """校验并规范化 token scopes：kb_ids 必填，空数组表示无库可读。"""
    if not isinstance(scopes, dict):
        raise ValueError("scopes 必须是 JSON 对象")
    raw_kb = scopes.get("kb_ids")
    if raw_kb is None:
        raise ValueError("scopes.kb_ids 必填：显式库 id 数组、[\"*\"] 或 []")
    if raw_kb == ["*"] or raw_kb == "*":
        kb_ids = sorted(int(x) for x in authz.scope_for(creator).kb_ids)
    elif isinstance(raw_kb, list):
        kb_ids = []
        for x in raw_kb:
            if isinstance(x, bool):
                raise ValueError("scopes.kb_ids 不能包含布尔值")
            try:
                v = int(x)
            except (TypeError, ValueError):
                raise ValueError("scopes.kb_ids 必须是整数数组或 [\"*\"]")
            if v <= 0:
                raise ValueError("scopes.kb_ids 须为正整数")
            if v not in kb_ids:
                kb_ids.append(v)
    else:
        raise ValueError("scopes.kb_ids 必须是数组或 [\"*\"]")
    tools = scopes.get("tools", ["*"])
    if tools != ["*"] and tools != "*":
        if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
            raise ValueError("scopes.tools 必须是 [\"*\"] 或字符串数组")
        tools = list(dict.fromkeys(tools))
    else:
        tools = ["*"]
    return {
        "kb_ids": kb_ids,
        "tools": tools,
        "write": bool(scopes.get("write", False)),
    }


def issue_api_token(user_id: int, *, label: str = "", scopes: dict,
                    expires_at: float | None = None, actor=None) -> tuple[str, dict]:
    """签发 API Token；库内仅存 sha256(secret)，明文返回一次。"""
    user = get_user(user_id)
    if not user or user["disabled"]:
        raise ValueError("用户不存在或已禁用")
    creator = authz.Principal.from_user_row(user)
    clean = validate_scopes(scopes, creator)
    secret = secrets.token_urlsafe(32)
    now = time.time()
    with db.write_lock:
        conn = db.get_conn()
        cur = conn.execute(
            "INSERT INTO api_tokens(user_id,label,token_hash,token_prefix,scopes,"
            "expires_at,created_at) VALUES(?,?,?,?,?,?,?)",
            (user_id, str(label or "")[:80], _sha256(secret), "",
             json.dumps(clean, ensure_ascii=False), expires_at, now),
        )
        conn.commit()
        tid = cur.lastrowid
        raw = f"rgq_{tid}_{secret}"
        conn.execute("UPDATE api_tokens SET token_prefix=? WHERE id=?", (f"rgq_{tid}_", tid))
        conn.commit()
    audit.audit_event("token.create", actor=actor, resource_type="api_token", resource_id=tid,
                      params={"label": label, "scopes": clean, "expires_at": expires_at})
    return raw, get_api_token(tid)


def get_api_token(token_id: int):
    row = db.get_conn().execute("SELECT * FROM api_tokens WHERE id=?", (token_id,)).fetchone()
    return dict(row) if row else None


def list_api_tokens(user_id: int | None = None):
    if user_id is None:
        rows = db.get_conn().execute("SELECT * FROM api_tokens ORDER BY id DESC").fetchall()
    else:
        rows = db.get_conn().execute(
            "SELECT * FROM api_tokens WHERE user_id=? ORDER BY id DESC", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def revoke_api_token(token_id: int, *, actor=None) -> bool:
    with db.write_lock:
        cur = db.get_conn().execute(
            "UPDATE api_tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
            (time.time(), token_id),
        )
        db.get_conn().commit()
    if cur.rowcount:
        audit.audit_event("token.revoke", actor=actor, resource_type="api_token", resource_id=token_id)
    return cur.rowcount > 0


def resolve_api_token(raw: str | None) -> authz.Principal | None:
    m = _TOKEN_RE.fullmatch(str(raw or "").strip())
    if not m:
        return None
    tid, secret = int(m.group(1)), m.group(2)
    row = get_api_token(tid)
    if not row or row["revoked_at"] is not None:
        return None
    if row["expires_at"] is not None and time.time() > float(row["expires_at"]):
        return None
    if not hmac.compare_digest(_sha256(secret), row["token_hash"]):
        audit.audit_event("auth.token_invalid", decision="deny", result="error",
                          error="API Token 无效", params={"token_id": tid}, tool="bearer")
        return None
    user = get_user(row["user_id"])
    if not user or user["disabled"]:
        return None
    with db.write_lock:
        db.get_conn().execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (time.time(), tid))
        db.get_conn().commit()
    label = row["label"] or f"token:{tid}"
    try:
        scopes = json.loads(row["scopes"] or "{}")
    except Exception:
        scopes = {}
    return authz.Principal.from_user_row(
        user, scopes=scopes, agent_id=label, auth_mode="team",
        delegation_chain=(f"user:{user['username']}", f"token:{label}"),
    )


def principal_from_credentials(*, bearer: str | None = None,
                               cookie: str | None = None) -> authz.Principal | None:
    """统一凭证解析：优先 Bearer API Token，其次会话 Cookie。"""
    if auth_mode() == "single":
        return authz.Principal.single()
    if bearer:
        return resolve_api_token(bearer)
    user = get_user_by_session(cookie)
    if not user:
        return None
    return authz.Principal.from_user_row(user, auth_mode="team")


def principal_from_request(request) -> authz.Principal | None:
    header = request.headers.get("authorization") or ""
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else None
    return principal_from_credentials(
        bearer=bearer, cookie=request.cookies.get(SESSION_COOKIE),
    )
