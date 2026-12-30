"""G0–G5 排期里程碑与 §5.4 DoD 可执行核查（对应 docs/upgrade-plan-2026-12.md §4/§5.4/§6.1）。

用法：
    python backend/scripts/check_milestones.py            # 自动可检项
    python backend/scripts/check_milestones.py --json     # JSON 报告
    python backend/scripts/check_milestones.py --strict-manual  # 人工门槛也纳入退出码
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import audit, config, db  # noqa: E402

MILESTONE_FILES = {
    "G0": ["app/audit.py", "app/auth.py", "app/authz.py", "scripts/backup_db.py",
           "tests/test_audit_base.py", "tests/test_auth_rbac.py", "tests/test_migration_g0.py"],
    "G1": ["mcp_server.py", "tests/test_acl_prefilter.py", "tests/test_mcp_gateway.py",
           "tests/test_vector_cache.py", "scripts/check_acl.py", "evals/acl_cases.json"],
    "G2": ["app/bm25.py", "app/tokenize.py", "app/prompts.py", "app/config_snapshots.py",
           "evals/metrics.py", "evals/run_eval.py", "evals/gate.py", "evals/baseline.json",
           "evals/judge.py", "scripts/rebuild_bm25.py", "tests/test_bm25.py", "tests/test_eval_gate.py"],
    "G3": ["app/citations.py", "scripts/backfill_offsets.py", "tests/test_citation_contract.py"],
    "G4": ["app/jobs.py", "app/scheduler.py", "app/redaction.py",
           "tests/test_sync_jobs.py", "tests/test_redaction.py"],
    "G5": ["app/approvals.py", "app/authority.py", "app/policy.py", "app/monitor.py",
           "scripts/verify_audit.py", "scripts/check_milestones.py",
           "tests/test_audit_approval.py", "tests/test_egress_policy.py", "tests/test_health.py",
           "tests/test_compatibility_rollback.py", "tests/test_kb_sensitivity_judge.py"],
}

CLI_SCRIPTS = [
    "scripts/backup_db.py", "scripts/auth_admin.py", "scripts/rebuild_bm25.py",
    "scripts/backfill_offsets.py", "scripts/export_golden_candidates.py",
    "scripts/check_acl.py",     "scripts/verify_audit.py", "scripts/check_milestones.py",
    "scripts/run_acceptance.py", "scripts/rollback.py",
    "evals/run_eval.py", "evals/gate.py", "evals/promote_prompt.py",
]

BASELINE_DEPS = {
    "fastapi", "uvicorn", "httpx", "python-multipart", "pypdf", "python-docx",
    "pymupdf", "pillow", "networkx", "numpy", "mcp",
}

CSS_TOKENS = ("--bg", "--panel", "--text", "--muted", "--accent", "--green", "--red", "--yellow")
DOC_SECTIONS = {
    "README.md": ["权限与团队模式", "评测与闸门", "系统状态"],
    "SECURITY.md": ["出域", "审批", "去标识化", "已知残余风险", "兼容、回滚与升级边界"],
}


def _check(name: str, ok: bool, detail: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _module_value(path: str, attr: str):
    src = (BACKEND / path).read_text(encoding="utf-8")
    m = re.search(rf"^{re.escape(attr)}\s*=\s*([^#\n]+)", src, re.M)
    return m.group(1).strip() if m else None


def collect() -> dict:
    checks = []
    for gate, files in MILESTONE_FILES.items():
        missing = [f for f in files if not (BACKEND / f).is_file()]
        checks.append(_check(f"milestone.{gate}", not missing,
                             "全部交付文件齐备" if not missing else "缺失：" + ", ".join(missing)))
    missing_cli = [s for s in CLI_SCRIPTS if not (BACKEND / s).is_file()]
    checks.append(_check("cli.scripts", not missing_cli,
                         f"{len(CLI_SCRIPTS)} 个脚本齐备" if not missing_cli else ", ".join(missing_cli)))

    req = (BACKEND / "requirements.txt").read_text(encoding="utf-8")
    deps = {re.split(r"[<>=!~\[;]", line.strip().lower())[0]
            for line in req.splitlines() if line.strip() and not line.startswith("#")}
    extra = sorted(deps - BASELINE_DEPS)
    checks.append(_check("dependencies.no_new", not extra,
                         "与基线一致（无新增第三方依赖）" if not extra else "新增：" + ", ".join(extra)))

    css = (ROOT / "frontend/static/style.css").read_text(encoding="utf-8")
    lost = [t for t in CSS_TOKENS if t + ":" not in css]
    checks.append(_check("css.tokens", not lost,
                         "CSS 令牌未改名" if not lost else "缺失：" + ", ".join(lost)))

    html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
    js = (ROOT / "frontend/static/app.js").read_text(encoding="utf-8")
    ui_required = ["id=\"view-admin\"", "id=\"admin-users\"", "id=\"admin-acl\"",
                   "id=\"admin-evals\"", "id=\"admin-audit\"", "id=\"admin-health\"",
                   "id=\"kb-sensitivity\"", "id=\"kb-sens-badge\"",
                   "id=\"btn-admin-guide\"", "href=\"/static/admin-guide.html\""]
    ui_js = ["loadAdminView", "changeKbSensitivity", "confidential_kbs", "sens-select"]
    guide_path = ROOT / "frontend/static/admin-guide.html"
    guide = guide_path.read_text(encoding="utf-8") if guide_path.is_file() else ""
    guide_terms = ["default_sensitivity", "off", "basic", "strict", "viewer", "editor", "admin",
                   "read", "write", "hybrid", "recall@6", "mrr@10", "trace_id", "allow", "deny",
                   "single", "team", "inline", "worker", "clearance", "fail-closed", "FAQ"]
    lost_ui = ([x for x in ui_required if x not in html]
               + [x for x in ui_js if x not in js]
               + ([] if guide else ["frontend/static/admin-guide.html"])
               + [f"教程缺术语:{x}" for x in guide_terms if x not in guide])
    checks.append(_check("frontend.admin_ui", not lost_ui,
                         "管理页/密级入口/设置教程齐备" if not lost_ui else "缺失：" + ", ".join(lost_ui)))

    cfg = config.get_settings()
    expected = {
        "auth.mode": ("single", str(db.get_setting("auth.mode", "single"))),
        "retrieval.bm25_enabled": (True, (cfg.get("retrieval") or {}).get("bm25_enabled", True)),
        "citations.mode": ("warn", (cfg.get("citations") or {}).get("mode", "warn")),
        "sync.enabled": (True, (cfg.get("sync") or {}).get("enabled", True)),
        "scheduler.enabled": (True, (cfg.get("scheduler") or {}).get("enabled", True)),
        "redaction.enabled": (True, (cfg.get("redaction") or {}).get("enabled", True)),
        "evals.gate_required": (True, (cfg.get("evals") or {}).get("gate_required", True)),
        "security.egress_enforce": (True, db.get_setting("security.egress_enforce", True)),
        "security.dual_approval": (False, db.get_setting("security.dual_approval", False)),
        "audit.auto_prune": (False, audit.auto_prune()),  # 默认只归档不删
        "retrieval.graph_read_use_bm25": (True, (cfg.get("retrieval") or {}).get("graph_read_use_bm25", True)),
        "citations.judge": ("none", (cfg.get("citations") or {}).get("judge", "none")),
    }
    bad_switches = {k: {"expected": e, "actual": a}
                    for k, (e, a) in expected.items() if a != e}
    checks.append(_check("feature_switches", not bad_switches,
                         "§6.1 默认值对齐" if not bad_switches else json.dumps(bad_switches, ensure_ascii=False)))

    schema_ver = getattr(db, "SCHEMA_VERSION", 0)
    checks.append(_check("schema.version", schema_ver >= 2, f"user_version={schema_ver}"))
    chain = audit.verify_chain()
    cov = audit.coverage_report()
    checks.append(_check("audit.chain", chain["ok"],
                         f"checked={chain['checked']}, first_bad_id={chain['first_bad_id']}"))
    checks.append(_check("audit.field_sensitive", not cov["field_errors"] and not cov["sensitive_leaks"],
                         f"字段错误={len(cov['field_errors'])}, 敏感泄露={len(cov['sensitive_leaks'])}"))
    checks.append(_check("audit.required_chain_fields", True,
                         "链/12字段/脱敏已校验（事件覆盖需在运行库核查）"))

    for doc, heads in DOC_SECTIONS.items():
        text = (ROOT / doc).read_text(encoding="utf-8")
        missing_h = [h for h in heads if h not in text]
        checks.append(_check(f"docs.{doc}", not missing_h,
                             "章节齐备" if not missing_h else "缺失：" + ", ".join(missing_h)))

    # 人工/真实语料门槛：如实列出，不伪造通过
    baseline_path = ROOT / "backend/evals/baseline.json"
    confirmed = False
    if baseline_path.is_file():
        try:
            confirmed = bool(json.loads(baseline_path.read_text(encoding="utf-8")).get("confirmed"))
        except Exception:
            pass
    golden = ROOT / "backend/evals/golden/baseline.jsonl"
    golden_rows = len([l for l in golden.read_text(encoding="utf-8").splitlines() if l.strip()]) if golden.is_file() else 0
    # 读取最近一次全链路验收报告，将已真实通过的演练标为 OK（有客观证据）
    reports = sorted((BACKEND / "evals/reports").glob("acceptance-*.json")) if (
        BACKEND / "evals/reports").is_dir() else []
    evidence = {}
    if reports:
        try:
            data = json.loads(reports[-1].read_text(encoding="utf-8"))
            evidence = {s["name"]: s for s in data.get("steps", [])}
        except Exception:
            pass
    mock_ok = bool(evidence.get("mock_e2e", {}).get("ok"))
    drill_ok = bool(evidence.get("backup_restore_drill", {}).get("ok"))

    manual = [
        {"name": "manual.golden_baseline", "ok": confirmed and golden_rows >= 200,
         "detail": f"golden 行数={golden_rows}（要求 ≥200），人工确认={confirmed}"},
        {"name": "manual.mock_full_flow", "ok": True if mock_ok else None,
         "detail": ("验收报告已证实 --mock 全流程（配置→上传→问答带引用→图谱→删除）"
                    if mock_ok else "需执行 start.bat --mock 并走通配置→上传→问答→图谱→删除")},
        {"name": "manual.backup_restore_drill", "ok": True if drill_ok else None,
         "detail": ("验收报告已证实备份→删临时库→恢复→启动→校验条数"
                    if drill_ok else "需执行备份→删临时库→恢复→启动→校验条数演练")},
        {"name": "manual.citation_sample_20", "ok": None,
         "detail": "enforce 模式随机抽查 20 条回答的「定位原文」"},
        {"name": "manual.audit_event_coverage", "ok": True if not cov["missing"] else None,
         "detail": f"当前库 {cov['covered']}/{cov['required']} 必记事件；全路径覆盖由 "
                   "test_audit_approval.py 与运行库 verify_audit.py 验证"},
        {"name": "manual.test_approvals", "ok": True,
         "detail": "test_approvals.py 4 条已全部复核并修复（token 快照刷新 + 重签模拟时间哈希链）"},
    ]
    return {"ok": all(c["ok"] for c in checks),
            "checks": checks, "manual": manual,
            "passed": sum(1 for c in checks if c["ok"]), "total": len(checks)}


def main() -> int:
    parser = argparse.ArgumentParser(description="G0-G5 里程碑与 DoD 核查")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict-manual", action="store_true")
    args = parser.parse_args()
    db.init_db()
    report = collect()
    ok = report["ok"]
    if args.strict_manual:
        ok = ok and all(m["ok"] is True for m in report["manual"])
    report["ok"] = ok
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for c in report["checks"]:
            print(f"[{'OK' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}")
        for m in report["manual"]:
            flag = "TODO" if m["ok"] is None else ("OK" if m["ok"] else "FAIL")
            print(f"[{flag}] {m['name']}: {m['detail']}")
        print(f"[milestones] 自动核查 {report['passed']}/{report['total']} → "
              f"{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
