#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(cd "$(dirname "$0")" && pwd)"
VENV_PY="$ROOT/.venv/bin/python"

echo "============================================"
echo " 安卓测试台"
echo "============================================"

if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "[错误] 未找到 Python 3，请先安装。"
  exit 1
fi

if [ ! -x "$VENV_PY" ]; then
  echo "[1/3] 正在创建虚拟环境..."
  "$PY" -m venv .venv
else
  echo "[1/3] 虚拟环境已存在。"
fi

if "$VENV_PY" -c "import fastapi,uiautomator2,uvicorn,yaml" >/dev/null 2>&1; then
  echo "[2/3] 依赖已就绪。"
else
  echo "[2/3] 正在安装依赖，请等 1-3 分钟..."
  "$VENV_PY" -m pip install -r "$ROOT/e2e/requirements.txt" \
    -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn \
    || "$VENV_PY" -m pip install -r "$ROOT/e2e/requirements.txt"
fi

echo
echo "[3/3] 启动网页  http://127.0.0.1:8765"
(sleep 3 && (open "http://127.0.0.1:8765" 2>/dev/null || xdg-open "http://127.0.0.1:8765" 2>/dev/null || true)) &
"$VENV_PY" "$ROOT/e2e/server.py"
