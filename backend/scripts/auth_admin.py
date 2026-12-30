#!/usr/bin/env python3
"""team 模式下无浏览器管理用户的 CLI：创建用户、重置密码、授权知识库、签发令牌。"""

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import db, auth, authz


def main():
    parser = argparse.ArgumentParser(description="RAG Graph QA 身份与授权管理")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_user = sub.add_parser("create-user", help="创建用户")
    p_user.add_argument("--username", required=True)
    p_user.add_argument("--password", required=True)
    p_user.add_argument("--role", default="viewer", choices=("admin", "editor", "viewer"))
    p_user.add_argument("--clearance", type=int, default=0)
    p_user.add_argument("--display-name", default="")

    p_pw = sub.add_parser("reset-password", help="重置用户密码")
    p_pw.add_argument("--username", required=True)
    p_pw.add_argument("--password", required=True)

    p_grant = sub.add_parser("grant-kb", help="授予或撤销用户/角色的知识库权限")
    p_grant.add_argument("--kb", type=int, required=True)
    p_grant.add_argument("--principal-type", default="user", choices=("user", "role"))
    p_grant.add_argument("--principal", required=True, help="用户 id 或角色名")
    p_grant.add_argument("--permission", default="read", choices=("read", "write", "admin"))
    p_grant.add_argument("--revoke", action="store_true")

    p_token = sub.add_parser("issue-token", help="签发 API Token（明文仅显示一次）")
    p_token.add_argument("--username", required=True)
    p_token.add_argument("--label", default="")
    p_token.add_argument("--kb-ids", required=True, help="逗号分隔库 id、* 或空串（无库可读）")
    p_token.add_argument("--tools", default="*", help="逗号分隔工具名或 *")
    p_token.add_argument("--write", action="store_true")

    args = parser.parse_args()
    db.init_db()

    try:
        if args.cmd == "create-user":
            user = auth.create_user(
                args.username, args.password, role=args.role,
                clearance=args.clearance, display_name=args.display_name,
            )
            print(f"已创建用户：{user['id']} {user['username']} ({user['role']}, clearance={user['clearance']})")
        elif args.cmd == "reset-password":
            user = auth.get_user_by_username(args.username)
            if not user:
                raise ValueError("用户不存在")
            auth.reset_password(user["id"], args.password)
            print(f"已重置密码：{user['username']}")
        elif args.cmd == "grant-kb":
            if not db.kb_exists(args.kb):
                raise ValueError("知识库不存在")
            pid = str(args.principal)
            if args.principal_type == "user":
                user = auth.get_user_by_username(pid) if not pid.isdigit() else auth.get_user(int(pid))
                if not user:
                    raise ValueError("用户不存在")
                pid = str(user["id"])
            with db.write_lock:
                conn = db.get_conn()
                if args.revoke:
                    conn.execute(
                        "DELETE FROM kb_acl WHERE kb_id=? AND principal_type=? AND principal_id=? AND permission=?",
                        (args.kb, args.principal_type, pid, args.permission),
                    )
                else:
                    conn.execute(
                        "INSERT OR IGNORE INTO kb_acl(kb_id,principal_type,principal_id,permission,created_at) "
                        "VALUES(?,?,?,?,?)",
                        (args.kb, args.principal_type, pid, args.permission, __import__("time").time()),
                    )
                conn.commit()
            authz.invalidate_acl()
            print(f"{'已撤销' if args.revoke else '已授予'} {args.principal_type}:{pid} "
                  f"对知识库 {args.kb} 的 {args.permission} 权限")
        elif args.cmd == "issue-token":
            user = auth.get_user_by_username(args.username)
            if not user:
                raise ValueError("用户不存在")
            raw_kb = args.kb_ids.strip()
            kb_ids = ["*"] if raw_kb == "*" else ([x.strip() for x in raw_kb.split(",") if x.strip()] if raw_kb else [])
            tools = ["*"] if args.tools.strip() == "*" else [x.strip() for x in args.tools.split(",") if x.strip()]
            raw, row = auth.issue_api_token(
                user["id"], label=args.label,
                scopes={"kb_ids": kb_ids, "tools": tools, "write": args.write},
            )
            print("API Token（只显示一次，请立即保存）：")
            print(raw)
            print("scopes: " + json.dumps(json.loads(row["scopes"]), ensure_ascii=False))
    except (ValueError, PermissionError) as e:
        print(f"[错误] {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
