#!/usr/bin/env bash
# scripts/tail_adopt.sh — adopt a pushed live tail on the production VM, fail-closed.
#
# scripts/tail_nightly.sh (on the Mac) rsyncs a finished tail folder to data/record/mhw-tail.incoming/.
# This job verifies it and swaps it in atomically:
#   1. TAIL.json must exist, carry status "ok" and the record id of the sealed vintage on the board;
#   2. every file must verify against TAIL_SHA256SUMS (a half-copied folder never goes live);
#   3. if the incoming tail is the one already live (same produced_at_utc), nothing happens;
#   4. otherwise the live folder becomes mhw-tail.prev (one-step rollback: swap the names back)
#      and the dashboard is restarted so Streamlit's caches pick the new tail up; the API keys
#      its cache on TAIL.json and needs no restart.
# Light and local — safe on the 4 GB box. Never touches data/record/mhw-d1f (the sealed record).
#
# Cron registration (add to /etc/cron.d/mhw; after the Mac push, before the PSL job):
#   0 15 * * * ubuntu cd /opt/iastate-ai/projects/mhw && bash scripts/tail_adopt.sh >> outputs/cron.log 2>&1
#
# Manual: bash scripts/tail_adopt.sh
# ---------------------------------------------------------------------------

set -euo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_DIR"

RECORD_ID="mhw-hobday-consecutive-20261103-icegap-d1f"
LIVE="$PROJECT_DIR/data/record/mhw-tail"
INCOMING="$PROJECT_DIR/data/record/mhw-tail.incoming"
PREV="$PROJECT_DIR/data/record/mhw-tail.prev"

log() { printf '[%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }
field() { python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get(sys.argv[2], ''))" "$1" "$2"; }

log "=== live tail adopt ==="
if [ ! -f "$INCOMING/TAIL.json" ]; then
    log "no incoming tail (nothing pushed) — live tail unchanged"; exit 0
fi
STATUS="$(field "$INCOMING/TAIL.json" status)"
RID="$(field "$INCOMING/TAIL.json" record_id)"
STAMP="$(field "$INCOMING/TAIL.json" produced_at_utc)"
THROUGH="$(field "$INCOMING/TAIL.json" through)"
if [ "$STATUS" != "ok" ] || [ "$RID" != "$RECORD_ID" ]; then
    log "REFUSED: incoming TAIL.json status='$STATUS' record_id='$RID' — live tail unchanged"; exit 1
fi
if [ -f "$LIVE/TAIL.json" ] && [ "$(field "$LIVE/TAIL.json" produced_at_utc)" = "$STAMP" ]; then
    log "incoming tail ($STAMP) is already live — nothing to do"; exit 0
fi
if ! (cd "$INCOMING" && sha256sum -c --quiet TAIL_SHA256SUMS); then
    log "REFUSED: TAIL_SHA256SUMS does not verify in $INCOMING — live tail unchanged"; exit 1
fi
n_sums="$(wc -l < "$INCOMING/TAIL_SHA256SUMS")"
n_files="$(find "$INCOMING" -type f ! -name TAIL_SHA256SUMS | wc -l)"
if [ "$n_sums" != "$n_files" ]; then
    log "REFUSED: $n_files files but $n_sums sums — live tail unchanged"; exit 1
fi

rm -rf "$PREV"
[ -d "$LIVE" ] && mv "$LIVE" "$PREV"
cp -a "$INCOMING" "$LIVE"            # copy, not move: the next rsync is incremental against incoming
chmod -R a-w "$LIVE"
log "adopted tail produced $STAMP, through $THROUGH ($n_files files verified); previous kept as mhw-tail.prev"

log "Restarting dashboard (clears Streamlit @st.cache_data) …"
docker compose restart dashboard
log "=== adopt complete ==="
