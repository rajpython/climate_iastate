# Runbook — live board to vintage #8 (D1F) with the nightly live tail

Branch `feat/board-d1f-tail`; the commit deployed to the VM is `298c5dc5aa721f8976e903b5d28d838fbbe47d76` (base = prod `c6464cf`). Later commits on the branch add only this runbook and the Mac-side nightly script's interpreter fallback; `src/`, `config/` and `docs/` served by the images are identical.
Nothing below touches the sealed release (`data/derived/releases/…`) or the current prod record
(`data/record/mhw-d1`, kept for rollback). Every step is a command for Col. Raj to run; the deploy
uses the derivative-image pattern (COPY only, no network, no pip), as the D1 deploy did.

Preconditions (done on the Mac, 1 Dec 2026):
- `data/record/mhw-d1f/` staged from the sealed release: 54,584 release files hash-verified against
  `records/MANIFEST.tsv` + 12 board-derived risk files; `RECORD_SHA256SUMS` sha256 `fe18c931…`, 54,599 lines.
- `data/record/mhw-tail/` published by the rehearsal (through 2026-11-28, status ok, 1,036 files,
  `TAIL_SHA256SUMS` verified).
- Admin has the pin record (`dashboard-to-admin-20261201-03-PIN-RECORD-…`) and must confirm it
  before step 3 (note 05 §4: "Send the pin record with hashes before go-live; I verify … then you go live").

```
VM=ubuntu@3.137.98.10
DIR=/opt/iastate-ai/projects/mhw
```

## 1. Mac → VM: code bundle and data (no service change)

`data/record/` on the VM must be writable by `ubuntu` (the adopt job creates folders there; the sealed folders inside stay `a-w`):
```
! ssh ubuntu@3.137.98.10 'cd /opt/iastate-ai/projects/mhw/data && sudo chown ubuntu:ubuntu record && chmod u+w record && mkdir -p record/mhw-d1f record/mhw-tail.incoming && ls -ld record record/*'
```

```
! git -C ~/dev/climate_board_d1f bundle create ~/board-d1f.bundle c6464cf..feat/board-d1f-tail && git -C ~/dev/climate_board_d1f bundle verify ~/board-d1f.bundle
! scp ~/board-d1f.bundle ubuntu@3.137.98.10:~/board-d1f.bundle
! rsync -az --progress --exclude '._*' --exclude '.DS_Store' ~/dev/climate_board_d1f/data/record/mhw-d1f/ ubuntu@3.137.98.10:/opt/iastate-ai/projects/mhw/data/record/mhw-d1f/
! rsync -az --exclude '._*' --exclude '.DS_Store' ~/dev/climate_board_d1f/data/record/mhw-tail/ ubuntu@3.137.98.10:/opt/iastate-ai/projects/mhw/data/record/mhw-tail.incoming/
```
(~1.6 GB for the record; ~80 MB for the tail.)

## 2. VM: verify the data before anything reads it

```
! ssh ubuntu@3.137.98.10 'cd /opt/iastate-ai/projects/mhw/data/record/mhw-d1f && sha256sum -c --quiet RECORD_SHA256SUMS && echo RECORD OK $(wc -l < RECORD_SHA256SUMS) && find . -name "._*" | wc -l && chmod -R a-w . && sha256sum RECORD_SHA256SUMS'
! ssh ubuntu@3.137.98.10 'cd /opt/iastate-ai/projects/mhw/data/record/mhw-tail.incoming && sha256sum -c --quiet TAIL_SHA256SUMS && echo TAIL OK $(wc -l < TAIL_SHA256SUMS)'
```
Expect `RECORD OK 54599`, `0` AppleDouble files, `fe18c931…`, and `TAIL OK 1036`. Stop if not.

## 3. VM: code, images, smoke test, go live

Save this as `~/d1f-step3.sh` on the VM (or paste it in one ssh session) and run `bash ~/d1f-step3.sh`:

```
set -euo pipefail
cd /opt/iastate-ai/projects/mhw
NEW=298c5dc5aa721f8976e903b5d28d838fbbe47d76
T=D1F$(date -u +%Y%m%dT%H%M%SZ); echo "== tag $T"
git bundle verify ~/board-d1f.bundle
git fetch -q ~/board-d1f.bundle feat/board-d1f-tail
test "$(git rev-parse FETCH_HEAD)" = "$NEW"
git merge --ff-only -q "$NEW" && git log --oneline -1
echo "== rollback tags"; docker tag mhw-api:latest "mhw-api:pre-d1f-$T"; docker tag mhw-dashboard:latest "mhw-dashboard:pre-d1f-$T"
echo "== derivative images (src + config + docs; no network)"
B="d1f-build-$T"; mkdir "$B"; git archive "$NEW" src config docs | tar -x -C "$B"
printf 'FROM mhw-api:pre-d1f-%s\nCOPY src/ /app/src/\nCOPY config/ /app/config/\nCOPY docs/ /app/docs/\n' "$T" > "$B/Dockerfile.api"
printf 'FROM mhw-dashboard:pre-d1f-%s\nCOPY src/ /app/src/\nCOPY config/ /app/config/\nCOPY docs/ /app/docs/\n' "$T" > "$B/Dockerfile.dashboard"
( cd "$B" && DOCKER_BUILDKIT=0 docker build -q --network none -f Dockerfile.api -t "mhw-api:d1f-$T" . && DOCKER_BUILDKIT=0 docker build -q --network none -f Dockerfile.dashboard -t "mhw-dashboard:d1f-$T" . )
echo "== adopt the tail (verify + swap; no restart yet because the old dashboard image ignores it)"
bash scripts/tail_adopt.sh || true
echo "== smoke test against the staged record + tail (read-only mount)"
docker run --rm --network none -v "$PWD/data:/app/data:ro" "mhw-api:d1f-$T" python -c "
from mhw import record
print('record', record.RECORD_ID, 'tail through', record.tail_through())
d = record.load_zone('sebs'); print('sebs rows', len(d), 'last', d.date.max().date(), 'sealed hatched', int(d[d.source==\"sealed\"].hatched.sum()), 'tail rows', int((d.source==\"tail\").sum()))
import api.main
from api.routes_states import get_daily_states
from datetime import date
r = get_daily_states('sebs', start=date(2016, 6, 15), end=date(2016, 6, 15))[0]; print('api sebs 2016-06-15', r.area_frac, r.eligible, r.source)
r = get_daily_states('sebs', start=date(2026, 9, 1), end=date(2026, 9, 1))[0]; print('api sebs 2026-09-01', r.area_frac, r.eligible, r.source)
"
docker run --rm --network none -v "$PWD/data:/app/data:ro" "mhw-dashboard:d1f-$T" python -c "
import dashboard.pages.operational, dashboard.pages.historical, dashboard.components.mhw_record_ui as ui
print('pages import OK;', ui.as_of_text())" 2>&1 | grep -v 'No runtime found'
echo "== go live"
docker tag "mhw-api:d1f-$T" mhw-api:latest; docker tag "mhw-dashboard:d1f-$T" mhw-dashboard:latest
docker compose up -d --no-build api dashboard
sleep 20; curl -sf http://localhost:8000/health || true
echo "GO-LIVE UTC $(date -u +%Y-%m-%dT%H:%M:%SZ)  T=$T"
```
Expected smoke output: `sebs rows 16403 last 2026-11-28 sealed hatched 171 tail rows 89`,
`api sebs 2016-06-15 0.1065 False sealed`, `api sebs 2026-09-01 <value> True tail`,
`pages import OK; as of 28 November 2026 (live tail, provisional)`.

Then from the Mac:
```
! curl -s https://marine.iastate.ai/api/v1/record | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['record_id'], d['tail']['through'], d['tail']['status'])"
```
and open https://marine.iastate.ai/marine_heatwaves — banner "vintage #8 (D1F), certified to 31 August 2026 … through 28 November 2026 … live tail".
Report the printed `GO-LIVE UTC` to me; it goes into the pin record addendum for admin.

## 4. Crons

VM (adopt the tail every day after the Mac push; keep the existing 14:00 daily_refresh):
```
! ssh ubuntu@3.137.98.10 'echo "0 15 * * * ubuntu cd /opt/iastate-ai/projects/mhw && bash scripts/tail_adopt.sh >> outputs/cron.log 2>&1" | sudo tee -a /etc/cron.d/mhw && sudo cat /etc/cron.d/mhw'
```
Mac (produce + push the tail; 08:15 CST = 14:15 UTC, ~30 min after NCEI publishes). Add to `crontab -e`:
```
15 8 * * * cd /Users/rajpython/dev/climate_board_d1f && bash scripts/tail_nightly.sh >> /Users/rajpython/dev/climate_iastate/outputs/tail_nightly.log 2>&1
```
(The path moves to `~/dev/climate_iastate` once the branch is merged there.) Dry run first, no push:
```
! cd ~/dev/climate_board_d1f && NO_PUSH=1 bash scripts/tail_nightly.sh
```
The Mac must be awake at 08:15 (System Settings → Energy, or `caffeinate`); a missed night is caught up by the next run (60-day look-back, never-shrink).

## 5. Rollback (one command each)

```
! ssh ubuntu@3.137.98.10 'cd /opt/iastate-ai/projects/mhw && T=<tag from step 3> && docker tag mhw-api:pre-d1f-$T mhw-api:latest && docker tag mhw-dashboard:pre-d1f-$T mhw-dashboard:latest && git checkout c6464cf -- scripts/daily_refresh.sh && docker compose up -d --no-build api dashboard'
```
The old images read `data/record/mhw-d1` (untouched) and ignore `mhw-tail`. Remove the `tail_adopt` cron line if rolling back for more than a day.

## 6. Not in this runbook

Licence (unstated; nothing on the board says one). Vintage #9 / registered extension (amendment draft with admin). NSIDC G10016 check (option C; after go-live).
