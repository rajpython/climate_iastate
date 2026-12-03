# Maintenance calendar — keeping marine.iastate.ai current

Two kinds of data feed the board. **Scheduled** layers are refreshed by cron and only need watching.
**Irregular** layers are published by their providers once a year or per release, on no fixed date;
those need a reminder, a check, and a hand (or a script) to pull them in. The reminder is
`mhw-freshness-check` (registry `config/freshness.yml`), which compares every layer with its
upstream source and reports CURRENT / BEHIND / UNREACHABLE; it runs weekly on the VM (served at
`/api/v1/freshness`) and on the Mac. A BEHIND line is the cue to run that layer's action below.
The served JSON is a dated snapshot: `checked_at_utc` is when it was taken, `schedule` and
`next_scheduled_utc` say when the next one is due. The daily data jobs do not re-run it, so a
layer that moved after the snapshot (AO at 15:05 UTC, say) reads one step behind until Monday;
a `checked_at_utc` older than the previous `next_scheduled_utc` means the weekly job did not run.

## 1. Scheduled (cron) — watch only

| Layer | Where / when (UTC) | What runs | Watch for |
|---|---|---|---|
| OISST heatwave tail | Mac 14:15 (08:15 CST) produce + push; VM 15:00 adopt | `scripts/tail_nightly.sh`, `scripts/tail_adopt.sh` | `outputs/tail_nightly.log`, VM `outputs/cron.log`; `/api/v1/record` tail.through should be NCEI's newest day. Mac must be awake. |
| AO, PDO | VM 15:05 daily | `scripts/monthly_indices_refresh.sh` | PDO flips to the previous month within a day of PSL (5th–10th) |
| PSL MHW outlook | VM 15:30 daily | `scripts/psl_mhw_refresh.sh` | new initialization in the first week of each month |
| NCEI daily fetch + restart | VM 14:00 daily | `scripts/daily_refresh.sh` | — |
| AFSC cold pool, survey catch | VM 2nd of month 16:00 | `scripts/bottom_state_refresh.sh` | new survey year appears Aug–Oct; WARN lines in cron.log mean a schema change upstream |
| Freshness check | VM Mon 15:45; Mac Mon 08:45 CST | `scripts/freshness_weekly.sh` | any BEHIND line |

## 2. Irregular — the checker reminds, a person or script acts

| Month | Expect | Layer | Action when BEHIND |
|---|---|---|---|
| Aug–Oct | AFSC posts the summer survey (coldpool package release; EBS/NBS every year, GOA odd years, AI even years) | `afsc_coldpool_*`, `coldpool_package_release` | monthly cron picks data up; **read the release notes** — a renamed column (v3.6-1: `SUBAREA`→`AREA_NAME`) silently stalls the fetch; fix `src/mhw/bottom/regions.py` / `src/mhw/fetch/coldpool.py`, bump the constant in `freshness.yml` |
| Late Sep | Crab Plan Team; AKFIN crab tables refreshed | `econ_safe_crab` | AKFIN export run (runbook §3) |
| Oct–Dec | NOAA FOSS adds last year's commercial landings | `foss_landings` | `docker compose exec -T api mhw-fetch-landings-foss && docker compose restart dashboard` |
| Mid-Nov | Groundfish Economic SAFE for the December NPFMC meeting; AKFIN tables refreshed (2026 edition: tables to 2025; exported by the board 2 Dec 2026; AKFIN report pages then read "Data last refreshed: September 15, 2026") | `econ_safe_groundfish` | AKFIN export run (runbook §3): headless-browser export of 22 CSVs, `mhw-ingest-econ-safe`, rsync, VM ingest, restart; update the Economic SAFE guide coverage line |
| Any | CEFI MOM6 NEP10k new hindcast release (r20250912 Sep 2025, r20260701 Jul 2026) | `mom6_nep_release` | **never splice**: run `docs/reviews/mom6_release_compare.py`, decide, `scripts/rebuild_mom6_release.sh`, change note under `docs/change_notes/`, rsync, deploy |
| Any | Bering10K ACLIM hindcast extended | `bering10k_hindcast` | `END=<year> bash scripts/rebuild_bottom_models.sh` locally, rsync (runbook §2) |
| Any (~1 yr after survey) | NCEI survey-CTD accession gains a year or a version | `survey_ctd_*` | `mhw-fetch-survey-ctd --region …` locally, verify coordinates (AI 2024 file is mislabelled EBS), rsync, restart |
| Monthly, 1st–3rd | NCEI month directory not yet created | `oisst_tail` | nothing: the fetch treats a missing month as empty (fixed 2 Dec 2026) |

## 3. Annual housekeeping (no data)

- **January:** rotate `data/raw/akfin_exports/` (previous vintage into `vintage-<year>/`), prune
  `d1f-build-*` directories and `pre-*` image tags older than the last two deploys on the VM,
  confirm Let's Encrypt renewal in the Traefik log.
- **After every deploy:** run `python -m mhw.ops.freshness --board-url http://localhost:8000` inside the api
  container (derivative images do not reinstall console scripts) so `/api/v1/freshness` reflects the new code; re-read the auditor prompt in `docs/reviews/` if an outside check is due.

## 4. How the reminder works

`mhw-freshness-check` probes each layer's upstream (NCEI listing, CPC/PSL CSVs, AFSC `.rda` files,
FOSS API, AKFIN page items, CEFI data index, GitHub releases, PMEL OPeNDAP, NCEI accession listings)
and the board's own API or parquet, then classifies. Output: `data/derived/ops/freshness.json` (API)
and `freshness.md` (human). Exit status 1 when anything is BEHIND, so a cron mail or log grep is
enough to notice. UNREACHABLE means the upstream could not be read from that host (AKFIN is blocked
on some networks) and is not evidence of staleness; the other host's run usually covers it.

Install (both hosts; see `scripts/freshness_weekly.sh` header for the exact crontab lines).
