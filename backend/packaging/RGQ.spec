

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

BACKEND = Path(SPECPATH).resolve().parent
PROJECT = BACKEND.parent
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
    (str(BACKEND / ".fast" / "lib"), ".fast/lib"),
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
    runtime_tmpdir="runtime",
)
