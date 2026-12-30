#!/usr/bin/env python3
"""导出候选片段 CSV 供人工勾选 golden；不自动生成答案或冒充人工标注。"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import authz, bm25, db  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="导出 golden 标注候选片段 CSV")
    parser.add_argument("--kb", type=int, required=True)
    parser.add_argument("--sample", type=int, default=100)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    db.init_db()
    scope = authz.narrow_scope(authz.AccessScope.all(), args.kb)
    rows = db.get_conn().execute(
        "SELECT c.id, c.doc_id, d.filename, c.text FROM chunks c "
        "JOIN documents d ON d.id=c.doc_id WHERE d.kb_id=? AND d.status='done' "
        "ORDER BY c.id LIMIT ?",
        (args.kb, args.sample * 3),
    ).fetchall()
    out = Path(args.out or (BACKEND / "evals" / "golden" / f"candidates_kb{args.kb}.csv"))
    out.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["candidate_id", "chunk_id", "doc_id", "filename", "query_seed", "excerpt", "bm25_neighbors"])
        for r in rows:
            if written >= args.sample:
                break
            seed = (r["text"] or "").strip()[:40]
            hits = bm25.bm25_search(seed, top_k=3, scope=scope)
            w.writerow([written + 1, r["id"], r["doc_id"], r["filename"],
                        seed, (r["text"] or "")[:300].replace("\n", " "),
                        " | ".join(str(h["chunk_id"]) for h in hits)])
            written += 1
    print(f"已导出 {written} 条候选到 {out}（需人工勾选 gold_chunk_ids 后写入 golden JSONL）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
