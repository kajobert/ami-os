#!/usr/bin/env bash
set -euo pipefail

# Idempotent 1-command Clean Genesis bootstrap for AMI-OS
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
DSN="${AMI_DB_DSN:-dbname=amios}"
STATE_DIR="${AMI_STATE_DIR:-/var/lib/ami-os}"

mkdir -p "$STATE_DIR"/{gen,stage,data} 2>/dev/null || true
chmod 0755 "$STATE_DIR" "$STATE_DIR/gen" "$STATE_DIR/stage" "$STATE_DIR/data" 2>/dev/null || true

psql "$DSN" -v ON_ERROR_STOP=1 -f "$ROOT_DIR/sql/schema.sql"
psql "$DSN" -v ON_ERROR_STOP=1 -f "$ROOT_DIR/sql/functions.sql"
psql "$DSN" -v ON_ERROR_STOP=1 -f "$ROOT_DIR/sql/homeostasis_shadow.sql"
psql "$DSN" -v ON_ERROR_STOP=1 -f "$ROOT_DIR/sql/seeds/genesis_seed.sql"

GIT_SHA="$(git -C "$ROOT_DIR" rev-parse --short HEAD 2>/dev/null || echo 'genesis')"
psql "$DSN" -v ON_ERROR_STOP=1 -c "UPDATE vgl.kernel_state SET git_sha = '$GIT_SHA', last_tick_at = COALESCE(last_tick_at, now()) WHERE id = 1;"

echo "AMI-OS Clean Genesis bootstrap complete (git_sha=$GIT_SHA, state_dir=$STATE_DIR)"
