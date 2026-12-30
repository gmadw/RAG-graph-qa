#!/usr/bin/env python3

import argparse
import atexit
import os
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path


def base_dir() -> Path:

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundled_dir() -> Path:

    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def prepare_env() -> None:
    base = base_dir()
    meipass = bundled_dir()


    data_dir = base / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("RAG_DATA_DIR", str(data_dir))


    frontend = meipass / "frontend"
    if not frontend.is_dir():
        frontend = base.parent / "frontend"
    if frontend.is_dir():
        os.environ["RAG_FRONTEND"] = str(frontend)


    port_lib = meipass / ".fast" / "lib"
    if port_lib.is_dir() and str(port_lib) not in sys.path:
        sys.path.append(str(port_lib))

    _cleanup_runtime_dir(meipass)


def _cleanup_runtime_dir(meipass: Path) -> None:
    parent = meipass.parent
    if parent.name != "runtime" or not getattr(sys, "frozen", False):
        return

    def _rm() -> None:
        try:
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except Exception:
            pass

    atexit.register(_rm)


def _copy_to_clipboard(text: str) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.SetClipboardData.restype = ctypes.c_void_p
    if not user32.OpenClipboard(None):
        return
    try:
        user32.EmptyClipboard()
        buf = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(buf)
        handle = kernel32.GlobalAlloc(0x0002, size)
        if not handle:
            return
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return
        ctypes.memmove(ptr, buf, size)
        kernel32.GlobalUnlock(handle)
        user32.SetClipboardData(13, handle)
    finally:
        user32.CloseClipboard()


def _open_browser(url: str) -> None:
    if os.name == "nt":
        try:
            os.startfile(url)
            return
        except OSError:
            pass
    else:
        try:
            if webbrowser.open(url, new=2):
                return
        except Exception:
            pass
    for exe in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
    ):
        if not os.path.exists(exe):
            continue
        try:
            subprocess.Popen([exe, url])
            return
        except Exception:
            continue
    try:
        _copy_to_clipboard(url)
    except Exception:
        pass
    print("=" * 58)
    print("  未能自动打开浏览器，请手动访问（地址已尝试复制到剪贴板）：")
    print(f"  {url}")
    print("  提示：若程序放在受系统写入保护的目录（例如项目源码目录），")
    print("        浏览器可能无法启动；把 RGQ.exe 放到普通文件夹（如桌面）运行即可。")
    print("=" * 58, flush=True)


def prepare_console() -> None:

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


def _outside_write_blocked() -> bool:
    import tempfile

    root = os.environ.get("TEMP") or os.environ.get("TMP") or tempfile.gettempdir()
    probe = os.path.join(root, f"rgq_dir_probe_{os.getpid()}")
    try:
        os.mkdir(probe)
    except OSError:
        return True
    try:
        os.rmdir(probe)
    except OSError:
        pass
    return False


def main() -> None:
    prepare_console()
    parser = argparse.ArgumentParser(description="RAG Graph QA 二进制程序")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8730")))
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--selftest", metavar="FILE", help="打包自检：解析一个文件后退出（排查依赖缺失）")
    parser.add_argument("--diag", action="store_true", help="打印运行环境诊断后退出")
    args = parser.parse_args()

    prepare_env()

    if not getattr(sys, "frozen", False):

        sys.path.insert(0, str(Path(__file__).resolve().parent))

    from app import auth
    try:
        auth.check_listen_guard(args.host)
    except auth.InsecureListenError as e:
        print(f"[启动拒绝] {e}", file=sys.stderr)
        raise SystemExit(2)

    if args.diag:
        import tempfile

        print(f"exe      : {sys.executable}")
        print(f"frozen   : {getattr(sys, 'frozen', False)}")
        print(f"meipass  : {getattr(sys, '_MEIPASS', None)}")
        print(f"cwd      : {os.getcwd()}")
        print(f"TEMP/TMP : {os.environ.get('TEMP')!r} / {os.environ.get('TMP')!r}")
        print(f"tempdir  : {tempfile.gettempdir()}")
        for label, root in (("tempdir", tempfile.gettempdir()), ("exe_dir", str(base_dir()))):
            probe = os.path.join(root, f"rgq_diag_{os.getpid()}")
            try:
                os.mkdir(probe)
                os.rmdir(probe)
                print(f"mkdir {label:8}: OK")
            except OSError as exc:
                print(f"mkdir {label:8}: FAIL {exc}")
        return

    if args.selftest:
        import asyncio
        import traceback

        print(f"[selftest] 解析 {args.selftest}")
        try:
            from app import config, db, documents

            db.init_db()
            text, note = asyncio.run(documents.extract_any(Path(args.selftest), config.get_settings()))
            print(f"[selftest] OK chars={len(text)} note={note!r} head={text[:60]!r}")
        except Exception:
            traceback.print_exc()
            sys.exit(2)
        return

    import uvicorn


    try:
        import importlib

        _ports = (
            "fa_app_providers_clean_ocr_text",
            "fa_app_providers_is_degenerate_text",
            "fa_app_providers_estimate_tokens",
            "fa_app_documents_chunk_text",
        )
        _loaded = 0
        for _name in _ports:
            try:
                importlib.import_module(_name)
                _loaded += 1
            except Exception:
                pass
        accel = (
            f"已启用（{_loaded}/{len(_ports)} 个 Rust 加速函数）"
            if _loaded else "未启用（使用 Python 实现）"
        )
    except Exception:
        accel = "未启用（使用 Python 实现）"

    port = pick_port(args.host, args.port)
    if port != args.port:
        print(f"  端口 {args.port} 已被占用，改用 {port}")
    args.port = port
    url = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}"
    print("=" * 58)
    print("  RAG Graph QA · 知识库问答 + 知识图谱")
    print(f"  数据目录：{os.environ['RAG_DATA_DIR']}")
    print(f"  运行加速：{accel}")
    print(f"  打开地址：{url}")
    if not args.no_browser and _outside_write_blocked():
        print("  提示：当前目录受系统写入保护，浏览器无法自动启动；")
        try:
            _copy_to_clipboard(url)
            print("        地址已复制到剪贴板，可直接粘贴到浏览器打开；")
        except Exception:
            print("        请手动访问上面的地址；")
        print("        或把 RGQ.exe 复制到桌面等普通文件夹运行（可自动打开浏览器）。")
    print("  关闭服务：Ctrl+C")
    print("=" * 58, flush=True)

    if not args.no_browser:
        def _open():
            time.sleep(1.2)
            try:
                _open_browser(url)
            except Exception:
                pass

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="info")


def pick_port(host: str, port: int, tries: int = 20) -> int:
    import socket

    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    for cand in range(port, port + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            if sock.connect_ex((probe_host, cand)) != 0:
                return cand
    return port


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        traceback.print_exc()
        if getattr(sys, "frozen", False):
            try:
                input("\n启动失败，按回车键关闭窗口...")
            except Exception:
                pass
        raise
