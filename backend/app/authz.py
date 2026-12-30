"""Fail-Closed AccessScope：身份 → 可读知识库集合 → SQL 前置过滤条件的唯一收口。

参见 docs/decisions/0002-fail-closed-scope.md。
铁律：空 kb_ids = 空结果；过滤在 LIMIT/Top-K/RRF 之前下推 SQL；无身份即拒绝。
"""

from __future__ import annotations

import contextvars
import hashlib
from dataclasses import dataclass, field

from . import db

# 请求/Agent 调用级不可变作用域；未设置时仅兼容旧内部调用（single 全量）。
_AMBIENT_SCOPE: contextvars.ContextVar["AccessScope | None"] = contextvars.ContextVar(
    "rgq_ambient_scope", default=None
)
_AMBIENT_PRINCIPAL: contextvars.ContextVar["Principal | None"] = contextvars.ContextVar(
    "rgq_ambient_principal", default=None
)


def set_principal(principal: "Principal | None"):
    return _AMBIENT_PRINCIPAL.set(principal)


def reset_principal(token) -> None:
    _AMBIENT_PRINCIPAL.reset(token)


def current_principal() -> "Principal | None":
    return _AMBIENT_PRINCIPAL.get()


def set_scope(scope: "AccessScope | None"):
    return _AMBIENT_SCOPE.set(scope)


def reset_scope(token) -> None:
    _AMBIENT_SCOPE.reset(token)


def current_scope() -> "AccessScope":
    cur = _AMBIENT_SCOPE.get()
    return cur if cur is not None else AccessScope.all()


class AccessDenied(Exception):
    """授权拒绝；由 HTTP/MCP 边界转换为 403/404。"""

    def __init__(self, message: str = "无权访问该资源", status: int = 403):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Principal:
    user_id: int | None
    username: str
    role: str = "viewer"              # admin / editor / viewer
    clearance: int = 0                # 0..3
    agent_id: str = ""                # MCP token 名称；人类会话为空
    scopes: dict = field(default_factory=dict)
    auth_mode: str = "single"
    delegation_chain: tuple = ()

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @classmethod
    def single(cls) -> "Principal":
        return cls(
            user_id=None, username="local-admin", role="admin",
            clearance=3, auth_mode="single", delegation_chain=("local-admin",),
        )

    @classmethod
    def from_user_row(cls, row, *, scopes=None, agent_id="", auth_mode="team",
                      delegation_chain=None) -> "Principal":
        uid = row["id"] if not isinstance(row, dict) else row.get("id")
        username = row["username"] if not isinstance(row, dict) else row.get("username")
        chain = delegation_chain or (f"user:{username}",)
        return cls(
            user_id=uid,
            username=username,
            role=row["role"] if not isinstance(row, dict) else row.get("role", "viewer"),
            clearance=int(row["clearance"] if not isinstance(row, dict) else row.get("clearance", 0)),
            agent_id=agent_id or "",
            scopes=dict(scopes or {}),
            auth_mode=auth_mode,
            delegation_chain=tuple(chain),
        )


@dataclass(frozen=True)
class AccessScope:
    kb_ids: frozenset[int]
    clearance: int
    is_admin: bool
    acl_epoch: int = 0

    @property
    def signature(self) -> str:
        raw = (
            "|".join(str(x) for x in sorted(self.kb_ids))
            + f"|{self.clearance}|{int(self.is_admin)}|{self.acl_epoch}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def all(cls) -> "AccessScope":
        """single 模式 / 内部兼容入口：当前全部知识库，最高密级。"""
        return cls(
            kb_ids=frozenset(_all_kb_ids()),
            clearance=3,
            is_admin=True,
            acl_epoch=current_acl_epoch(),
        )

    @classmethod
    def empty(cls) -> "AccessScope":
        return cls(kb_ids=frozenset(), clearance=0, is_admin=False,
                   acl_epoch=current_acl_epoch())


def resolve_scope(scope: "AccessScope | None") -> "AccessScope":
    """None 取当前请求/Agent 的 ambient scope（未设置时兼容 single 全量）；显式空 scope 绝不回退。"""
    return current_scope() if scope is None else scope


def narrow_scope(scope: "AccessScope | None", kb_id) -> "AccessScope":
    """在既有 scope 内收窄到单个知识库；kb_id 不在可读集合时返回空集（fail closed）。"""
    s = resolve_scope(scope)
    if kb_id is None:
        return s
    try:
        kid = int(kb_id)
    except (TypeError, ValueError):
        return AccessScope(frozenset(), s.clearance, s.is_admin, s.acl_epoch)
    if kid not in s.kb_ids:
        return AccessScope(frozenset(), s.clearance, s.is_admin, s.acl_epoch)
    return AccessScope(frozenset({kid}), s.clearance, s.is_admin, s.acl_epoch)


def current_acl_epoch() -> int:
    try:
        return int(db.get_setting("security.acl_epoch", 0) or 0)
    except (TypeError, ValueError):
        return 0


def invalidate_acl() -> int:
    """ACL/密级/角色/库归属变更后调用：递增代次并失效检索缓存。"""
    epoch = current_acl_epoch() + 1
    db.set_setting("security.acl_epoch", epoch)
    db.invalidate_search_cache()
    return epoch


def _all_kb_ids() -> list[int]:
    rows = db.get_conn().execute("SELECT id FROM knowledge_bases").fetchall()
    return [int(r["id"]) for r in rows]


def _token_kb_restriction(principal: Principal) -> frozenset[int] | None:
    """返回 API Token 的库白名单收紧；None 表示不额外收紧，空集表示无库可读。"""
    scopes = principal.scopes or {}
    if "kb_ids" not in scopes:
        return None
    raw = scopes.get("kb_ids")
    if raw == ["*"] or raw == "*":
        return None
    if not isinstance(raw, (list, tuple, set)):
        return frozenset()
    out = set()
    for x in raw:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0:
            out.add(v)
    return frozenset(out)


def scope_for(principal: Principal) -> AccessScope:
    """由 Principal 计算不可变 AccessScope；任何歧义一律 fail closed。"""
    if principal is None:
        return AccessScope.empty()
    if principal.auth_mode == "single":
        return AccessScope.all()

    conn = db.get_conn()
    if principal.is_admin:
        allowed = set(_all_kb_ids())
    else:
        rows = conn.execute(
            "SELECT DISTINCT kb_id FROM kb_acl "
            "WHERE permission IN ('read','write','admin') "
            "AND ((principal_type='user' AND principal_id=?) "
            "     OR (principal_type='role' AND principal_id=?))",
            (str(principal.user_id) if principal.user_id is not None else "", principal.role),
        ).fetchall()
        allowed = {int(r["kb_id"]) for r in rows if r["kb_id"] is not None}

    restrict = _token_kb_restriction(principal)
    if restrict is not None:
        allowed &= set(restrict)

    return AccessScope(
        kb_ids=frozenset(allowed),
        clearance=max(0, min(3, int(principal.clearance))),
        is_admin=bool(principal.is_admin),
        acl_epoch=current_acl_epoch(),
    )


def doc_filter_sql(scope: AccessScope, doc_alias: str = "d") -> tuple[str, list]:
    """生成检索前 SQL 过滤片段；空权限返回 1=0，绝不解释为不过滤。"""
    if scope is None or not scope.kb_ids:
        return "1=0", []
    ids = sorted(int(x) for x in scope.kb_ids)
    placeholders = ",".join("?" for _ in ids)
    return f"({doc_alias}.kb_id IN ({placeholders}) AND {doc_alias}.sensitivity <= ?)", [*ids, scope.clearance]


def _legacy_no_provenance(scope) -> bool:
    """仅 single 模式下的无 scope 旧调用兼容无 doc_id 的历史关系；team 模式一律禁止。"""
    if scope is not None:
        return False
    import os
    if os.environ.get("RAG_AUTH_MODE") == "team":
        return False
    return str(db.get_setting("auth.mode", "single")) != "team"


def relation_join_sql(scope: AccessScope, r_alias: str = "r", d_alias: str = "d") -> tuple[str, str, list]:
    """关系证据过滤：返回 (JOIN 片段, WHERE 条件, 参数)，仅允许来自可见文档的关系。"""
    cond, params = doc_filter_sql(resolve_scope(scope), d_alias)
    if _legacy_no_provenance(scope):
        return (f"LEFT JOIN documents {d_alias} ON {d_alias}.id={r_alias}.doc_id",
                f"({d_alias}.id IS NULL OR {cond})", params)
    return f"JOIN documents {d_alias} ON {d_alias}.id={r_alias}.doc_id", cond, params


def chunk_join_sql(scope: AccessScope, c_alias: str = "c", d_alias: str = "d") -> tuple[str, str, list]:
    """分块证据过滤：返回 (JOIN 片段, WHERE 条件, 参数)，仅允许来自可见文档的分块。"""
    cond, params = doc_filter_sql(resolve_scope(scope), d_alias)
    return f"JOIN documents {d_alias} ON {d_alias}.id={c_alias}.doc_id", cond, params


def can_read_kb(scope: AccessScope, kb_id) -> bool:
    try:
        kid = int(kb_id)
    except (TypeError, ValueError):
        return False
    return bool(scope.kb_ids) and kid in scope.kb_ids


def _acl_permissions(principal: Principal, kb_id: int) -> set[str]:
    rows = db.get_conn().execute(
        "SELECT permission FROM kb_acl WHERE kb_id=? "
        "AND ((principal_type='user' AND principal_id=?) "
        "     OR (principal_type='role' AND principal_id=?))",
        (kb_id, str(principal.user_id) if principal.user_id is not None else "", principal.role),
    ).fetchall()
    return {r["permission"] for r in rows}


def can_write_kb(principal: Principal, kb_id) -> bool:
    if principal is None:
        return False
    if principal.auth_mode == "single" or principal.is_admin:
        return True
    try:
        kid = int(kb_id)
    except (TypeError, ValueError):
        return False
    scopes = principal.scopes or {}
    # API Token 才受 scopes.write / scopes.tools 限制；人类用户由角色 + kb_acl 决定
    is_token = bool(principal.agent_id) or "kb_ids" in scopes
    if is_token:
        tools = scopes.get("tools", ["*"])
        if tools not in (["*"], "*", None) and "write" not in tools:
            return False
        if not scopes.get("write", False):
            return False
    perms = _acl_permissions(principal, kid)
    return bool(perms.intersection({"write", "admin"})) and can_read_kb(scope_for(principal), kid)


def require_admin(principal: Principal) -> None:
    if principal is None or not principal.is_admin:
        raise AccessDenied("需要管理员权限", 403)


def require_kb_read(scope: AccessScope, kb_id) -> None:
    if not can_read_kb(scope, kb_id):
        raise AccessDenied("知识库不存在或无权访问", 404)


def require_kb_write(principal: Principal, kb_id) -> None:
    if not can_write_kb(principal, kb_id):
        raise AccessDenied("无权修改该知识库", 403)
