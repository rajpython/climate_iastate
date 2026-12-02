#!/usr/bin/env bash
# scripts/rebuild_mom6_release.sh — rebuild EVERY MOM6 NEP10k-derived product from 1993 after a
# release change (see docs/change_notes/2026-12-mom6-hindcast-release-r20260701.md). Bering10K,
# observed and OISST products are NOT rebuilt here (unchanged inputs); use rebuild_bottom_models.sh
# for the full set.
#
# RUN LOCALLY (not on the 4 GB VM). Expects the pinned release files mirrored under
# data/raw/mom6_nep/ (sources.py prefers them over OPeNDAP; PSL rate-limits with HTTP 429).
#
# Usage:  END=2025 bash scripts/rebuild_mom6_release.sh
# Products rebuilt (data/derived/cold_pool/ and data/derived/ocean_health/):
#   coldpool_model_mom6_nep_<region>[_monthly].parquet   sebs nbs slope (+monthly) goa wgoa egoa ai ai_* chukchi beaufort
#   survey_replicate[_annual]_mom6_nep_<region>.parquet  sebs nbs slope goa wgoa egoa ai ai_*
#   kriged_area_mom6_nep_<sebs|nbs>.parquet
#   oceanhealth_<salinity|oxygen|ph>_mom6_nep_<region>.parquet  (salinity: sebs nbs goa ai; oxygen/ph: sebs nbs)
#   shelf-surface diagnostic (OISST; re-run so the Arctic surface-minus-bottom series spans the new model years)
#   depth_profile_arctic.parquet (fixed 2014–2024 Jul–Sep climatology; window unchanged, inputs re-read)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; PROJECT_DIR="$(dirname "$SCRIPT_DIR")"; cd "$PROJECT_DIR"
VENV="${VENV:-$HOME/dev/climate_iastate/.venv/bin}"
export PYTHONPATH="$PROJECT_DIR/src"
END="${END:-2025}"
# Phase control: SKIP_OCEANHEALTH=1 runs the temperature products only (needs btm_temp);
# ONLY_OCEANHEALTH=1 runs just the ocean-health products (needs sob/btm_o2/btm_htotal).
SKIP_OH="${SKIP_OCEANHEALTH:-0}"; ONLY_OH="${ONLY_OCEANHEALTH:-0}"
log() { printf '[%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }

for f in btm_temp sob btm_o2 btm_htotal; do
    ls data/raw/mom6_nep/${f}.nep.full.hcast.monthly.regrid.*.nc >/dev/null 2>&1 \
        && log "local mirror: $f" || log "NOTE: no local mirror for $f (will use OPeNDAP)"
done
"$VENV/python" -c "from mhw.bottom.sources import MOM6_NEP, MOM6_RELEASE; print('release', MOM6_RELEASE); print('btm_temp ->', MOM6_NEP.opendap_url)"

log "=== MOM6 rebuild, release per sources.py, end=${END} (skip_oh=$SKIP_OH only_oh=$ONLY_OH) ==="
if [ "$ONLY_OH" != "1" ]; then
for region in sebs nbs slope; do
    log "[mom6_nep/${region}] annual + monthly + survey replicate"
    "$VENV/mhw-build-coldpool-model" --source mom6_nep --region "$region" --end "$END" || log "WARN annual $region"
    "$VENV/mhw-build-coldpool-model" --source mom6_nep --region "$region" --end "$END" --monthly || log "WARN monthly $region"
    "$VENV/mhw-build-survey-replicate" --source mom6_nep --region "$region" || log "WARN replicate $region"
done
for region in goa wgoa egoa ai ai_west ai_central ai_east; do
    log "[mom6_nep/${region}] annual + survey replicate"
    "$VENV/mhw-build-coldpool-model" --source mom6_nep --region "$region" --end "$END" || log "WARN annual $region"
    "$VENV/mhw-build-survey-replicate" --source mom6_nep --region "$region" || log "WARN replicate $region"
done
for region in chukchi beaufort; do
    log "[mom6_nep/${region}] annual (model-only)"
    "$VENV/mhw-build-coldpool-model" --source mom6_nep --region "$region" --end "$END" || log "WARN annual $region"
done
for region in sebs nbs; do
    log "[mom6_nep/${region}] kriged cold-pool area"
    "$VENV/mhw-build-kriged-area" --source mom6_nep --region "$region" || log "WARN kriged $region"
done
fi
if [ "$SKIP_OH" != "1" ]; then
for region in sebs nbs goa ai; do
    log "[ocean-health salinity/${region}]"
    "$VENV/mhw-build-ocean-health" --variable salinity --source mom6_nep --region "$region" --start 1993 --end "$END" || log "WARN salinity $region"
done
for region in sebs nbs; do
    for v in oxygen ph; do
        log "[ocean-health ${v}/${region}]"
        "$VENV/mhw-build-ocean-health" --variable "$v" --source mom6_nep --region "$region" --start 1993 --end "$END" || log "WARN $v $region"
    done
done
fi
if [ "$ONLY_OH" != "1" ]; then
for region in sebs nbs goa chukchi beaufort; do
    log "[oisst shelf-surface/${region}]"
    "$VENV/mhw-build-shelf-surface" --region "$region" || log "WARN shelf-surface $region"
done
log "[arctic] depth profile (fixed 2014-2024 window)"
"$VENV/mhw-build-arctic-profile" || log "WARN arctic profile"
fi

log "=== done. Summary of MOM6 product year ranges ==="
"$VENV/python" - <<'EOF'
import glob, pandas as pd
for p in sorted(glob.glob("data/derived/cold_pool/*mom6_nep*.parquet") + glob.glob("data/derived/ocean_health/*mom6_nep*.parquet")):
    d = pd.read_parquet(p)
    yr = d["year"] if "year" in d.columns else None
    print(f"{p.split('/')[-1]:55s} rows {len(d):6d}", f"years {int(yr.min())}..{int(yr.max())}" if yr is not None and len(yr) else "")
EOF
cat <<EOF

Push to the VM (after review):
  rsync -avz data/derived/cold_pool/ ubuntu@3.137.98.10:/opt/iastate-ai/projects/mhw/data/derived/cold_pool/
  rsync -avz data/derived/ocean_health/ ubuntu@3.137.98.10:/opt/iastate-ai/projects/mhw/data/derived/ocean_health/
  rsync -avz data/derived/depth_profile_arctic.parquet ubuntu@3.137.98.10:/opt/iastate-ai/projects/mhw/data/derived/
EOF
