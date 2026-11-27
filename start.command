#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then
  exec python3 src/server.py "$@"
else
  echo "找不到 python3，請先安裝 Python 3：https://www.python.org/downloads/"
  read -r -p "按 Enter 結束..."
  exit 1
fi
