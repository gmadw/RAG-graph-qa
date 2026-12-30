"""评测指标计算（纯函数，玩具数据可单测）。"""

from __future__ import annotations

import re

_CITE_RE = re.compile(r"\[(\d+)\]")
_STOP = set("的了和与是在有就不都也很要把被让给对从到以并为或如果一个这那是不無无".split())


def recall_at_k(ranked_ids, gold_ids, k: int = 6) -> float:
    gold = {int(x) for x in (gold_ids or []) if x is not None}
    if not gold:
        return 0.0
    top = [int(x) for x in (ranked_ids or [])[:k] if x is not None]
    return 1.0 if gold.intersection(top) else 0.0


def doc_recall_at_k(ranked_doc_ids, gold_doc_ids, k: int = 6) -> float:
    return recall_at_k(ranked_doc_ids, gold_doc_ids, k)


def mrr_at_k(ranked_ids, gold_ids, k: int = 10) -> float:
    gold = {int(x) for x in (gold_ids or []) if x is not None}
    if not gold:
        return 0.0
    for rank, cid in enumerate((ranked_ids or [])[:k], 1):
        if cid is not None and int(cid) in gold:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(ranked_ids, gold_ids, k: int = 10) -> float:
    gold = {int(x) for x in (gold_ids or []) if x is not None}
    if not gold:
        return 0.0
    dcg = 0.0
    for rank, cid in enumerate((ranked_ids or [])[:k], 1):
        if cid is not None and int(cid) in gold:
            dcg += 1.0 / __import__("math").log2(rank + 1)
    ideal = sum(1.0 / __import__("math").log2(r + 1) for r in range(1, min(len(gold), k) + 1))
    return dcg / ideal if ideal else 0.0


def percentile(values, p: float) -> float:
    vals = sorted(float(v) for v in (values or []) if v is not None)
    if not vals:
        return 0.0
    idx = (len(vals) - 1) * (p / 100.0)
    lo, hi = int(idx), min(int(idx) + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (idx - lo)


def _terms(text: str) -> set[str]:
    toks = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", (text or "").lower())
    return {t for t in toks if len(t) > 1 or t.isdigit() or "\u4e00" <= t <= "\u9fff"} - _STOP


def citation_support(answer: str, refs: list[dict]) -> tuple[float, float]:
    """返回 (citation_support_rate, citation_coverage) 的词法近似。

    WP3 的严格引用校验器上线后替换为结构化判定；此处仅按句级词法重叠估算，
    所有指标透明可复现、不依赖外部模型。
    """
    sentences = [s.strip() for s in re.split(r"[。！？\n]+", answer or "") if s.strip()]
    if not sentences:
        return 0.0, 0.0
    by_num = {}
    for ref in refs or []:
        n = ref.get("n")
        if n is not None:
            by_num[int(n)] = str(ref.get("text") or "")
    cited_sentences = 0
    supported = 0
    total_citations = 0
    for sent in sentences:
        nums = [int(m) for m in _CITE_RE.findall(sent)]
        if not nums:
            continue
        cited_sentences += 1
        sentence_terms = _terms(sent)
        for n in nums:
            total_citations += 1
            ref_terms = _terms(by_num.get(n, ""))
            if not sentence_terms or not ref_terms:
                continue
            overlap = len(sentence_terms & ref_terms) / len(sentence_terms)
            if overlap >= 0.25:
                supported += 1
    factual = len(sentences)
    return (supported / total_citations if total_citations else 0.0,
            cited_sentences / factual if factual else 0.0)


def aggregate(case_metrics: list[dict]) -> dict:
    """对逐题结果求平均/分位，输出与 §5.2 对齐的指标字典。"""
    if not case_metrics:
        return {
            "recall@6": 0.0, "doc_recall@6": 0.0, "mrr@10": 0.0, "ndcg@10": 0.0,
            "citation_support_rate": 0.0, "citation_coverage": 0.0,
            "abstention_accuracy": 0.0, "false_answer_rate": 0.0,
            "p50_latency_ms": 0.0, "p95_latency_ms": 0.0, "total_tokens": 0,
            "cases": 0,
        }
    n = len(case_metrics)
    unans = [c for c in case_metrics if c.get("expect_answerable") is False]

    def avg(key, default=0.0):
        return sum(float(c.get(key) or default) for c in case_metrics) / n

    return {
        "recall@6": avg("recall@6"),
        "doc_recall@6": avg("doc_recall@6"),
        "mrr@10": avg("mrr@10"),
        "ndcg@10": avg("ndcg@10"),
        "citation_support_rate": avg("citation_support_rate"),
        "citation_coverage": avg("citation_coverage"),
        "faithfulness": avg("faithfulness") if any("faithfulness" in c for c in case_metrics) else None,
        "abstention_accuracy": (
            sum(1 for c in unans if c.get("abstained")) / len(unans) if unans else 0.0
        ),
        "false_answer_rate": (
            sum(1 for c in unans if not c.get("abstained")) / len(unans) if unans else 0.0
        ),
        "p50_latency_ms": percentile([c.get("latency_ms") for c in case_metrics], 50),
        "p95_latency_ms": percentile([c.get("latency_ms") for c in case_metrics], 95),
        "total_tokens": sum(int(c.get("total_tokens") or 0) for c in case_metrics),
        "cases": n,
    }
