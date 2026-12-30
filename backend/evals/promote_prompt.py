#!/usr/bin/env python3
"""Prompt 晋级：必须通过 eval gate 且 run 的 prompt_hash 与当前 active 一致。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import db, prompts  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="晋级 prompt 版本为 active")
    parser.add_argument("--name", required=True, choices=prompts.PROMPT_NAMES)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--run-id", type=int, required=True)
    args = parser.parse_args()
    db.init_db()
    row = db.get_conn().execute(
        "SELECT * FROM eval_runs WHERE id=?", (args.run_id,)
    ).fetchone()
    if not row or not row["gate_passed"]:
        print("晋级失败：指定 eval_run 不存在或未通过闸门", file=sys.stderr)
        return 2
    if row["prompt_hash"] != prompts.prompt_hash_all():
        print("晋级失败：run 的 prompt_hash 与当前 active prompt 不一致", file=sys.stderr)
        return 2
    ver = db.get_conn().execute(
        "SELECT status FROM prompt_versions WHERE name=? AND version=?", (args.name, args.version)
    ).fetchone()
    if not ver or ver["status"] != "draft":
        print("晋级失败：目标版本不存在或不是 draft", file=sys.stderr)
        return 2
    prompts.promote(args.name, args.version)
    print(json.dumps({"ok": True, "name": args.name, "version": args.version,
                      "run_id": args.run_id}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
