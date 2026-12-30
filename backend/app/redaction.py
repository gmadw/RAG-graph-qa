"""去标识化：按知识库策略用稳定占位符替换 PII，不保存反查映射表。

注意：去标识化 ≠ 匿名化（《个人信息保护法》第 4 条）。处理后的文本仍属个人信息，
稠密向量可被部分反演，向量库文件需与源文档同级保护。
"""

from __future__ import annotations

import re

from . import config, db

POLICIES = ("off", "basic", "strict")
_RANK = {"off": 0, "basic": 1, "strict": 2}
_MAX_TEXT = 2 * 1024 * 1024

_LABELS = {
    "email": "邮箱",
    "ipv4": "IPv4",
    "idcard": "身份证",
    "phone": "手机号",
    "bankcard": "银行卡",
}
_BASIC_TYPES = {"email", "ipv4", "phone"}

_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-@])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9.-])"
    r"|(?<!\d)((?:25[0-5]|2[0-4]\d|1\d{2}|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d{2}|[1-9]?\d)){3})(?!\d)"
    r"|(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)"
    r"|(?<!\d)(1[3-9]\d{9})(?!\d)"
    r"|(?<!\d)(\d{16,19})(?!\d)"
)

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"


def valid_idcard(value: str) -> bool:
    s = str(value or "").upper()
    if len(s) != 18 or not s[:17].isdigit() or s[17] not in "0123456789X":
        return False
    total = sum(int(s[i]) * _ID_WEIGHTS[i] for i in range(17))
    return s[17] == _ID_CHECK[total % 11]


def valid_luhn(value: str) -> bool:
    s = str(value or "")
    if not s.isdigit() or not (16 <= len(s) <= 19):
        return False
    total, parity = 0, len(s) % 2
    for i, ch in enumerate(s):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def enabled() -> bool:
    return bool((config.get_settings().get("redaction") or {}).get("enabled", False))


def normalize_policy(value) -> str:
    v = str(value or "off").strip().lower()
    return v if v in POLICIES else "off"


def policy_for_kb(kb_id) -> str:
    """总开关关闭时一律 off；开启后按知识库 redaction_policy 决定。"""
    if not enabled() or kb_id is None:
        return "off"
    kb = db.get_kb(kb_id)
    return normalize_policy((kb or {}).get("redaction_policy"))


def strongest(policies) -> str:
    best = "off"
    for p in policies or []:
        p = normalize_policy(p)
        if _RANK[p] > _RANK[best]:
            best = p
    return best


def redact_text(text: str, policy: str = "strict") -> str:
    """对单段文本做稳定替换；相同 PII 在同一段内复用同一占位符。"""
    policy = normalize_policy(policy)
    if policy == "off" or not text:
        return text or ""
    if len(text) > _MAX_TEXT:
        text = text[:_MAX_TEXT]
    allowed = _BASIC_TYPES if policy == "basic" else set(_LABELS)
    mapping: dict[tuple[str, str], str] = {}
    counters: dict[str, int] = {}

    def repl(match):
        kind, value = None, None
        for idx, name in enumerate(("email", "ipv4", "idcard", "phone", "bankcard"), 1):
            v = match.group(idx)
            if v is None:
                continue
            if name == "idcard":
                if valid_idcard(v):
                    kind, value = "idcard", v
                elif valid_luhn(v):
                    kind, value = "bankcard", v
                else:
                    continue
                break
            if name == "bankcard" and not valid_luhn(v):
                continue
            kind, value = name, v
            break
        if kind is None or kind not in allowed:
            return match.group(0)
        key = (kind, value)
        if key not in mapping:
            counters[kind] = counters.get(kind, 0) + 1
            mapping[key] = f"[{_LABELS[kind]}_{counters[kind]}]"
        return mapping[key]

    return _CANDIDATE_RE.sub(repl, text)


def redact_document(text: str, kb_id) -> str:
    """入库前、embedding 之前调用；按所属知识库策略处理完整正文（含 frontmatter）。"""
    return redact_text(text, policy_for_kb(kb_id))


def redact_for_prompt(text: str, policies=None, *, web: bool = False) -> str:
    """送外部 API 前二次脱敏：取涉及知识库的最严策略；网页结果按 strict 处理。"""
    if not enabled():
        return text or ""
    policy = "strict" if web else strongest(policies)
    return redact_text(text, policy)


def redact_chunks(chunks, policies=None, *, web: bool = False):
    """逐条脱敏检索片段文本；同一片段内占位符序号稳定，且 refs 与 prompt 逐字一致。"""
    if not enabled():
        return chunks
    out = []
    for c in chunks or []:
        c = dict(c)
        is_web = (c.get("source") == "web") or web
        if c.get("text"):
            c["text"] = redact_for_prompt(c["text"], policies, web=is_web)
        out.append(c)
    return out


def redact_graph_ctx(graph_ctx: dict, policies=None) -> dict:
    if not enabled() or not graph_ctx:
        return graph_ctx
    out = dict(graph_ctx)
    for key in ("narrative", "notes"):
        if out.get(key):
            out[key] = redact_for_prompt(out[key], policies)
    if out.get("triples"):
        out["triples"] = [redact_for_prompt(t, policies) if isinstance(t, str) else t
                          for t in out["triples"]]
    if out.get("entities"):
        out["entities"] = [redact_for_prompt(e, policies) if isinstance(e, str) else e
                           for e in out["entities"]]
    if out.get("paths"):
        out["paths"] = [
            {**p, "text": redact_for_prompt(p.get("text"), policies)}
            if isinstance(p, dict) else p for p in out["paths"]
        ]
    return out
