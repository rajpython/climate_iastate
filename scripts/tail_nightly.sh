#!/usr/bin/env bash
# scripts/tail_nightly.sh — produce the live tail of the heatwave record and push it to the VM.
#
# RUN THIS LOCALLY (the Mac), NOT on the 4 GB Lightsail box: the D1F engine qualifies events over
# the whole 1982→today series per product, which needs more memory than the VM has. The VM only
# verifies and adopts what lands (scripts/tail_adopt.sh) — the same local-build + rsync split used
# for the bottom-state model rebuilds.
#
# What one run does (see src/mhw/tail.py):
#   1. verifies the 540 frozen inputs against vintage #8's manifest (any drift → stop);
#   2. appends the newest NCEI per-day OISST files (final, else preliminary; upgraded later);
#   3. fail-closed gates: SST at any of the 109 excluded cells → stop; OISST version change → stop;
#      a new domain-wide ice-outage day → flagged (not scored);
#   4. one detection run on the frozen code, policy and thresholds, which must reproduce the sealed
#      record over 1982-01-01 … 2026-08-31 (record-edge revisions listed, anything else → stop);
#   5. blank-ice census (Col. Raj ruling 1 Dec 2026: option A — scored as in the record, runs of
#      ≥ 5 days reported to admin), then an atomic publish to data/record/mhw-tail/.
#   Nothing is published, and nothing is pushed, unless every gate passes.
#
# Schedule on the Mac (crontab -e; Mac cron runs in LOCAL time — 08:15 CST = 14:15 UTC, ~30 min
# after NCEI's daily publish):
#   15 8 * * * cd /Users/rajpython/dev/climate_iastate && bash scripts/tail_nightly.sh >> outputs/tail_nightly.log 2>&1
#
# Manual: bash scripts/tail_nightly.sh            # NO_PUSH=1 to produce without pushing
# ---------------------------------------------------------------------------

set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_DIR"

RECORD_ID="mhw-hobday-consecutive-20261103-icegap-d1f"
TAIL_ROOT="${TAIL_ROOT:-$HOME/dev/d1f-scratch/tail/root}"            # mhw.tail init --root …
RELEASE="${RELEASE:-$PROJECT_DIR/data/derived/releases/$RECORD_ID}"   # sealed release (read only)
RECORD_DIR="${RECORD_DIR:-$PROJECT_DIR/data/record/mhw-d1f}"          # staged record (read only)
PUBLISH_DIR="${PUBLISH_DIR:-$PROJECT_DIR/data/record/mhw-tail}"
ENGINE_PYTHON="${ENGINE_PYTHON:-$HOME/dev/d1f-env/.venv/bin/python}"  # pinned env for the engine
BOARD_PYTHON="${BOARD_PYTHON:-$PROJECT_DIR/.venv/bin/python}"          # driver (board env)
[ -x "$BOARD_PYTHON" ] || BOARD_PYTHON="$HOME/dev/climate_iastate/.venv/bin/python"
LOOKBACK_DAYS="${LOOKBACK_DAYS:-60}"
VM="${VM:-ubuntu@3.137.98.10}"
VM_DIR="${VM_DIR:-/opt/iastate-ai/projects/mhw}"
# Key for the push. cron has no ssh-agent and ~/.ssh/config maps Host * to a different key, so the
# 2026-12-01 14:25Z cron push failed "Permission denied (publickey)"; name the Lightsail key explicitly.
SSH_KEY="${SSH_KEY:-$HOME/.ssh/LightsailDefaultKey-us-east-2.pem}"

log() { printf '[%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }

log "=== heatwave live tail — $(date -u +%Y-%m-%d) ==="
for p in "$TAIL_ROOT/ROOT.json" "$RELEASE/records/SEAL.json" "$RECORD_DIR/RECORD.json" "$ENGINE_PYTHON" "$BOARD_PYTHON"; do
    [ -e "$p" ] || { log "ERROR: missing $p"; exit 2; }
done

set +e
PYTHONPATH="$PROJECT_DIR/src" "$BOARD_PYTHON" -m mhw.tail run \
    --root "$TAIL_ROOT" --release "$RELEASE" --record "$RECORD_DIR" --publish "$PUBLISH_DIR" \
    --lookback-days "$LOOKBACK_DAYS" --blank-rule record --python "$ENGINE_PYTHON"
rc=$?
set -e
if [ "$rc" -ne 0 ]; then
    log "TAIL STOPPED (exit $rc) — nothing published, nothing pushed. See $TAIL_ROOT/LAST_STOP.json"
    exit "$rc"
fi

STATUS="$(python3 -c "import json;print(json.load(open('$PUBLISH_DIR/TAIL.json'))['status'])")"
THROUGH="$(python3 -c "import json;print(json.load(open('$PUBLISH_DIR/TAIL.json')).get('through'))")"
log "tail published: status=$STATUS through=$THROUGH"
(cd "$PUBLISH_DIR" && shasum -a 256 -c --quiet TAIL_SHA256SUMS) || { log "ERROR: TAIL_SHA256SUMS does not verify"; exit 3; }

# Runs of ≥ 5 consecutive region-wide blank-ice days are reported to admin by handoff (ruling §2),
# one note per run. A ledger of already-reported runs (zone,start) lives beside the run root, so the
# reminder names only runs that are NEW tonight; an open run that merely extends is not re-reported.
LEDGER="$TAIL_ROOT/reported_blank_runs.csv"
NEW_RUNS="$(python3 - "$PUBLISH_DIR/blank_runs.csv" "$LEDGER" <<'EOF'
import csv, os, sys
runs = [r for r in csv.DictReader(open(sys.argv[1])) if int(r["days"]) >= 5]
seen = set()
if os.path.exists(sys.argv[2]):
    seen = {(r["zone"], r["start"]) for r in csv.DictReader(open(sys.argv[2]))}
new = [r for r in runs if (r["zone"], r["start"]) not in seen]
for r in new:
    print(f"{r['zone']} {r['start']}..{r['end']} ({r['days']} d)")
if new:
    with open(sys.argv[2], "a") as f:
        if not seen:
            f.write("zone,start,first_seen_end\n")
        for r in new:
            f.write(f"{r['zone']},{r['start']},{r['end']}\n")
EOF
)"
if [ -n "$NEW_RUNS" ]; then
    log "NOTE: NEW blank-ice run(s) of >= 5 days — one handoff to admin each:"
    printf '%s\n' "$NEW_RUNS" | while IFS= read -r line; do log "    $line"; done
fi

if [ "${NO_PUSH:-0}" = "1" ]; then
    log "NO_PUSH=1 — not pushing"; exit 0
fi

# Push to a staging folder on the VM; scripts/tail_adopt.sh (VM cron) verifies the sums and swaps it
# in atomically, so the live board never reads a half-copied tail. AppleDouble files excluded.
log "Pushing to $VM:$VM_DIR/data/record/mhw-tail.incoming/ …"
rsync -az --delete --exclude '._*' --exclude '.DS_Store' \
    -e "ssh -i $SSH_KEY -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=30" \
    "$PUBLISH_DIR/" "$VM:$VM_DIR/data/record/mhw-tail.incoming/"
log "=== Push complete (through $THROUGH). Adoption on the VM at its next tail_adopt run. ==="
