#!/usr/bin/env python3

import argparse
import sys
import uvicorn

from app import auth

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--host", default="127.0.0.1",
        help="监听地址：默认 127.0.0.1（仅本机可访问）；需局域网/远程访问时用 --host 0.0.0.0（须先切 team 模式）",
    )
    parser.add_argument("--port", type=int, default=8730)
    args = parser.parse_args()
    try:
        auth.check_listen_guard(args.host)
    except auth.InsecureListenError as e:
        print(f"[启动拒绝] {e}", file=sys.stderr)
        raise SystemExit(2)
    print(f"[*] 启动后请在浏览器打开: http://localhost:{args.port}")
    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="info")
