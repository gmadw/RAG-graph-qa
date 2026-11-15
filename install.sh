#!/usr/bin/env bash
# RAG Graph QA 依赖安装脚本（Linux / macOS）
#
# 用法：
#   chmod +x install.sh    # 首次需要（赋予可执行权限）
#   ./install.sh           # 在项目根目录创建（或复用）.venv 并安装依赖
#
# 可重复执行：已存在的 .venv 会被复用，pip 只会安装缺失的包。
# 需要 Python 3.10+（python3 或 python 均可，优先 python3）。
set -e
cd "$(dirname "$0")"
ROOT="$(pwd)"
VENV="$ROOT/.venv"
VENV_PY="$VENV/bin/python"

# ---- 定位 requirements.txt（优先项目根目录，其次 backend/） ----
REQ=""
if [ -f "$ROOT/requirements.txt" ]; then
  REQ="$ROOT/requirements.txt"
elif [ -f "$ROOT/backend/requirements.txt" ]; then
  REQ="$ROOT/backend/requirements.txt"
else
  echo "[x] 未找到 requirements.txt（已查找 $ROOT 和 $ROOT/backend）" >&2
  exit 1
fi

# ---- 定位 Python 3.10+ ----
PY=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1 &&
     "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' >/dev/null 2>&1; then
    PY="$cand"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "[x] 未找到 Python 3.10+" >&2
  echo "    请先安装 Python 3.10 或更高版本，然后重新执行本脚本。" >&2
  echo "    macOS:  brew install python" >&2
  echo "    Ubuntu: sudo apt install python3 python3-venv" >&2
  echo "    装好后确认 python3 --version 可用（必要时重开终端刷新 PATH）。" >&2
  exit 1
fi

# ---- 创建虚拟环境（幂等） ----
if [ -x "$VENV_PY" ]; then
  echo "[*] 复用已有虚拟环境: $VENV"
else
  echo "[*] 创建虚拟环境: $VENV"
  if ! "$PY" -m venv "$VENV"; then
    echo "[x] 创建虚拟环境失败。" >&2
    echo "    Debian/Ubuntu 可能缺少 venv 模块，请执行: sudo apt install python3-venv" >&2
    exit 1
  fi
fi

# ---- 安装依赖 ----
echo "[*] 升级 pip ..."
"$VENV_PY" -m pip install --upgrade pip

echo "[*] 安装依赖: $REQ"
"$VENV_PY" -m pip install -r "$REQ"

echo
echo "[OK] 依赖安装完成"
echo "     虚拟环境: $VENV"
echo "     激活方式: source \"$VENV/bin/activate\""
echo "     或直接运行: \"$VENV_PY\" backend/run.py"
