#!/usr/bin/env python3
"""§6.2 回滚 CLI：数据库恢复、Prompt 回退、配置快照回退、Embedding 指针回退。

所有操作均先做安全检查并留痕；数据库恢复使用 SQLite backup API，恢复前自动生成
当前库的一致性备份，不直接覆盖文件（避免 WAL 半写损坏）。
"""

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import audit, config, config_snapshots, db, prompts  # noqa: E402


def _probe(path: Path) -> dict:
    if not path.is_file():
        raise ValueError(f"数据库不存在：{path}")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()]
    finally:
        conn.close()
    return {"integrity": integrity, "user_version": ver, "tables": len(tables)}


def _list_backups(args) -> int:
    directory = Path(args.out) if args.out else db.backup_dir()
    files = sorted(directory.glob("app-*.db"), key=lambda p: p.stat().st_mtime, reverse=True) \
        if directory.is_dir() else []
    print(json.dumps({
        "current": str(db.DB_PATH),
        "current_probe": _probe(db.DB_PATH) if db.DB_PATH.is_file() else None,
        "backups": [
            {"path": str(p), "size": p.stat().st_size,
             "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
             "probe": _probe(p)}
            for p in files
        ],
    }, ensure_ascii=False, indent=2))
    return 0


def _restore_db(args) -> int:
    src = Path(args.restore).expanduser().resolve()
    target = Path(args.target).expanduser().resolve() if args.target else db.DB_PATH
    info = _probe(src)
    if info["integrity"] != "ok":
        raise ValueError(f"备份文件完整性校验失败：{info['integrity']}")
    if info["user_version"] > db.SCHEMA_VERSION and not args.force:
        raise ValueError(
            f"备份 schema 版本 {info['user_version']} 高于当前代码支持的 {db.SCHEMA_VERSION}；"
            "请先升级代码或使用 --force"
        )
    if target == db.DB_PATH and not args.force:
        wal = Path(str(target) + "-wal")
        if wal.exists() and wal.stat().st_size > 0:
            raise ValueError("检测到活跃 WAL，请先停服再恢复；确需在线恢复请加 --force")
    if args.dry_run:
        print(json.dumps({"ok": True, "dry_run": True, "source": str(src),
                          "target": str(target), "probe": info}, ensure_ascii=False, indent=2))
        return 0

    safety = None
    if target == db.DB_PATH and db.DB_PATH.is_file():
        safety = db.backup_db(label="pre-restore")
    target.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=30)
    dst_conn = sqlite3.connect(target, timeout=30)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    after = _probe(target)
    if after["integrity"] != "ok":
        raise RuntimeError("恢复后完整性校验失败")
    result = {"ok": True, "source": str(src), "target": str(target),
              "safety_backup": str(safety) if safety else None, "probe": after}
    if target == db.DB_PATH:
        db.invalidate_search_cache()
        chain = audit.verify_chain()
        result["audit_chain_ok"] = chain["ok"]
        if chain["ok"]:
            audit.audit_event("db.restore", resource_type="database",
                              resource_id=target.name,
                              params={"source": src.name,
                                      "user_version": after["user_version"],
                                      "safety_backup": safety.name if safety else ""})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("audit_chain_ok", True) else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG Graph QA 回滚工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_db = sub.add_parser("db", help="列出或恢复 SQLite 备份")
    p_db.add_argument("--list", action="store_true", help="列出全部备份与完整性状态")
    p_db.add_argument("--restore", metavar="BACKUP", help="从指定备份恢复")
    p_db.add_argument("--target", help="恢复到指定文件（默认当前 data/app.db）")
    p_db.add_argument("--out", help="备份目录（仅 --list 使用）")
    p_db.add_argument("--dry-run", action="store_true", help="只校验不写入")
    p_db.add_argument("--force", action="store_true", help="允许高版本 schema 或活跃 WAL 恢复")

    p_prompt = sub.add_parser("prompt", help="回退 prompt active 版本")
    p_prompt.add_argument("name", choices=prompts.PROMPT_NAMES)
    p_prompt.add_argument("--version", type=int, help="指定目标版本（默认上一 active）")

    p_cfg = sub.add_parser("config", help="按配置快照 before_json 回退生效配置")
    p_cfg.add_argument("snapshot_id", type=int)

    sub.add_parser("embedding", help="放弃待切换 embedding 指针并取消 reembed 任务")

    args = parser.parse_args()
    if args.cmd == "db":
        if args.list and not args.restore:
            return _list_backups(args)
        if not args.restore:
            parser.error("db 子命令需要 --list 或 --restore")
        return _restore_db(args)

    db.init_db()
    if args.cmd == "prompt":
        ver = prompts.rollback(args.name, version=args.version)
        print(json.dumps({"ok": True, "name": args.name, "version": ver["version"],
                          "sha256": ver["sha256"]}, ensure_ascii=False))
        return 0
    if args.cmd == "config":
        snap = config_snapshots.rollback(args.snapshot_id)
        print(json.dumps({"ok": True, "id": snap["id"], "status": snap["status"],
                          "active_embed_tag": config.active_embed_tag(config.get_settings())},
                         ensure_ascii=False))
        return 0
    if args.cmd == "embedding":
        print(json.dumps({"ok": True, **config_snapshots.abort_embedding_transition()},
                         ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError) as exc:
        print(f"回滚失败：{exc}", file=sys.stderr)
        raise SystemExit(2)
