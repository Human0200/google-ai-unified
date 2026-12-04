#!/bin/sh
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

PYTHON_WEB=""
for candidate in \
  "$(command -v python3 || true)" \
  "$PWD/.venv-catalog/bin/python" \
  "$HOME/Library/Application Support/G1AcqPlus/venv/bin/python"
do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    PYTHON_WEB="$candidate"
    break
  fi
done

if [ -z "$PYTHON_WEB" ]; then
  printf '%s\n' "Не найден Python 3.10+." >&2
  exit 1
fi

export PYTHONIOENCODING=utf-8:backslashreplace
export PYTHONUTF8=1
exec "$PYTHON_WEB" "$PWD/web_ui.py" "$@"
