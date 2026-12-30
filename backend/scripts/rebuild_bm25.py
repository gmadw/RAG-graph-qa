#!/usr/bin/env python3
"""全量重建 chunks_fts（幂等）。"""

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import bm25, db


def main():
    parser = argparse.ArgumentParser(description="重建 SQLite FTS5 BM25 索引")
    parser.add_argument("--backfill-only", action="store_true", help="仅回填缺失行，不清空现有索引")
    args = parser.parse_args()
    db.init_db()
    count = bm25.backfill_missing() if args.backfill_only else bm25.rebuild_all()
    print(f"BM25 索引就绪：{count} 条分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
