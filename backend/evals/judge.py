#!/usr/bin/env python3
"""可选 LLM 裁判：引用蕴含与回答忠实度（faithfulness），记录裁判模型与 prompt 版本。

默认不调用外部模型（确定性词法校验优先）；仅在 `citations.judge=llm` 或
`run_eval.py --judge` 时启用。失败一律降级为 None，不影响评测主流程。
"""

from __future__ import annotations

import hashlib

FAITHFULNESS_PROMPT = """你是资料忠实度裁判。判断「回答」中的事实陈述是否被「参考资料」支持。
只输出严格 JSON：{{"score": 0|0.5|1, "reason": "不超过60字的理由"}}。

评分口径：
- 1：所有可核查的事实陈述均有资料依据（含由多条资料直接推出的结论）
- 0.5：部分陈述有依据，或存在解释性说明/范围外推但无明显编造
- 0：包含资料中没有的人名、数字、时间、因果或实体关系等编造内容

参考资料为空时，若回答仅声明资料不足则给 1，若给出具体事实则给 0。

【参考资料】
{refs}

【回答】
{answer}
"""
PROMPT_HASH = hashlib.sha256(FAITHFULNESS_PROMPT.encode("utf-8")).hexdigest()[:16]


def model_signature() -> str:
    from app import config
    llm = (config.get_settings().get("llm") or {})
    return f"{llm.get('provider', '?')}::{llm.get('model', '?')}"


async def judge_faithfulness(answer: str, refs: list[dict]) -> dict | None:
    """返回 {score, model, prompt_hash, reason}；裁判不可用或输出非法时返回 None。"""
    from app.providers import llm_json
    ref_text = "\n\n".join(
        f"[{r.get('n', i + 1)}] {r.get('text') or ''}"
        for i, r in enumerate(refs or [])
    )[:6000]
    try:
        raw = await llm_json(
            [{"role": "user", "content": FAITHFULNESS_PROMPT.format(
                refs=ref_text or "（无参考资料）", answer=(answer or "")[:4000])}],
            max_tokens=160,
        )
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    try:
        score = float(raw.get("score"))
    except (TypeError, ValueError):
        return None
    if score not in (0.0, 0.5, 1.0):
        return None
    return {"score": score, "model": model_signature(), "prompt_hash": PROMPT_HASH,
            "reason": str(raw.get("reason") or "")[:120]}


async def judge_citation(sentence: str, ref_text: str) -> dict | None:
    """复用 app.citations 的引用裁判提示词，返回带版本标记的裁决。"""
    from app import citations
    try:
        res = await citations.llm_judge(sentence, ref_text)
    except Exception:
        return None
    if not res:
        return None
    return {**res, "model": model_signature(), "prompt_hash": citations.JUDGE_PROMPT_HASH}
