#!/bin/zsh
set -e
SONALORE_DIR="${0:A:h}"
"$SONALORE_DIR/.venv/bin/python" "$SONALORE_DIR/scripts/run_classroom_candidate.py" "$@"
