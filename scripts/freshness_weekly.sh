#!/usr/bin/env bash
# scripts/freshness_weekly.sh — weekly data-freshness check (config/freshness.yml → mhw-freshness-check).
# Writes data/derived/ops/freshness.{json,md} (the JSON is served at /api/v1/freshness) and appends
# a one-line summary + any BEHIND rows to the log. Exit 1 when something is BEHIND.
#
# VM (ubuntu crontab; runs inside the api container, board = local API):
#   45 15 * * 1 cd /opt/iastate-ai/projects/mhw && bash scripts/freshness_weekly.sh >> outputs/cron.log 2>&1
# Mac (user crontab; board = public API; local-only layers are SKIPPED here):
#   45 8 * * 1 cd /Users/rajpython/dev/climate_board_d1f && bash scripts/freshness_weekly.sh >> /Users/rajpython/dev/climate_iastate/outputs/freshness.log 2>&1
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; PROJECT_DIR="$(dirname "$SCRIPT_DIR")"; cd "$PROJECT_DIR"
log() { printf '[%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }
if [ -d /opt/iastate-ai/projects/mhw ] && command -v docker >/dev/null; then
    log "freshness check (VM, inside api container)"
    # python -m, not the console script: derivative images COPY src/ without reinstalling entry points
    docker compose exec -T api python -m mhw.ops.freshness --board-url http://localhost:8000 > /tmp/freshness.md; rc=$?
else
    VENV="${VENV:-$PROJECT_DIR/.venv/bin}"; [ -x "$VENV/mhw-freshness-check" ] || VENV="$HOME/dev/climate_iastate/.venv/bin"
    log "freshness check (Mac, board = public API)"
    PYTHONPATH="$PROJECT_DIR/src" "$VENV/mhw-freshness-check" > /tmp/freshness.md; rc=$?
fi
sed -n '3p' /tmp/freshness.md | sed 's/^/    /'
grep -E '^\| \*\*(BEHIND|UNKNOWN)\*\*' /tmp/freshness.md | cut -c1-200 | sed 's/^/    /'
[ "$rc" -eq 0 ] && log "freshness: nothing BEHIND" || log "freshness: BEHIND layers present (see above) — act per docs/operations/maintenance_calendar.md"
exit "$rc"
