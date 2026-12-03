# Change note — MOM6 NEP10k model data rebuilt on CEFI hindcast release r20260701

**Status: APPLIED — live on marine.iastate.ai since 2026-12-03 03:17 UTC** (deployment tag D1F20261203T031659Z; previous images kept as pre-D1F20261203T031659Z).
**Affects:** every panel labelled "MOM6 NEP10k" (modelled bottom temperature, modelled cold pool,
survey-replicated model validation, modelled bottom salinity, the Arctic bottom-state page).
**Does not affect:** the marine-heatwave record and tail, every observed (survey) series, the
Bering10K ROMS model series, commercial landings, and the economics pages.

## What changed

The board's MOM6 NEP10k panels are built from NOAA GFDL's CEFI MOM6-COBALT-NEP10k v1.0 hindcast,
a physics simulation of the Northeast Pacific that GFDL publishes in dated releases. Until this
change the board used release **r20250912**, which covers January 1993 to June 2025. GFDL has since
published release **r20260701**, which covers January 1993 to December 2025. The board now uses
r20260701 for every MOM6-derived product, rebuilt from 1993.

## Why the whole series was rebuilt rather than extended

The new release is not the old one with six months added. We compared the two releases on the same
months and the same grid cells (identical 815 × 341 grid) before adopting it. On overlapping Julys
the bottom temperature differs by about 0.1 °C on average over the Bering shelf, with individual
cells differing by up to about 2 °C; over the Gulf of Alaska by 0.01–0.04 °C on average; and in the
Chukchi by 0.15–0.5 °C on average with individual cells differing by up to 12 °C. GFDL has not, as
of this note, published what was changed between the releases. Splicing the new months onto the old
series would have put a hidden step at mid-2025, exactly where readers look. Rebuilding from 1993
keeps every MOM6 series internally consistent; the cost is that the numbers move slightly
everywhere. A script that reproduces the comparison from public data is kept at
`docs/reviews/mom6_release_compare.py`.

## What readers will see

- MOM6 series that stopped at 2024 (Bering shelf cold pool and bottom temperature, modelled bottom
  salinity, Arctic summer surface-minus-bottom comparison) now reach 2025. Those products use the
  July field, which the old release did not contain for 2025.
- Every MOM6 value back to 1993 may differ slightly from what the board showed before this date.
  Interannual patterns and the model-versus-survey comparisons are not materially changed, but
  individual years, especially in the Chukchi, can move by more than the typical amount above.
- Model-versus-survey validation statistics (bias, correlation, survey-replicated means) are
  recomputed on the new release and may differ in the second decimal place.
- The modelled bottom salinity and oxygen series now span 1993–2025 everywhere (they previously
  began in 2008, 2010 or 2015, the years for which they had been built); the survey-matched
  comparisons are unchanged in scope. Modelled pH likewise now spans 1993–2025 (was 2015–2024).
- The source line on each affected page and the API `source` field now read "hindcast release
  r20260701, 1993-01..2025-12". *Correction (3 December 2026, independent auditor finding): the
  modelled-salinity API (`/api/v1/ocean-health/modelled`) and the Arctic page footer omitted the
  release identifier in the 03:17 UTC deployment; both now draw it from the single pinned constant
  in `src/mhw/bottom/sources.py` and carry it from the next deployment.*

## Measured shifts in the board's own products (rebuild of 2 December 2026, r20260701 vs r20250912, overlapping years)

| Product | Mean absolute change | Largest single-year change |
|---|---|---|
| SEBS modelled mean bottom temperature (July, shelf) | 0.10 °C | 0.17 °C |
| SEBS modelled cold-pool area ≤ 2 °C (shelf domain) | 9,100 km² | 19,400 km² |
| SEBS kriged (survey-footprint) cold-pool area ≤ 2 °C | 7,900 km² | 17,700 km² |
| NBS modelled mean bottom temperature | 0.15 °C | 0.40 °C |
| GOA modelled mean bottom temperature | 0.10 °C | 1.04 °C |
| AI modelled mean bottom temperature | 0.04 °C | 0.23 °C |
| Chukchi modelled mean bottom temperature | 0.20 °C | 1.01 °C |
| Beaufort modelled mean bottom temperature | 0.45 °C | 1.71 °C |
| Survey-replicated model bias, SEBS / GOA / AI | 0.06 / 0.03 / 0.02 °C | 0.11 / 0.06 / 0.04 °C |

Observed survey values are untouched (zero change by construction). The Arctic regions move the
most because they have no survey constraint and the two releases differ most under seasonal ice.

## What did not change

The method is identical: the same shelf masks, the same July selector, the same survey-replication
at haul positions, the same kriging recipe for the apples-to-apples cold-pool area. Only the input
model fields changed. The Bering10K ROMS hindcast (through August 2024) is unchanged, so on the
Bering model-comparison panels only the MOM6 curve moves.

## If you need the previous numbers

The r20250912-based products remain available on request as a dated archive and are not served by
the board after this change. Cite the board with the access date; the release in use is printed on
each affected page.
