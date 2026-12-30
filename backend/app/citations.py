"""引用校验器：逐句引用、编号有效性、词法支撑度与可选 LLM 裁判。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field

from . import db
from .tokenize import zh_tokens

_CITE_RE = re.compile(r"\[(\d+)\]")
_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")
_HEADING_RE = re.compile(r"^\s*#{1,6}\s")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s\-:|]+\|?\s*$")
_EXEMPT_RE = re.compile(r"解释性说明|通用常识|未使用知识库检索|以上为原文摘录")
_ABSTAIN_RE = re.compile(r"暂无相关信息|知识库中暂无|未找到足够信息|暂无与该问题相关的信息")

LEXICAL_THRESHOLD = 0.20
JUDGE_PROMPT = """你是引用校验裁判。判断「陈述句」是否被「引用片段」支撑。
只输出严格 JSON：{"verdict": "supported|partial|unsupported", "quote": "片段中的支撑原文或空串"}。

【陈述句】
{sentence}

【引用片段】
{ref_text}
"""
JUDGE_PROMPT_HASH = hashlib.sha256(JUDGE_PROMPT.encode("utf-8")).hexdigest()[:16]


@dataclass
class Claim:
    index: int
    sentence: str
    cites: list[int] = field(default_factory=list)
    exempt: bool = False


def split_claims(answer: str) -> list[Claim]:
    """按句末标点/换行分句，跳过标题、代码块与表格分隔行。"""
    claims = []
    in_code = False
    idx = 0
    for raw in _SENT_SPLIT.split(answer or ""):
        s = (raw or "").strip()
        if not s:
            continue
        if s.lstrip().startswith(("```", "~~~")):
            in_code = not in_code
            continue
        if in_code or _HEADING_RE.match(s) or _TABLE_SEP_RE.match(s):
            continue
        idx += 1
        cites = sorted({int(m) for m in _CITE_RE.findall(s)})
        claims.append(Claim(index=idx, sentence=s, cites=cites,
                            exempt=bool(_EXEMPT_RE.search(s))))
    return claims


def lexical_support(sentence: str, ref_text: str) -> float:
    """句侧内容 token 被引用片段覆盖的比例（containment）。"""
    clean = _CITE_RE.sub(" ", sentence or "")
    st = set(zh_tokens(clean))
    rt = set(zh_tokens(ref_text or ""))
    if not st:
        return 0.0
    return len(st & rt) / len(st)


async def llm_judge(sentence: str, ref_text: str):
    """可选 LLM 裁判（本地模型优先），返回 {verdict, quote}。"""
    from .providers import llm_json
    raw = await llm_json(
        [{"role": "user", "content": JUDGE_PROMPT.format(sentence=sentence, ref_text=ref_text[:2000])}],
        max_tokens=200,
    )
    if isinstance(raw, dict) and raw.get("verdict") in ("supported", "partial", "unsupported"):
        return {"verdict": raw["verdict"], "quote": str(raw.get("quote") or "")[:300]}
    return {"verdict": "unsupported", "quote": ""}


async def verify(answer: str, refs: list[dict], *, judge=None,
                 min_lexical_support: float = LEXICAL_THRESHOLD,
                 mode: str = "warn") -> dict:
    by_n = {}
    for r in refs or []:
        if r.get("n") is not None:
            by_n[int(r["n"])] = r
    valid = set(by_n)
    answer_cites = {int(m) for m in _CITE_RE.findall(answer or "")}
    invalid_refs = sorted(answer_cites - valid)

    claims = split_claims(answer)
    factual = [c for c in claims if not c.exempt]
    uncited = [c.sentence for c in factual if not c.cites]
    cited_claims = sum(1 for c in factual if c.cites)
    unsupported = []
    used_judge = False

    for c in claims:
        for n in c.cites:
            if n not in valid:
                continue
            ref = by_n[n]
            support = lexical_support(c.sentence, ref.get("text") or "")
            verdict = None
            quote = ""
            if support < min_lexical_support and judge is not None:
                used_judge = True
                try:
                    res = await judge(c.sentence, ref.get("text") or "")
                except Exception:
                    res = {"verdict": "unsupported", "quote": ""}
                verdict = res.get("verdict")
                quote = res.get("quote", "")
                if verdict == "supported":
                    continue
            elif support >= min_lexical_support:
                continue
            unsupported.append({
                "sentence": c.sentence[:400],
                "n": n,
                "support": round(support, 4),
                "verdict": verdict or ("partial" if support >= min_lexical_support * 0.5 else "unsupported"),
                **({"quote": quote} if quote else {}),
            })

    passed = not invalid_refs and not uncited and not unsupported
    return {
        "passed": passed,
        "mode": mode,
        "total_claims": len(claims),
        "cited_claims": cited_claims,
        "citation_coverage": (cited_claims / len(factual)) if factual else 0.0,
        "invalid_refs": invalid_refs,
        "uncited_sentences": uncited[:20],
        "unsupported": unsupported[:20],
        "abstained": bool(_ABSTAIN_RE.search(answer or "")),
        "verifier": "llm" if used_judge else "lexical",
        "prompt_hash": JUDGE_PROMPT_HASH if used_judge else hashlib.sha256(
            f"lexical:{min_lexical_support}".encode("utf-8")
        ).hexdigest()[:16],
    }


def store_verification(message_id: int, report: dict) -> None:
    with db.write_lock:
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO message_verifications(message_id,passed,mode,report,created_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET "
            "passed=excluded.passed, mode=excluded.mode, report=excluded.report, "
            "created_at=excluded.created_at",
            (message_id, 1 if report.get("passed") else 0,
             report.get("mode", "warn"), json.dumps(report, ensure_ascii=False), time.time()),
        )
        conn.commit()


def verification_for_message(message_id: int) -> dict | None:
    row = db.get_conn().execute(
        "SELECT passed,mode,report FROM message_verifications WHERE message_id=?", (message_id,)
    ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["report"])
    except Exception:
        return None
