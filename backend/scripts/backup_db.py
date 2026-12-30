#!/usr/bin/env python3
"""数据库一致性备份 CLI（SQLite backup API，保留最近 10 份）。"""

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import db


def main():
    parser = argparse.ArgumentParser(description="备份 RAG Graph QA 的 SQLite 数据库")
    parser.add_argument("--db", default=None, help="源数据库路径，默认使用 RAG_DATA_DIR/app.db")
    parser.add_argument("--out", default=None, help="备份目录，默认 data/backups")
    parser.add_argument("--keep", type=int, default=10, help="保留最近多少份备份（默认 10）")
    args = parser.parse_args()
    path = db.backup_db(db_path=args.db, backup_to=args.out, keep=args.keep)
    if path is None:
        print(f"数据库不存在，无需备份：{args.db or db.DB_PATH}")
        return 1
    print(f"备份完成：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
