"""Bottom-ocean-state data-source descriptors (the only source-specific config).

Each :class:`BottomSource` captures everything :mod:`mhw.bottom.loader` needs to
open one source over OPeNDAP with a uniform return contract. All values for
Bering10K were confirmed live against the PMEL THREDDS server (2026-06-17).

Adding a source (e.g. MOM6 NEP10k) is a new descriptor here — not new code.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class BottomVariable:
    """One extra bottom field a source carries beyond bottom temperature.

    The ocean-health layer (salinity, oxygen, …) reuses the same grid-agnostic loader as
    bottom temperature; it only needs the variable name and where it lives. MOM6 NEP serves
    **one file per variable** (so each variable has its own ``opendap_url``); Bering10K bundles
    several variables in one collection (so those share the source's ``opendap_url``, left
    blank here to mean "same dataset as the source").
    """

    var: str                        # variable name inside the dataset
    opendap_url: str = ""           # per-variable dataset URL ("" = reuse source.opendap_url)
    units: str = ""
    label: str = ""


@dataclass(frozen=True)
class BottomSource:
    """Descriptor for one bottom-ocean-state data source (bottom temperature + extras)."""

    id: str
    label: str                      # user-facing label (dashboard)
    opendap_url: str
    temp_var: str                   # bottom-temperature variable name
    lat_coord: str                  # 2-D curvilinear latitude coordinate
    lon_coord: str                  # 2-D curvilinear longitude coordinate
    time_coord: str
    drop_vars: tuple[str, ...] = ()  # vars to drop on open (decode conflicts)
    cadence: str = "weekly"
    period: str = ""
    lagged: bool = True             # recent-historical, NOT near-real-time
    notes: str = ""
    # Extra bottom fields (ocean-health layer), keyed by canonical name ("salinity",
    # "oxygen", …). Bottom temperature stays on ``temp_var``/``opendap_url`` (the default),
    # so nothing that only uses temperature changes.
    variables: Mapping[str, BottomVariable] = field(default_factory=dict)


# --- Bering10K ROMS / ACLIM — operational hindcast (validated, EBS/Bering) -------
# Confirmed live: variable `temp` (long_name "…potential temperature, bottom 5m
# mean", °C); temp(ocean_time, eta_rho=258, xi_rho=182); lat_rho/lon_rho 2-D;
# ocean_time weekly 1970-01-18 .. 2024-08-18. The scalar `s_rho` collides with the
# `s_rho` dimension on decode, so it (and siblings) must be dropped on open.
# Re-verified 2026-06-18: collection still resolves; ocean_time = 2837 weekly steps,
# consistent with a ~2024-08 end — no newer public release found (so CEFI MOM6's
# 2025-06 hindcast is currently the *fresher* of the two bottom-temp sources).
BERING10K_K20_CORECFS = BottomSource(
    id="bering10k",
    label="Bering10K ROMS (ACLIM)",
    opendap_url=(
        "https://data.pmel.noaa.gov/aclim/thredds/dodsC/"
        "B10K-K20_Level2_CORECFS_bottom5m_collection.nc"
    ),
    temp_var="temp",
    lat_coord="lat_rho",
    lon_coord="lon_rho",
    time_coord="ocean_time",
    drop_vars=("s_rho", "s_w", "Cs_r", "Cs_w"),
    cadence="weekly",
    period="1970-present (~3x/yr refresh; to 2024-08 as of check)",
    lagged=True,
    notes="Validated EBS/Bering domain. Bottom = mean over deepest 5 m.",
)


# --- MOM6 NEP10k (CEFI) — co-presented option ------------------------------------
# Verified live against the CEFI THREDDS server (2026-06-18). The regridded hindcast
# carries bottom temperature as `btm_temp` (long_name "Bottom Temperature", deg C) —
# NOT `tob` as earlier guessed. Release r20260701 (adopted 2026-12) covers 1993-01..2025-12 (396
# monthly steps); it is a RE-RUN of the superseded r20250912 (1993-01..2025-06), not an extension —
# overlapping months differ (EBS mean |d| ~0.1 degC, Chukchi cells up to 12 degC; see
# docs/change_notes/2026-12-mom6-hindcast-release-r20260701.md), so every MOM6 product was rebuilt
# from 1993. Still *fresher* than the Bering10K hindcast (~2024-08). The `regrid`
# product is on a REGULAR lat/lon grid (lat=815, lon=341), so — unlike Bering10K's
# curvilinear rho-grid — lat/lon here are 1-D. Domain spans Baja→Chukchi (lat 10.8..80.7°N,
# lon 156.9..255°E), i.e. GOA + EBS + Chukchi, verified live 2026-06-21. The forecast arm is
# NOT yet released: seasonal_forecast / seasonal_reforecast / decadal_forecast appear as
# directory names in the THREDDS catalog tree but hold ZERO .nc files (raw + regrid, every
# cadence), and the public S3 bucket has only hindcast/ under the NEP domain (checked
# 2026-06-21). So "coming soon" is literal — timeline is the open question (see
# docs/forecast_extension/outreach/holsman-data-availability.md).
#   NOTE: loader.load_bottom_temp assumes 2-D curvilinear lat/lon (it unpacks
#   lat.dims -> (y, x)); this rectilinear product needs a 1-D-coord branch in the
#   loader before it will open. A `latest/` alias folder also exists alongside the
#   dated releases if a rolling pointer is preferred over the pinned release (we pin on purpose:
#   a silent re-run under `latest/` would move published numbers without a change note).
# MOM6 NEP serves ONE regridded file per variable under this release directory; the file/var
# names were enumerated live from the THREDDS catalog (2026-07-02). Bottom fields confirmed
# present: btm_temp, sob (Sea Water Salinity at Sea Floor, psu), btm_o2 (bottom oxygen),
# btm_htotal (bottom H+ -> pH), btm_co3_sol_arag (aragonite saturation carbonate).
MOM6_RELEASE = "r20260701"
MOM6_SPAN = "199301-202512"
# Human-readable span + the ONE release label every API `source` string and page footer must carry
# (auditor finding 2026-12-03: the ocean-health API and the Arctic footer had drifted from it).
MOM6_SPAN_HUMAN = f"{MOM6_SPAN[:4]}-{MOM6_SPAN[4:6]}..{MOM6_SPAN[7:11]}-{MOM6_SPAN[11:13]}"   # 1993-01..2025-12
MOM6_RELEASE_LABEL = f"hindcast release {MOM6_RELEASE}, {MOM6_SPAN_HUMAN}"
_MOM6_BASE = (
    "https://psl.noaa.gov/thredds/dodsC/Projects/CEFI/regional_mom6/cefi_portal/"
    f"northeast_pacific/full_domain/hindcast/monthly/regrid/{MOM6_RELEASE}/"
)
# Optional local mirror of the pinned release files (same filenames, downloaded once from the
# THREDDS fileServer). Used when present so a rebuild does not depend on OPeNDAP availability
# (PSL rate-limits with HTTP 429). Being the same pinned release, results are identical.
_MOM6_LOCAL_DIR = Path(__file__).resolve().parents[3] / "data" / "raw" / "mom6_nep"


def _mom6_url(prefix: str) -> str:
    """Path/URL for one MOM6 NEP hindcast variable file of the pinned release (regrid).

    A local mirror under data/raw/mom6_nep/ wins when the file is there; otherwise OPeNDAP.
    """
    fname = f"{prefix}.nep.full.hcast.monthly.regrid.{MOM6_RELEASE}.{MOM6_SPAN}.nc"
    local = _MOM6_LOCAL_DIR / fname
    return str(local) if local.is_file() else f"{_MOM6_BASE}{fname}"


MOM6_NEP = BottomSource(
    id="mom6_nep",
    label="MOM6 NEP10k (CEFI)",
    opendap_url=_mom6_url("btm_temp"),
    temp_var="btm_temp",
    lat_coord="lat",
    lon_coord="lon",
    time_coord="time",
    drop_vars=(),
    cadence="monthly",
    period=f"{MOM6_SPAN_HUMAN} hindcast (release {MOM6_RELEASE}); forecast arm not yet released",
    lagged=True,
    notes=(
        "Regular lat/lon grid (815x341), already rectilinear. btm_temp = Bottom "
        "Temperature (degC). Domain Baja->Chukchi (GOA+EBS+Chukchi). Hindcast also "
        "carries full COBALT set incl. bottom o2/aragonite/salinity/nutrients. "
        "Forecast/reforecast dirs exist but are EMPTY (no files, 2026-06-21); Bering "
        "validation underway."
    ),
    variables={
        "salinity": BottomVariable(
            var="sob", opendap_url=_mom6_url("sob"), units="psu", label="Bottom salinity",
        ),
        # Bottom oxygen: native mol kg-1 (converted to ml/l in the ocean-health engine to
        # match the AFSC survey-CTD observed unit). pH is derived from bottom H+ (btm_htotal,
        # mol kg-1) as -log10 in the engine — the file carries H+, not pH directly.
        "oxygen": BottomVariable(
            var="btm_o2", opendap_url=_mom6_url("btm_o2"), units="mol kg-1", label="Bottom oxygen",
        ),
        "ph": BottomVariable(
            var="btm_htotal", opendap_url=_mom6_url("btm_htotal"), units="mol kg-1",
            label="Bottom H+ (→ pH)",
        ),
    },
)


SOURCES: dict[str, BottomSource] = {
    s.id: s for s in (BERING10K_K20_CORECFS, MOM6_NEP)
}


# --- Standalone bathymetry (model-agnostic depth source for the shelf mask) -------
@dataclass(frozen=True)
class BathySource:
    """A standalone global bathymetry used to build a region's shelf-depth grid.

    The shelf mask (depth ≤ region.shelf_max_depth_m) was originally derived from Bering10K's
    own ``z_w`` bathymetry, which only exists in the Bering. A standalone bathymetry lets the
    same mask be built for ANY region (GOA, AI, Arctic) and gives every model an identical,
    model-neutral footprint. See docs/plans/bathymetry_mask_plan.md.
    """

    id: str
    label: str
    opendap_url: str
    var: str                        # elevation variable (metres; negative = below sea level)
    lat_coord: str
    lon_coord: str
    lon_convention: str = "0-360"   # ETOPO ERDDAP serves longitude on 0..360


# ETOPO 2022 15-arcsec global relief, via NOAA PIFSC OceanWatch ERDDAP (clean lat/lon OPeNDAP
# subset). Verified live 2026-06-27: var `z` (elevation, m), coords latitude/longitude on
# 0..360; resolves EBS/NBS/GOA/AI/Chukchi/Beaufort and cleanly separates the Beaufort shelf
# (~44 m) from the deep basin (~3800 m).
ETOPO_2022 = BathySource(
    id="etopo2022",
    label="ETOPO 2022 15-arcsec (NOAA NCEI)",
    opendap_url="https://oceanwatch.pifsc.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s",
    var="z",
    lat_coord="latitude",
    lon_coord="longitude",
)
