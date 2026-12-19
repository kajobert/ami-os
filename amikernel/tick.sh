#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
export PYTHONPATH="$ROOT_DIR${PYTHONPATH:+:$PYTHONPATH}"

exec 9>/tmp/amios-tick.lock
flock -n 9 || exit 0

python3 -c "from amikernel.runner import run_tick; import json; print(json.dumps(run_tick()))"
