"""审计链与全覆盖核查 CLI（对应 docs/upgrade-plan-2026-12.md §5.3 第 6 项）。

用法：
    python backend/scripts/verify_audit.py                # 哈希链 + 覆盖 + 字段 + 脱敏
    python backend/scripts/verify_audit.py --month 2026-12 # 额外归档该月 JSONL
"""

import argparse
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import audit, db


def main() -> int:
    parser = argparse.ArgumentParser(description="审计链与全覆盖核查")
    parser.add_argument("--start-id", type=int, default=1)
    parser.add_argument("--month", default="", help="归档指定月份 YYYY-MM 到 data/audit/")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出报告")
    parser.add_argument("--no-coverage-gate", action="store_true",
                        help="只校验哈希链/字段/脱敏，缺失事件不导致退出码 2")
    parser.add_argument("--require", default="",
                        help="逗号分隔的额外必记事件（用于自定义审计覆盖基线）")
    args = parser.parse_args()

    for action in [x.strip() for x in args.require.split(",") if x.strip()]:
        audit.REQUIRED_EVENTS[action] = "current"
    db.init_db()
    chain = audit.verify_chain(args.start_id)
    report = audit.coverage_report()
    ok = (chain["ok"] and not report["field_errors"] and not report["sensitive_leaks"]
          and (args.no_coverage_gate or not report["missing"]))
    if args.month:
        try:
            archived = audit.archive_month(args.month)
            report["archive"] = archived
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2

    if args.json:
        print(json.dumps({"chain": chain, "coverage": report, "ok": ok},
                         ensure_ascii=False, indent=2))
    else:
        print(f"[audit] 链校验: {'OK' if chain['ok'] else 'FAIL'} "
              f"(checked={chain['checked']}, first_bad_id={chain['first_bad_id']})")
        print(f"[audit] 事件覆盖: {report['covered']}/{report['required']} "
              f"(pending={len(report['pending'])})")
        if report["missing"]:
            print(f"[audit] 缺失必记事件: {', '.join(report['missing'])}")
        if report["field_errors"]:
            print(f"[audit] 12 字段缺失: {report['field_errors']}")
        if report["sensitive_leaks"]:
            print(f"[audit] 敏感键泄露: {report['sensitive_leaks']}")
        if args.month:
            print(f"[audit] 月度归档: {report['archive']['path']} "
                  f"({report['archive']['count']} 条)")
        print(f"[audit] 结论: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
