"""模型出域分级路由：端点分类、机密库强制本地、联网拦截与供应商政策复核台账。"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from . import audit, authz, config, db

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
SECTIONS = ("llm", "embedding", "rerank", "ocr")
DENY_MESSAGE = "该知识库为机密/绝密级，仅允许本地模型且禁止联网搜索；请切换 Ollama 本地预设"


class EgressBlocked(PermissionError):
    def __init__(self, message: str, *, section: str = "", provider_class: str = ""):
        super().__init__(message)
        self.section = section
        self.provider_class = provider_class


def _local_allowlist(cfg: dict | None = None) -> tuple[set[str], list]:
    sec = (cfg or config.get_settings()).get("security") or {}
    raw = sec.get("local_endpoints") or []
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    hosts, networks = set(), []
    for item in raw:
        v = str(item).strip().lower()
        if not v:
            continue
        try:
            networks.append(ipaddress.ip_network(v, strict=False))
        except ValueError:
            hosts.add(v)
    return hosts, networks


def classify_endpoint(base_url: str, cfg: dict | None = None) -> str:
    """local | cloud：环回与显式白名单为 local；无 base_url（Mock/未配置）不外发，归 local。"""
    raw = str(base_url or "").strip()
    if not raw:
        return "local"
    try:
        parsed = urlparse(raw if "://" in raw else "http://" + raw)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return "cloud"
    if not host:
        return "cloud"
    if host in LOCAL_HOSTS or host.startswith("::"):
        return "local"
    allow_hosts, networks = _local_allowlist(cfg)
    if host in allow_hosts or f"{host}:{parsed.port}" in allow_hosts:
        return "local"
    try:
        ip = ipaddress.ip_address(host)
        if any(ip in net for net in networks):
            return "local"
    except ValueError:
        pass
    return "cloud"


def section_enabled(section: str, cfg: dict) -> bool:
    sec = cfg.get(section) or {}
    if section in ("rerank", "ocr"):
        return bool(sec.get("enabled", False))
    return bool(sec.get("model") or sec.get("base_url"))


def section_class(section: str, cfg: dict | None = None) -> str:
    cfg = cfg or config.get_settings()
    sec = cfg.get(section) or {}
    if section in ("rerank", "ocr") and not sec.get("enabled", False):
        return "local"
    if str(sec.get("provider") or "") == "mock":
        return "local"
    return classify_endpoint(sec.get("base_url") or "", cfg)


def confidential_kb_count() -> int:
    """L2/L3 知识库或含 L2/L3 文档的知识库数量（仅聚合数，不泄露库名）。"""
    conn = db.get_conn()
    a = conn.execute(
        "SELECT COUNT(*) c FROM knowledge_bases WHERE COALESCE(default_sensitivity,1) >= 2"
    ).fetchone()["c"]
    b = conn.execute(
        "SELECT COUNT(DISTINCT kb_id) c FROM documents WHERE sensitivity >= 2 AND kb_id IS NOT NULL"
    ).fetchone()["c"]
    return int(a or 0) + int(b or 0)


def local_ready(cfg: dict | None = None) -> dict:
    """各 section 是否本地且就绪；禁用态视为不外发（ready=True）。"""
    cfg = cfg or config.get_settings()
    out = {}
    for s in SECTIONS:
        sec = cfg.get(s) or {}
        enabled = section_enabled(s, cfg)
        cls = section_class(s, cfg)
        out[s] = {
            "enabled": enabled,
            "class": cls,
            "ready": (not enabled) or cls == "local",
            "host": _host_of(sec.get("base_url") or ""),
            "provider": str(sec.get("provider") or ""),
        }
    out["all_local"] = all(v["ready"] for v in out.values())
    out["confidential_kbs"] = confidential_kb_count()
    return out


def _host_of(base_url: str) -> str:
    raw = str(base_url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw if "://" in raw else "http://" + raw)
        return parsed.hostname or ""
    except ValueError:
        return ""


def max_sensitivity_for_scope(scope=None) -> int:
    """scope 内知识库默认密级与文档密级的最高值；空权限视为 0。"""
    s = authz.resolve_scope(scope)
    if not s.kb_ids:
        return 0
    ids = sorted(int(x) for x in s.kb_ids)
    marks = ",".join("?" * len(ids))
    conn = db.get_conn()
    kb_sens = [int(r[0] or 0) for r in conn.execute(
        f"SELECT COALESCE(default_sensitivity,1) FROM knowledge_bases WHERE id IN ({marks})",
        tuple(ids),
    ).fetchall()]
    cond, params = authz.doc_filter_sql(s, "d")
    doc_sens = conn.execute(
        f"SELECT MAX(d.sensitivity) m FROM documents d WHERE {cond}", tuple(params)
    ).fetchone()["m"]
    return max([0, *kb_sens, int(doc_sens or 0)])


def egress_check(kb_sensitivity: int, *, section: str | None = None,
                 web: bool = False, cfg: dict | None = None, actor=None) -> None:
    """机密/绝密库严禁云端模型与联网搜索；拒绝写 egress.denied 审计。"""
    if int(kb_sensitivity or 0) < 2:
        return
    cfg = cfg or config.get_settings()
    enforce = db.get_setting(
        "security.egress_enforce",
        (cfg.get("security") or {}).get("egress_enforce", True),
    )
    if not bool(enforce):
        audit.audit_event("egress.disabled", decision="allow", result="ok",
                          params={"section": section or "*", "web": bool(web),
                                  "kb_sensitivity": int(kb_sensitivity)})
        return
    blocked_section, cls, msg = "", "", ""
    if web:
        blocked_section, cls, msg = "web", "cloud", DENY_MESSAGE
    else:
        targets = (section,) if section else SECTIONS
        for s in targets:
            if section_enabled(s, cfg) and section_class(s, cfg) == "cloud":
                blocked_section, cls = s, "cloud"
                msg = DENY_MESSAGE
                break
    if not msg:
        return
    audit.audit_event(
        "egress.denied", actor=actor, decision="deny", result="error",
        error=msg, resource_type="knowledge_base",
        params={"section": blocked_section, "provider_class": cls,
                "kb_sensitivity": int(kb_sensitivity),
                "host": _host_of((cfg.get(blocked_section) or {}).get("base_url") or "")},
    )
    raise EgressBlocked(msg, section=blocked_section, provider_class=cls)


def probe_local_endpoint(section: str = "llm", timeout: float = 1.0) -> bool | None:
    """可选入口体检：对本地端点发一次短超时 GET，判断是否可达。"""
    cfg = config.get_settings()
    sec = cfg.get(section) or {}
    if section_class(section, cfg) != "local" or not (sec.get("base_url") or ""):
        return None
    import httpx
    url = str(sec["base_url"]).rstrip("/") + ("/api/tags" if "ollama" in str(sec.get("provider") or "") else "/models")
    try:
        r = httpx.get(url, timeout=timeout)
        return 200 <= r.status_code < 500
    except Exception:
        return False


def provider_acks() -> dict:
    val = db.get_setting("provider_policy_ack", {}) or {}
    return val if isinstance(val, dict) else {}


def unacknowledged_cloud(cfg: dict | None = None) -> list:
    """返回未复核且正在使用的云端 section 名称，供设置页黄色提醒。"""
    cfg = cfg or config.get_settings()
    acks = provider_acks()
    out = []
    for s in SECTIONS:
        if not section_enabled(s, cfg) or section_class(s, cfg) != "cloud":
            continue
        provider = str((cfg.get(s) or {}).get("provider") or "")
        if provider not in acks:
            out.append(s)
    return out


def set_provider_ack(provider: str, *, reviewer, reviewed_at: str, source_url: str,
                     training: str, retention: str, region: str,
                     subprocessors: str, verdict: str) -> dict:
    acks = provider_acks()
    acks[str(provider)] = {
        "reviewer": str(reviewer or ""), "reviewed_at": str(reviewed_at or ""),
        "source_url": str(source_url or ""), "training": str(training or ""),
        "retention": str(retention or ""), "region": str(region or ""),
        "subprocessors": str(subprocessors or ""), "verdict": str(verdict or ""),
    }
    db.set_setting("provider_policy_ack", acks)
    audit.audit_event("provider.ack.update", resource_type="provider_policy",
                      resource_id=str(provider),
                      params={"provider": provider, "reviewer": reviewer,
                              "reviewed_at": reviewed_at, "verdict": verdict})
    return acks[str(provider)]
