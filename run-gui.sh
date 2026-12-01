#!/bin/sh
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

PYTHON_GUI=""
for candidate in \
  "$PWD/.venv-catalog/bin/python" \
  "$HOME/Library/Application Support/G1AcqPlus/venv/bin/python" \
  "$(command -v python3 || true)"
do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    if "$candidate" -c "import tkinter" >/dev/null 2>&1; then
      PYTHON_GUI="$candidate"
      break
    fi
  fi
done

if [ -z "$PYTHON_GUI" ]; then
  printf '%s\n' "Не найден Python с поддержкой tkinter. Сначала подготовьте окружение G1AcqPlus или установите python-tk." >&2
  exit 1
fi

export PYTHONIOENCODING=utf-8:backslashreplace
export PYTHONUTF8=1
exec "$PYTHON_GUI" "$PWD/gui.py" "$@"
