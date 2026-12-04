#!/bin/sh
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

PORT="${UNIFIED_WEB_PORT:-8790}"

if [ "${1:-}" = "--pull" ]; then
  git pull --ff-only origin main
fi

if command -v lsof >/dev/null 2>&1; then
  PIDS="$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)"
  if [ -n "$PIDS" ]; then
    echo "Останавливаю текущий сервер на порту $PORT (PID: $PIDS)..."
    kill $PIDS 2>/dev/null || true
    sleep 1
  fi
fi

mkdir -p work
UNIFIED_NO_BROWSER=1 nohup sh "$PWD/run-web.sh" > "$PWD/work/web_ui.log" 2>&1 &
sleep 1

if command -v lsof >/dev/null 2>&1 && lsof -tiTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Сервер обновлён и запущен: http://127.0.0.1:$PORT/"
else
  echo "Проверьте лог: $PWD/work/web_ui.log" >&2
  exit 1
fi
