#!/bin/bash
set -e
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
  demo_python=.venv/bin/python
elif [ -x ../k10-lab/.venv/bin/python ]; then
  demo_python=../k10-lab/.venv/bin/python
else
  demo_python=python3
fi
if ! "$demo_python" -c 'import serial' 2>/dev/null; then
  printf '请先在当前 Python 环境安装依赖：python3 -m pip install -r requirements.txt\n'
  exit 1
fi
if ! lsof -n -iTCP:8786 -sTCP:LISTEN >/dev/null 2>&1; then
  (for attempt in {1..30}; do
    if curl --noproxy '*' -fsS --max-time 1 http://127.0.0.1:8786/ >/dev/null 2>&1; then
      open http://127.0.0.1:8786/
      break
    fi
    sleep 0.2
  done) &
else
  open http://127.0.0.1:8786/
  exit 0
fi
exec "$demo_python" console_server.py --demo --http-port 8786 "$@"
