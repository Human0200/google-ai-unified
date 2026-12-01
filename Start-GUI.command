#!/bin/zsh
set -euo pipefail
cd "${0:A:h}"
exec /bin/sh "$PWD/run-gui.sh"
