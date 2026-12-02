#!/usr/bin/env python3
"""二进制程序入口：启动内置的 FastAPI 服务并打开浏览器。

开发态：python launcher.py [--port 8730]
打包态：RGQ.exe [--port 8730] [--host 0.0.0.0] [--no-browser]

数据目录固定在程序所在目录的 data/ 下（首次运行自动建库）。
"""
import argparse
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path


def base_dir() -> Path:
    """程序所在目录：打包后是 exe 的目录，开发态是 backend 的上一级。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundled_dir() -> Path:
    """打包后的资源解包目录（PyInstaller onefile 的临时目录）。"""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def prepare_env() -> None:
    base = base_dir()
    meipass = bundled_dir()

    # 数据目录：exe 同级 data/，便携手写/备份
    data_dir = base / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("RAG_DATA_DIR", str(data_dir))

    # 前端资源：打包目录内；开发态用项目里的 frontend
    frontend = meipass / "frontend"
    if not frontend.is_dir():
        frontend = base.parent / "frontend"
    if frontend.is_dir():
        os.environ["RAG_FRONTEND"] = str(frontend)

    # Rust 加速模块（fast-anything 的端口）解包位置在 <meipass>/.fast/lib
    port_lib = meipass / ".fast" / "lib"
    if port_lib.is_dir() and str(port_lib) not in sys.path:
        sys.path.append(str(port_lib))


def prepare_console() -> None:
    """让中文在 Windows 控制台/重定向日志里都能正常显示（避免 GBK 乱码）。"""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main() -> None:
    prepare_console()
    parser = argparse.ArgumentParser(description="RAG Graph QA 二进制程序")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8730")))
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--selftest", metavar="FILE", help="打包自检：解析一个文件后退出（排查依赖缺失）")
    args = parser.parse_args()

    prepare_env()

    if not getattr(sys, "frozen", False):
        # 开发/源码运行：让 backend 成为可导入的包根
        sys.path.insert(0, str(Path(__file__).resolve().parent))

    if args.selftest:
        import asyncio
        import traceback

        print(f"[selftest] 解析 {args.selftest}")
        try:
            from app import config, documents

            text, note = asyncio.run(documents.extract_any(Path(args.selftest), config.get_settings()))
            print(f"[selftest] OK chars={len(text)} note={note!r} head={text[:60]!r}")
        except Exception:
            traceback.print_exc()
            sys.exit(2)
        return

    import uvicorn

    # 自检：Rust 加速模块是否可用（不可用时服务照常运行，只是走 Python 实现）
    try:
        from fa_app_providers_clean_ocr_text import clean_ocr_text as _fast_fn
        accel = "已启用（clean_ocr_text → Rust）"
        del _fast_fn
    except Exception:
        accel = "未启用（使用 Python 实现）"

    url = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}"
    print("=" * 58)
    print("  RAG Graph QA · 知识库问答 + 知识图谱")
    print(f"  数据目录：{os.environ['RAG_DATA_DIR']}")
    print(f"  运行加速：{accel}")
    print(f"  打开地址：{url}")
    print("  关闭服务：Ctrl+C")
    print("=" * 58, flush=True)

    if not args.no_browser:
        def _open():
            time.sleep(1.8)
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
