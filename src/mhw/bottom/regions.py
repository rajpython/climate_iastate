"""Region descriptors for the bottom-ocean-state engine (the only region-specific config).

The cold-pool / bottom-state engine started EBS-only with the analysis grid, shelf-depth
rule, and observed-product URLs hard-coded. This module lifts all of that into a single
:class:`BottomRegion` descriptor so the engine, fetchers, API, and dashboard can be driven
by ``region`` — adding a region (NBS, Bering slope, GOA…) becomes a new descriptor here, not
new code. Mirrors the source-descriptor pattern in :mod:`mhw.bottom.sources`.

Two product kinds (plan §3):
  * ``"cold_pool"`` — EBS/NBS shallow shelf: the ≤2 °C cold-pool *area* index is meaningful.
  * ``"bottom_temp"`` — GOA/AI/slope: no cold pool (deep / no winter ice), so the product is
    bottom-temperature *conditions* only (no area-by-threshold index).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

import numpy as np

# Region ids are lowercase, consistent with config/regions.geojson and the dashboard's
# REGION_ORDER (components/ts_event_metrics.py). Bottom regions may extend beyond the SST
# regions (e.g. "slope"), but shared ids (ebs, nbs) must match.


@dataclass(frozen=True)
class ObservedProduct:
    """How to fetch a region's *observed* (survey-derived) validation target.

    ``kind`` selects the fetch/parse branch:
      * ``"cold_pool_index"`` — AFSC EBS R object ``cold_pool_index`` (carries the
        area-by-threshold index + mean gear temp).
      * ``"mean_temperature"`` — the ``{goa,ai}_mean_temperature`` products, which are
        bottom-temperature-only (no cold-pool area index), reported **by subarea**. The
        GOA-wide annual mean is aggregated across subareas at fetch time. FOSS survey hauls
        (``foss_srvy``) are fetched alongside so the model can be survey-replicated.
      * ``None`` — no packaged observed product (e.g. slope = raw survey hauls only).
    """

    kind: str
    rda_url: str = ""
    r_object: str = ""
    hauls_url: str = ""
    hauls_survey_id: int | None = None  # filter the haul file to one AFSC survey (98 EBS, 143 NBS)
    foss_srvy: str = ""         # FOSS survey code for kind="foss_hauls" (e.g. "BSS" slope)
    column_map: Mapping[str, str] = field(default_factory=dict)
    years: str = ""             # human label, e.g. "1982–present (no 2020)"
    # For an ESR subarea region (kind="mean_temperature"): the packaged subarea name to keep
    # (e.g. "Western Gulf of Alaska"); the observed series is then that one subarea (no
    # cross-subarea averaging) and FOSS hauls are clipped to the subarea's regions.geojson polygon.
    subarea: str = ""


@dataclass(frozen=True)
class BottomRegion:
    """Everything region-specific the bottom-state engine needs for one region."""

    id: str
    label: str                          # user-facing (dashboard titles)
    product_kind: str                   # "cold_pool" | "bottom_temp"
    group: str                          # geographic nav group: "bering" | "goa" | "ai" | "arctic"
    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float
    shelf_max_depth_m: float            # depth mask upper bound (≤200 m shelf; ~1200 m slope)
    valid_sources: tuple[str, ...]      # model ids (mhw.bottom.sources) valid here
    has_survey_hauls: bool              # is per-haul survey replication possible?
    shelf_min_depth_m: float = 0.0      # depth mask lower bound (0 for shelf; 200 m for slope)
    observed: ObservedProduct | None = None
    grid_res: float = 0.25              # analysis-grid resolution (°)
    # Source of the seafloor depth used to build the shelf mask. "bering10k" reads the model's
    # own z_w bathymetry (the validated default for the Bering); "etopo2022" reads a standalone
    # global bathymetry so the mask works outside the Bering (GOA/AI/Arctic). The two were shown
    # to give essentially identical EBS/NBS cold-pool metrics (B1), so the Bering keeps Bering10K.
    mask_source: str = "bering10k"

    @property
    def analysis_lats(self) -> np.ndarray:
        """Regular analysis-grid latitudes (matches the old EBS_LATS for EBS)."""
        return np.arange(self.lat_min, self.lat_max, self.grid_res)

    @property
    def analysis_lons(self) -> np.ndarray:
        """Regular analysis-grid longitudes (matches the old EBS_LONS for EBS)."""
        return np.arange(self.lon_min, self.lon_max, self.grid_res)


# --- Observed-product URLs (canonical source of truth; fetch/coldpool imports these) ------
_COLDPOOL_REPO = "https://raw.githubusercontent.com/afsc-gap-products/coldpool/main/data/"
EBS_RDA_URL = _COLDPOOL_REPO + "cold_pool_index.rda"
EBS_HAULS_URL = _COLDPOOL_REPO + "index_hauls_temperature_data.csv"
NBS_RDA_URL = _COLDPOOL_REPO + "nbs_mean_temperature.rda"
# NBS has no standalone index-haul file; it lives in the combined EBS+NBS full-area haul
# CSV, distinguished by survey_definition_id 143 (EBS = 98).
NBS_HAULS_URL = _COLDPOOL_REPO + "ebs_nbs_temperature_full_area.csv"
# GOA/AI carry a packaged *bottom-temperature* product (by subarea, biennial) — no cold-pool
# area index. The per-haul survey temps for replication come from FOSS (srvy "GOA"/"AI").
GOA_RDA_URL = _COLDPOOL_REPO + "goa_mean_temperature.rda"
AI_RDA_URL = _COLDPOOL_REPO + "ai_mean_temperature.rda"

# R-object column -> snake_case schema (EBS cold_pool_index).
EBS_COLUMN_MAP: dict[str, str] = {
    "YEAR": "year",
    "AREA_LTE2_KM2": "area_lte2_km2",
    "AREA_LTE1_KM2": "area_lte1_km2",
    "AREA_LTE0_KM2": "area_lte0_km2",
    "AREA_LTEMINUS1_KM2": "area_lteminus1_km2",
    "MEAN_GEAR_TEMPERATURE": "mean_bottom_temp",
    "MEAN_BT_LT100M": "mean_bottom_temp_lt100m",
    "MEAN_SURFACE_TEMPERATURE": "mean_surface_temp",
    "MEAN_GEAR_SALINITY": "mean_bottom_salinity",
    "LAST_UPDATE": "last_update",
}

# GOA/AI `*_mean_temperature` schema (by subarea): YEAR, SUBAREA, MEAN_GEAR_TEMPERATURE (the
# observed bottom temperature), MEAN_SURFACE_TEMPERATURE, MEAN_200M_TEMPERATURE, standard
# errors, LAST_UPDATE. We keep year, subarea, gear (bottom) temp, surface temp, last update;
# the GOA-wide annual mean is aggregated across subareas in fetch/coldpool.py.
# coldpool v3.6-1 (2026-09-03) renamed SUBAREA to AREA_NAME and added a region-wide row per
# year ("Gulf of Alaska" / "Aleutian Islands"); both spellings map to `subarea`.
MEAN_TEMP_COLUMN_MAP: dict[str, str] = {
    "YEAR": "year",
    "SUBAREA": "subarea",
    "AREA_NAME": "subarea",
    "MEAN_GEAR_TEMPERATURE": "mean_bottom_temp",
    "MEAN_SURFACE_TEMPERATURE": "mean_surface_temp",
    "LAST_UPDATE": "last_update",
}


# --- Southeastern Bering Sea (SEBS) — the original, fully-wired region --------------------
# ESR naming: this is the *Southeastern* Bering Sea shelf (id "sebs"), = AFSC bottom-trawl
# survey_definition_id 98 (akgfmaps `sebs`). "Eastern Bering Sea" (EBS) properly = SEBS + NBS
# (combined), an MHW-only region. The ``EBS`` python variable is kept (it IS the sebs region);
# the external FOSS survey code stays the literal "EBS". Grid/depth match the old globals:
#   EBS_LATS = np.arange(54.0, 63.0, 0.25); EBS_LONS = np.arange(-179.0, -157.0, 0.25)
EBS = BottomRegion(
    id="sebs",
    label="Southeastern Bering Sea",
    product_kind="cold_pool",
    group="bering",
    lat_min=54.0, lat_max=63.0,
    lon_min=-179.0, lon_max=-157.0,
    shelf_max_depth_m=200.0,
    valid_sources=("bering10k", "mom6_nep"),
    has_survey_hauls=True,
    observed=ObservedProduct(
        kind="cold_pool_index",
        rda_url=EBS_RDA_URL,
        r_object="cold_pool_index",
        # Per-haul validation temperatures come from FOSS (current, all survey years) — the
        # coldpool package is kept only for the official kriged AREA index above. ``hauls_url``
        # is retained for provenance but is no longer the haul source (foss_srvy takes over).
        hauls_url=EBS_HAULS_URL,
        foss_srvy="EBS",
        column_map=EBS_COLUMN_MAP,
        years="1982–present (no 2020 — survey cancelled)",
    ),
)


# --- Northern Bering Sea — cold-pool region (Phase 1) ------------------------------------
# Validated 2026-06-22: `nbs_mean_temperature` carries AREA_LTE{2,1,0,-1}_KM2 computed
# apples-to-apples with the EBS cold_pool_index (same coldpool package), so EBS replicates
# directly with the same column map. Observed index is SPORADIC (survey years 2010, 2017,
# 2019, 2021, 2022, 2023, 2025) — a *survey* limit; both models cover NBS continuously.
# Per-haul survey temps for replication come from the shared full-area CSV (sdid 143), years
# 2010–2023. Grid bounds from the NBS haul footprint (lat 60.6–65.3, lon -175.3–-161.5); the
# shelf is entirely shallow (≤80 m) so the ≤200 m rule captures all of it.
NBS = BottomRegion(
    id="nbs",
    label="Northern Bering Sea",
    product_kind="cold_pool",
    group="bering",
    lat_min=60.0, lat_max=66.0,
    lon_min=-176.0, lon_max=-160.0,
    shelf_max_depth_m=200.0,
    valid_sources=("bering10k", "mom6_nep"),
    has_survey_hauls=True,
    observed=ObservedProduct(
        kind="cold_pool_index",
        rda_url=NBS_RDA_URL,
        r_object="nbs_mean_temperature",
        # Per-haul validation temperatures come from FOSS — identical to the coldpool package
        # where they overlap, but current (the package's NBS per-haul file lags at 2023; FOSS
        # has the 2025 survey). The official AREA index above still comes from the package.
        hauls_url=NBS_HAULS_URL,
        hauls_survey_id=143,
        foss_srvy="NBS",
        column_map=EBS_COLUMN_MAP,   # identical schema (minus MEAN_BT_LT100M, absent in NBS)
        years="2010–2025 (sporadic; survey years only)",
    ),
)


# --- Bering Sea slope — bottom-temperature region, no cold pool (Phase 1) ----------------
# Validated 2026-06-22 against FOSS: the BSS survey (1,136 hauls, 2002/04/08/10/12/16, then
# DISCONTINUED) sampled the 202–1200 m slope; bottom temp 2.0–4.6 °C — NO sub-2 °C water, so
# there is no cold pool here. The product is bottom-temperature *conditions*, not an area
# index (product_kind="bottom_temp"): a depth BAND (200–1200 m), not the ≤200 m shelf rule.
# There is no packaged coldpool product, so the observed series comes straight from the FOSS
# survey hauls (kind="foss_hauls", srvy "BSS"); the observed annual mean bottom temp then
# falls out of the survey-replicate output (obs_mean_bottom_temp). Both models cover the slope.
SLOPE = BottomRegion(
    id="slope",
    label="Bering Sea Slope",
    product_kind="bottom_temp",
    group="bering",
    lat_min=54.0, lat_max=61.0,
    lon_min=-180.0, lon_max=-165.0,
    shelf_min_depth_m=200.0,
    shelf_max_depth_m=1200.0,
    valid_sources=("bering10k", "mom6_nep"),
    has_survey_hauls=True,
    observed=ObservedProduct(
        kind="foss_hauls",
        foss_srvy="BSS",
        years="2002–2016 (sporadic; survey discontinued after 2016)",
    ),
)


# --- Gulf of Alaska — bottom-temperature region, no cold pool (Phase 2) ------------------
# Validated 2026-06-25: `goa_mean_temperature` carries MEAN_GEAR_TEMPERATURE by SUBAREA
# (Western / Eastern GOA), 16 biennial survey years 1993–2025 — bottom temps 4.7–6.2 °C, no
# sub-2 °C water, so there is NO cold pool (product_kind="bottom_temp"). There is no area
# column, so the GOA-wide annual mean is the cross-subarea mean (see fetch/coldpool.py).
# MOM6-only: Bering10K is out of domain for the GOA, so the model side is MOM6 NEP10k,
# survey-replicated at the FOSS GOA haul locations/dates. Grid/depth bounds are set for
# completeness but are NOT load-bearing here (no full-domain model area series is built).
GOA = BottomRegion(
    id="goa",
    label="Gulf of Alaska",
    product_kind="bottom_temp",
    group="goa",
    lat_min=52.0, lat_max=61.0,
    lon_min=-170.0, lon_max=-132.0,
    shelf_max_depth_m=200.0,            # ≤200 m shelf for the modelled-conditions domain
    mask_source="etopo2022",           # Bering10K out of domain → standalone bathymetry
    valid_sources=("mom6_nep",),
    has_survey_hauls=True,
    observed=ObservedProduct(
        kind="mean_temperature",
        rda_url=GOA_RDA_URL,
        r_object="goa_mean_temperature",
        foss_srvy="GOA",
        column_map=MEAN_TEMP_COLUMN_MAP,
        years="1993–2025 (biennial)",
    ),
)


# --- Aleutian Islands — bottom-temperature region, no cold pool (Phase 2) ----------------
# Validated 2026-06-26: `ai_mean_temperature` carries MEAN_GEAR_TEMPERATURE by SUBAREA
# (Western / Central / Eastern Aleutians — three subareas), 14 survey years 1991–2024
# (triennial early, then ~biennial; no area column) — bottom temps ~3–5 °C, no cold pool
# (product_kind="bottom_temp"). MOM6-only: Bering10K only partially covers the AI Bering-side
# and it is not the AI validated domain, so the model side is MOM6 NEP10k, survey-replicated
# at the FOSS AI haul locations/dates. The AI chain CROSSES THE DATELINE, so its grid is on the
# 0–360 frame (lon 170..195); the regrid + ETOPO mask are dateline-aware. The validation scatter
# stays single-series (a clean longitude subarea split is still deferred).
AI = BottomRegion(
    id="ai",
    label="Aleutian Islands",
    product_kind="bottom_temp",
    group="ai",
    lat_min=51.0, lat_max=56.0,
    lon_min=170.0, lon_max=195.0,       # 0–360 frame (dateline-crossing Aleutian chain)
    shelf_max_depth_m=200.0,            # ≤200 m shelf for the modelled-conditions domain
    mask_source="etopo2022",           # Bering10K not the AI domain → standalone bathymetry
    valid_sources=("mom6_nep",),
    has_survey_hauls=True,
    observed=ObservedProduct(
        kind="mean_temperature",
        rda_url=AI_RDA_URL,
        r_object="ai_mean_temperature",
        foss_srvy="AI",
        column_map=MEAN_TEMP_COLUMN_MAP,
        years="1991–2024 (triennial/biennial)",
    ),
)


# --- GOA & AI ESR subareas — first-class bottom-temperature regions (Batch D / ESR re-base) ---
# Same machinery as their parent ecosystem area, but the observed series is the single packaged
# subarea (no cross-subarea averaging) and FOSS hauls + the MOM6 shelf series are clipped to the
# subarea. GOA subareas are in [-180,180); AI subareas are on the 0–360 frame (dateline chain).
WGOA = BottomRegion(
    id="wgoa", label="Western Gulf of Alaska", product_kind="bottom_temp", group="goa",
    lat_min=50.0, lat_max=62.0, lon_min=-165.0, lon_max=-146.0,
    shelf_max_depth_m=200.0, mask_source="etopo2022", valid_sources=("mom6_nep",),
    has_survey_hauls=True,
    observed=ObservedProduct(kind="mean_temperature", rda_url=GOA_RDA_URL,
                             r_object="goa_mean_temperature", subarea="Western Gulf of Alaska",
                             foss_srvy="GOA", column_map=MEAN_TEMP_COLUMN_MAP,
                             years="1993–2025 (biennial)"),
)
EGOA = BottomRegion(
    id="egoa", label="Eastern Gulf of Alaska", product_kind="bottom_temp", group="goa",
    lat_min=53.0, lat_max=62.0, lon_min=-147.0, lon_max=-129.0,
    shelf_max_depth_m=200.0, mask_source="etopo2022", valid_sources=("mom6_nep",),
    has_survey_hauls=True,
    observed=ObservedProduct(kind="mean_temperature", rda_url=GOA_RDA_URL,
                             r_object="goa_mean_temperature", subarea="Eastern Gulf of Alaska",
                             foss_srvy="GOA", column_map=MEAN_TEMP_COLUMN_MAP,
                             years="1993–2025 (biennial)"),
)
AI_WEST = BottomRegion(
    id="ai_west", label="Western Aleutians", product_kind="bottom_temp", group="ai",
    lat_min=51.0, lat_max=57.0, lon_min=167.0, lon_max=178.0,   # 0–360 frame
    shelf_max_depth_m=200.0, mask_source="etopo2022", valid_sources=("mom6_nep",),
    has_survey_hauls=True,
    observed=ObservedProduct(kind="mean_temperature", rda_url=AI_RDA_URL,
                             r_object="ai_mean_temperature", subarea="Western Aleutians",
                             foss_srvy="AI", column_map=MEAN_TEMP_COLUMN_MAP,
                             years="1991–2024 (triennial/biennial)"),
)
AI_CENTRAL = BottomRegion(
    id="ai_central", label="Central Aleutians", product_kind="bottom_temp", group="ai",
    lat_min=50.0, lat_max=56.0, lon_min=177.0, lon_max=191.0,   # 0–360 frame (straddles 180°)
    shelf_max_depth_m=200.0, mask_source="etopo2022", valid_sources=("mom6_nep",),
    has_survey_hauls=True,
    observed=ObservedProduct(kind="mean_temperature", rda_url=AI_RDA_URL,
                             r_object="ai_mean_temperature", subarea="Central Aleutians",
                             foss_srvy="AI", column_map=MEAN_TEMP_COLUMN_MAP,
                             years="1991–2024 (triennial/biennial)"),
)
AI_EAST = BottomRegion(
    id="ai_east", label="Eastern Aleutians", product_kind="bottom_temp", group="ai",
    lat_min=51.0, lat_max=56.0, lon_min=189.0, lon_max=197.0,   # 0–360 frame
    shelf_max_depth_m=200.0, mask_source="etopo2022", valid_sources=("mom6_nep",),
    has_survey_hauls=True,
    observed=ObservedProduct(kind="mean_temperature", rda_url=AI_RDA_URL,
                             r_object="ai_mean_temperature", subarea="Eastern Aleutians",
                             foss_srvy="AI", column_map=MEAN_TEMP_COLUMN_MAP,
                             years="1991–2024 (triennial/biennial)"),
)


# --- Arctic — Chukchi & Beaufort: MODEL-ONLY (no survey) bottom temperature (Phase 3) ----
# There is no routine AFSC bottom-trawl survey in the Chukchi/Beaufort, so these regions have
# NO observed index, NO catch, and NO survey replication — the only product is the MOM6 modelled
# bottom temperature over the ≤200 m shelf (ETOPO mask; Bering10K is out of domain). The Beaufort
# shelf is narrow and drops to a >3000 m basin that the ≤200 m cut excludes (verified: shelf ~44 m
# vs basin ~3800 m). Pages are prominently labelled "model-only, no in-region validation".
CHUKCHI = BottomRegion(
    id="chukchi",
    label="Chukchi Sea",
    product_kind="bottom_temp",
    group="arctic",
    lat_min=66.0, lat_max=73.0,
    lon_min=-172.0, lon_max=-156.0,
    shelf_max_depth_m=200.0,
    mask_source="etopo2022",
    valid_sources=("mom6_nep",),
    has_survey_hauls=False,
    observed=None,
)

BEAUFORT = BottomRegion(
    id="beaufort",
    label="Beaufort Sea",
    product_kind="bottom_temp",
    group="arctic",
    lat_min=69.0, lat_max=73.0,
    lon_min=-156.0, lon_max=-130.0,
    shelf_max_depth_m=200.0,            # narrow shelf; the ≤200 m cut excludes the deep basin
    mask_source="etopo2022",
    valid_sources=("mom6_nep",),
    has_survey_hauls=False,
    observed=None,
)


BOTTOM_REGIONS: dict[str, BottomRegion] = {
    r.id: r for r in (EBS, NBS, SLOPE, GOA, WGOA, EGOA, AI, AI_WEST, AI_CENTRAL, AI_EAST,
                      CHUKCHI, BEAUFORT)
}

DEFAULT_REGION_ID = "sebs"


def get_region(region_id: str) -> BottomRegion:
    """Look up a region by id (case-insensitive), raising a clear error if unknown."""
    key = region_id.lower()
    if key not in BOTTOM_REGIONS:
        raise KeyError(
            f"Unknown bottom region {region_id!r}; known: {sorted(BOTTOM_REGIONS)}"
        )
    return BOTTOM_REGIONS[key]
