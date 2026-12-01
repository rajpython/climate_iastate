#!/usr/bin/env bash
# daily_refresh.sh — fetch the latest OISST source files, then restart Streamlit.
#
# HEATWAVE RECORD: sealed vintage #8 (D1F) + live tail (Col. Raj rulings 12 Oct and 1 Dec 2026).
# The board shows the sealed record mhw-hobday-consecutive-20261103-icegap-d1f, certified
# 1982-01-01 … 2026-08-31, staged read-only under data/record/mhw-d1f/, plus a provisional live
# tail from 1 Sep 2026 produced nightly on the Mac (scripts/tail_nightly.sh — the engine needs more
# memory than this VM has) and adopted here by scripts/tail_adopt.sh after a hash check. This job
# therefore does NOT run the state engine, aggregation or risk scoring; it only keeps collecting the
# NCEI per-day OISST source files (as ruled) and restarts the dashboard. The previous full script is
# in git history (commit 7403367).
#
# Designed to run via cron on the production VM while Docker Compose is up:
#
#   # /etc/cron.d/mhw  (14:00 UTC = ~15 min after OISST daily publish)
#   0 14 * * * ubuntu cd /opt/mhw && bash scripts/daily_refresh.sh >> outputs/cron.log 2>&1
#
# The fetch runs in the `api` container so the same Python environment is always used; it writes
# only the OISST cache under data/raw/ through the read-write bind-mount.
# ---------------------------------------------------------------------------

set -euo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"   # cron has minimal PATH

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_DIR"

TODAY="$(date -u +%Y-%m-%d)"
LOGDIR="${PROJECT_DIR}/outputs"

mkdir -p "$LOGDIR"

log() { printf '[%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }

log "=== MHW daily refresh — ${TODAY} ==="

# OISST inputs come from NCEI per-day files, appended to the cache (final, else preliminary;
# preliminary days upgraded to final when published). The cache is the authority: nothing is
# ever re-pulled from the PFEG aggregate, which is incomplete and serves superseded files.
log "Updating OISST inputs from NCEI per-day files …"
docker compose exec -T api mhw-update-ncei
END_DAY="$(docker compose exec -T api mhw-update-ncei --print-last-day | tr -d '\r')"
log "OISST cache holds every zone through ${END_DAY}. Heatwave record: vintage #8 (D1F) sealed to 2026-08-31; the live tail is produced on the Mac and adopted by tail_adopt.sh — no states, aggregates or risk are written here."

log "Restarting dashboard (clears Streamlit @st.cache_data) …"
docker compose restart dashboard

log "=== Refresh complete. Log saved to ${LOGDIR}/cron.log ==="
