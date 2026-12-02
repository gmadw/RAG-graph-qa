# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：把 backend + 前端 + Rust 加速模块打成一个 exe。

用法（在 backend 目录下）：
    pyinstaller --noconfirm --distpath G:\agentout\RGQ --workpath %TEMP%\rgq_build packaging\RGQ.spec

注意：本机 Python 来自 conda（D:\miniconda3），它的标准库扩展依赖
Library\bin 下的 OpenSSL / libffi / sqlite / expat / bz2 / lzma DLL，
PyInstaller 不会自动收集，这里显式打进包里。
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

BACKEND = Path(SPECPATH).resolve().parent          # D:\...\backend
PROJECT = BACKEND.parent                           # D:\...\RAG-graph-qa
CONDA_BIN = Path(r"D:\miniconda3\Library\bin")

CONDA_DLLS = [
    "libssl-3-x64.dll",
    "libcrypto-3-x64.dll",
    "ffi.dll",
    "libbz2.dll",
    "libexpat.dll",
    "liblzma.dll",
    "sqlite3.dll",
]

binaries = [(str(CONDA_BIN / name), ".") for name in CONDA_DLLS if (CONDA_BIN / name).exists()]
datas = [
    (str(PROJECT / "frontend"), "frontend"),
    (str(BACKEND / ".fast" / "lib"), ".fast/lib"),   # fast-anything 的 Rust 端口
]

hiddenimports = ["app.main", "httptools", "websockets", "watchfiles"] + collect_submodules("uvicorn")

a = Analysis(
    [str(BACKEND / "launcher.py")],
    pathex=[str(BACKEND)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "tkinter", "_tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="RGQ",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)
