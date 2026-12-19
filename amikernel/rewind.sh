#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <target_tick_seq>" >&2
    exit 2
fi

TARGET_SEQ="$1"
DSN="${AMI_DB_DSN:-dbname=amios}"
psql "$DSN" -v ON_ERROR_STOP=1 -c "SELECT vgl.rewind_to_tick(${TARGET_SEQ}::bigint);"
