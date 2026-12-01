"""The board's heatwave record: vintage #8 (D1F) plus the live tail — paths, identity, display rule.

Two sources, one date one value (lofra-admin condition 2, 29 Nov 2026):

* **The sealed record.** The board reads the sealed release ``mhw-hobday-consecutive-20261103-icegap-d1f``
  (vintage #8, certified 1982-01-01 … 2026-08-31) from a staged, read-only folder
  (``data/record/mhw-d1f/``, overridable with ``MHW_RECORD_DIR``) that the nightly job never writes.
  Staging (``scripts/stage_d1_record.py``) copies the named release files there and verifies every
  byte against the release manifest. Every certified day shows the sealed value, always.
* **The live tail.** Days after the certified end come from ``data/record/mhw-tail/`` (``MHW_TAIL_DIR``),
  written nightly by ``mhw.tail`` with the same frozen code and policy. The tail is uncertified and
  provisional: it is not a registered vintage, it may change, and it cannot be cited. Where the tail
  run revises a certified day (record-edge events that continue past 31 August), the sealed value
  stays on the chart and the revision is available beside it (``edge_revisions``). Zone-days the
  tail flagged (``tail_flags.csv``) are shown as not scored, never as zero.

The display rule (board plan 4bfbdf02 + addenda 01–03; ADDENDUM-02 8dfb518a for months):

* **Unknown share** U = absent input + missing SST + unknown ice + missing threshold (coverage
  sidecar). U, scorable and observed ice partition the retained weight.
* **Day:** U > 0.25 → missing and hatched; if also wholly unscorable (or absent) the area line has a
  gap, never 0. U ≤ 0.25 → area as computed; observed ice is a real zero, labelled ice-covered.
* **Month:** mean over eligible days (U ≤ 0.25) only; a month is MISSING with ≥ 11 rejected days or
  ≥ 5 consecutive rejected days. A rejected day is never counted as zero area.

Everything here is pure and network-free except the two small file loaders.
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------
RECORD_ID = "mhw-hobday-consecutive-20261103-icegap-d1f"
VINTAGE_LABEL = "vintage #8 (D1F)"
VINTAGE_NUMBER = 8
SEAL_PREFIX = "0678cf73"
MANIFEST_PREFIX = "32d702c8"
PREDECESSOR_ID = "mhw-hobday-consecutive-20261009-icegap-d1"   # vintage #7, superseded for analysis
CERTIFIED_THROUGH = date(2026, 8, 31)
CERTIFIED_THROUGH_TEXT = "31 August 2026"

TAIL_LABEL = "live tail (uncertified, provisional)"


def banner_text(tail_through: date | None) -> str:
    """The record banner carried on every heatwave page: sealed record + tail status."""
    head = f"Heatwave record: {VINTAGE_LABEL}, certified to {CERTIFIED_THROUGH_TEXT}."
    if tail_through is None:
        return head + " No live tail is available: the record ends at the certified date."
    return (head + f" Days after that, through {tail_through.strftime('%-d %B %Y')}, are a live tail: "
            "produced nightly by the same method, uncertified and provisional; they may change and "
            "cannot be cited.")


BANNER_TEXT = banner_text(None)   # static fallback; pages call banner_text(tail_through())

# ---------------------------------------------------------------------------
# Rule constants
# ---------------------------------------------------------------------------
HATCH_U = 0.25                # a day with unknown share above this is rejected (hatched)
MONTH_MAX_REJECTED = 11       # ≥ this many rejected days → month missing
MONTH_MAX_CONSECUTIVE = 5     # ≥ this many consecutive rejected days → month missing
ICE_COVERED_SHARE = 0.5       # observed-ice share at/above which a zero-area day reads "ice-covered"
FLOOR_TOL = 1e-9              # U above the zone floor by more than this = "coverage reduced"

UNKNOWN_PARTS = ("share_absent_input", "share_missing_sst", "share_unknown_ice",
                 "share_missing_threshold")
# Scorable cells whose raw ice value was blank and is read as open water (frozen truth-table codes 5 and 6).
INFERRED_OPEN_PARTS = ("share_history_open_scorable", "share_ordinary_open_scorable")

# Day labels (board wording; mini-boardpaz-1013 + addendum 02)
LABEL_NO_INPUT = "No input"
LABEL_INCOMPLETE = "Incomplete coverage"
LABEL_DETECTED = "Heatwave detected"
LABEL_ICE = "Ice-covered (zero heatwave area)"
LABEL_NONE_ASSESSED = "None detected in the assessed area"
LABEL_NONE = "No heatwave detected"
LABEL_FLAGGED = "Not scored: flagged for review"

SOURCE_SEALED = "sealed"
SOURCE_TAIL = "tail"


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
def record_dir() -> Path:
    """Root of the staged sealed record (``MHW_RECORD_DIR`` or ``data/record/mhw-d1f``)."""
    env = os.environ.get("MHW_RECORD_DIR")
    return Path(env) if env else PROJECT_ROOT / "data" / "record" / "mhw-d1f"


def tail_dir() -> Path:
    """Root of the live tail (``MHW_TAIL_DIR`` or ``data/record/mhw-tail``), written only by ``mhw.tail``."""
    env = os.environ.get("MHW_TAIL_DIR")
    return Path(env) if env else PROJECT_ROOT / "data" / "record" / "mhw-tail"


def tail_meta() -> dict | None:
    """``TAIL.json`` of a published tail, or None when no usable tail exists (missing, or not ``ok``)."""
    p = tail_dir() / "TAIL.json"
    if not p.exists():
        return None
    try:
        import json
        m = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if m.get("status") != "ok" or m.get("record_id") != RECORD_ID:
        return None
    return m


def tail_through() -> date | None:
    """Last day of the published tail, or None."""
    m = tail_meta()
    return date.fromisoformat(m["through"]) if m else None


def agg_dir() -> Path:
    return record_dir() / "aggregates_region"


def states_dir() -> Path:
    return record_dir() / "states_grid"


def coverage_dir() -> Path:
    return record_dir() / "coverage_daily"


def risk_dir() -> Path:
    """Board-derived risk percentiles, recomputed from D1 (not a release file)."""
    return record_dir() / "risk"


def panel2016_dir() -> Path:
    return record_dir() / "panel2016"


def agg_path(zone: str) -> Path:
    return agg_dir() / f"region_daily_{zone}.parquet"


def coverage_path(zone: str) -> Path:
    return coverage_dir() / f"coverage_daily_{zone}.csv"


def list_zones() -> list[str]:
    d = agg_dir()
    return [p.stem.replace("region_daily_", "") for p in d.glob("region_daily_*.parquet")] if d.exists() else []


# ---------------------------------------------------------------------------
# Day rule
# ---------------------------------------------------------------------------
def unknown_share(cov: pd.DataFrame) -> pd.Series:
    """U = absent input + missing SST + unknown ice + missing threshold."""
    return sum(cov[c].astype(float) for c in UNKNOWN_PARTS)


def coverage_floor(cov: pd.DataFrame) -> float:
    """The zone's constant never-observed floor: the minimum missing-SST share."""
    return float(cov["share_missing_sst"].min())


def classify_days(agg: pd.DataFrame, cov: pd.DataFrame) -> pd.DataFrame:
    """Join the region aggregate to its coverage sidecar on ``date`` and apply the day rule.

    Returns the aggregate's columns plus: ``unknown_share``, the unknown-ice split, observed-ice
    share, ``status``, ``eligible`` (U ≤ 0.25 and input present), ``hatched`` (U > 0.25), ``gap``
    (hatched and wholly unscorable, or absent input), ``area_plot`` (area_frac, NaN on gap days),
    ``ice_covered``, ``coverage_reduced`` and ``label``.
    """
    a = agg.copy()
    a["date"] = pd.to_datetime(a["date"])
    c = cov.copy()
    c["date"] = pd.to_datetime(c["date"])
    keep = ["date", *UNKNOWN_PARTS, "share_observed_masked_ice", "share_scorable",
            "share_unknown_run_or_regional", "share_unknown_outage", "status"]
    # Blank ice read as open water (the record's disclosed inference): shown in the tooltip when present.
    for col in INFERRED_OPEN_PARTS:
        if col not in c:
            c[col] = 0.0
    keep += list(INFERRED_OPEN_PARTS)
    df = a.merge(c[keep], on="date", how="left", validate="one_to_one")
    df["share_inferred_open"] = sum(df[col].astype(float) for col in INFERRED_OPEN_PARTS)
    if df["status"].isna().any():
        missing = df.loc[df["status"].isna(), "date"].dt.date.tolist()[:5]
        raise ValueError(f"coverage sidecar lacks dates present in the aggregate, e.g. {missing}")

    floor = coverage_floor(c)
    U = unknown_share(df)
    absent = df["status"].eq("absent_input")
    df["unknown_share"] = U
    df["hatched"] = (U > HATCH_U) & ~absent
    df["eligible"] = ~df["hatched"] & ~absent
    df["gap"] = absent | (df["hatched"] & df["status"].eq("wholly_unscorable"))
    df["area_plot"] = df["area_frac"].astype(float).where(~df["gap"])
    area = df["area_frac"].astype(float).fillna(0.0)
    df["ice_covered"] = df["eligible"] & (area <= 0) & (df["share_observed_masked_ice"] >= ICE_COVERED_SHARE)
    df["coverage_reduced"] = df["eligible"] & (U > floor + FLOOR_TOL)

    label = np.full(len(df), LABEL_NONE, dtype=object)
    label[df["coverage_reduced"] & (area <= 0)] = LABEL_NONE_ASSESSED
    label[df["ice_covered"]] = LABEL_ICE
    label[df["eligible"] & (area > 0)] = LABEL_DETECTED
    label[df["hatched"]] = LABEL_INCOMPLETE
    label[absent] = LABEL_NO_INPUT
    df["label"] = label
    df.attrs["floor"] = floor
    return df.sort_values("date").reset_index(drop=True)


def load_sealed(zone: str) -> pd.DataFrame | None:
    """The sealed record only: a zone's aggregate + coverage sidecar, every certified day classified."""
    ap, cp = agg_path(zone), coverage_path(zone)
    if not ap.exists() or not cp.exists():
        return None
    df = classify_days(pd.read_parquet(ap), pd.read_csv(cp))
    df = df[df["date"].dt.date <= CERTIFIED_THROUGH].reset_index(drop=True)
    df["source"] = SOURCE_SEALED
    df["flagged"] = False
    return df


def tail_flags(zone: str | None = None) -> pd.DataFrame:
    """Zone-days the tail job flagged as not scored (``tail_flags.csv``: zone, date, reason)."""
    p = tail_dir() / "tail_flags.csv"
    if tail_meta() is None or not p.exists():
        return pd.DataFrame(columns=["zone", "date", "reason"])
    f = pd.read_csv(p)
    f["date"] = pd.to_datetime(f["date"])
    return f if zone is None else f[f["zone"] == zone].reset_index(drop=True)


def edge_revisions(zone: str | None = None) -> pd.DataFrame:
    """Certified days whose tail value differs from the sealed value (``edge_revisions.csv``).

    Columns: zone, date, column, sealed, tail, cause. The sealed value is what the board shows; these
    are offered beside it, marked provisional (admin condition 2)."""
    p = tail_dir() / "edge_revisions.csv"
    if tail_meta() is None or not p.exists():
        return pd.DataFrame(columns=["zone", "date", "column", "sealed", "tail", "cause"])
    r = pd.read_csv(p)
    r["date"] = pd.to_datetime(r["date"])
    return r if zone is None else r[r["zone"] == zone].reset_index(drop=True)


def _load_tail_run(zone: str) -> pd.DataFrame | None:
    """The tail run's own classified days (every date it holds), flags applied; None without a usable tail."""
    if tail_meta() is None:
        return None
    ap = tail_dir() / "aggregates_region" / f"region_daily_{zone}.parquet"
    cp = tail_dir() / "coverage_daily" / f"coverage_daily_{zone}.csv"
    if not ap.exists() or not cp.exists():
        return None
    df = classify_days(pd.read_parquet(ap), pd.read_csv(cp))
    flags = tail_flags(zone)
    df["flagged"] = df["date"].isin(flags["date"])
    if df["flagged"].any():
        # A flagged zone-day is not scored: never a zero, drawn as a hatched gap.
        f = df["flagged"]
        df.loc[f, ["eligible", "ice_covered", "coverage_reduced"]] = False
        df.loc[f, ["hatched", "gap"]] = True
        df.loc[f, "area_plot"] = np.nan
        df.loc[f, "label"] = LABEL_FLAGGED
    return df


def load_tail(zone: str) -> pd.DataFrame | None:
    """The live tail only: days AFTER the certified end, classified, flags applied, ``source = tail``."""
    df = _load_tail_run(zone)
    if df is None:
        return None
    df = df[df["date"].dt.date > CERTIFIED_THROUGH].reset_index(drop=True)
    df["source"] = SOURCE_TAIL
    return df


def load_zone(zone: str) -> pd.DataFrame | None:
    """Sealed record + live tail for one zone, classified, one row per date.

    Every day ≤ ``CERTIFIED_THROUGH`` is the sealed value (``source = sealed``) — except the record-edge
    days listed in ``edge_revisions.csv``: there the board shows the tail run's revised value, marked
    ``revised = True`` with the sealed area kept in ``sealed_area_frac`` and ``area_revised`` set when the
    area itself moved (an onset-rate-only revision leaves it False) (Col. Raj's ruling of 1 Dec 2026:
    the sealed vintage is never changed; the board may show the revision, marked). Later days are the
    tail (``source = tail``). ``attrs``: ``floor`` (sealed), ``tail_through`` (date or None)."""
    sealed = load_sealed(zone)
    if sealed is None:
        return None
    sealed["revised"] = False
    sealed["area_revised"] = False
    sealed["sealed_area_frac"] = sealed["area_frac"].astype(float)
    run = _load_tail_run(zone)
    if run is None or run.empty:
        sealed.attrs["tail_through"] = None
        return sealed
    floor = sealed.attrs.get("floor", float("nan"))

    rev_dates = set(edge_revisions(zone)["date"].dt.normalize())
    if rev_dates:
        rev = run[run["date"].isin(rev_dates) & (run["date"].dt.date <= CERTIFIED_THROUGH)].copy()
        if not rev.empty:
            rev["source"] = SOURCE_SEALED
            rev["revised"] = True
            old = sealed.set_index("date")["sealed_area_frac"]
            rev["sealed_area_frac"] = rev["date"].map(old).to_numpy(float)
            # the chart marks a day only when the plotted area moved; Obar-only revisions are in the list
            rev["area_revised"] = ~np.isclose(rev["area_frac"].to_numpy(float), rev["sealed_area_frac"].to_numpy(float),
                                              rtol=0, atol=1e-7, equal_nan=True)
            sealed = pd.concat([sealed[~sealed["date"].isin(rev["date"])], rev], ignore_index=True)

    tail = run[run["date"].dt.date > CERTIFIED_THROUGH].copy()
    tail["source"] = SOURCE_TAIL
    tail["revised"] = False
    tail["area_revised"] = False
    tail["sealed_area_frac"] = np.nan
    out = pd.concat([sealed, tail], ignore_index=True).sort_values("date").reset_index(drop=True)
    if out["date"].duplicated().any():
        raise ValueError(f"{zone}: duplicate dates after joining sealed record and tail")
    out.attrs["floor"] = floor
    out.attrs["tail_through"] = tail["date"].max().date() if not tail.empty else None
    return out


# ---------------------------------------------------------------------------
# State stores (maps): sealed stores for certified days, tail stores for later days
# ---------------------------------------------------------------------------
_STORE_RE = r"states_(\w+)_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zarr$"


def list_states_stores() -> list[dict]:
    """Every readable store: {region, start, end, path, source}. Sealed stores cover their full range;
    a tail store is listed only for its days after the certified end, so a date maps to one store."""
    import re
    pat = re.compile(_STORE_RE)
    out: list[dict] = []
    d = states_dir()
    if d.exists():
        for p in sorted(d.iterdir()):
            m = pat.match(p.name)
            if m:
                out.append({"region": m.group(1), "start": m.group(2), "end": m.group(3),
                            "path": str(p), "source": SOURCE_SEALED})
    td = tail_dir() / "states_grid"
    if tail_meta() is not None and td.exists():
        lo = (CERTIFIED_THROUGH + pd.Timedelta(days=1)).isoformat()
        for p in sorted(td.iterdir()):
            m = pat.match(p.name)
            if m and m.group(3) > CERTIFIED_THROUGH.isoformat():
                out.append({"region": m.group(1), "start": max(m.group(2), lo), "end": m.group(3),
                            "path": str(p), "source": SOURCE_TAIL})
    return out


def find_states_store(zone: str, day: date) -> dict | None:
    """The store (see ``list_states_stores``) holding ``day`` for ``zone``, or None."""
    s = day.isoformat()
    for e in list_states_stores():
        if e["region"] == zone and e["start"] <= s <= e["end"]:
            return e
    return None


# ---------------------------------------------------------------------------
# Month / year rule (ADDENDUM-02)
# ---------------------------------------------------------------------------
def _max_run(flags: np.ndarray) -> int:
    best = run = 0
    for f in flags:
        run = run + 1 if f else 0
        best = max(best, run)
    return best


def monthly_summary(days: pd.DataFrame, area_thresh: float) -> pd.DataFrame:
    """Monthly values from classified days, eligible days only.

    Columns: ``month`` (period), ``n_days``, ``n_eligible``, ``n_rejected``, ``max_consec_rejected``,
    ``missing``, ``area_mean``, ``event_days``, ``max_area_frac``, ``max_Ibar``, ``max_Dbar``,
    ``has_reduced_zero`` (a kept zero month with an eligible day above the floor), ``provisional``
    (any day of the month comes from the live tail) and ``complete`` (the month's calendar is fully
    present). Missing months carry NaN values (never 0).
    """
    d = days.copy()
    d["month"] = d["date"].dt.to_period("M")
    src = d["source"] if "source" in d else pd.Series(SOURCE_SEALED, index=d.index)
    rows = []
    for m, g in d.groupby("month", sort=True):
        rej = ~g["eligible"].to_numpy()
        e = g[g["eligible"]]
        n_rej = int(rej.sum())
        run = _max_run(rej)
        missing = n_rej >= MONTH_MAX_REJECTED or run >= MONTH_MAX_CONSECUTIVE or e.empty
        nan = float("nan")
        area_mean = nan if missing else float(e["area_frac"].astype("float32").mean())
        rows.append({
            "month": m, "n_days": len(g), "n_eligible": len(e), "n_rejected": n_rej,
            "max_consec_rejected": run, "missing": missing,
            "area_mean": area_mean,
            "event_days": nan if missing else float((e["area_frac"] > area_thresh).sum()),
            "max_area_frac": nan if missing else float(e["area_frac"].max()),
            "max_Ibar": nan if missing else float(e["Ibar"].max()),
            "max_Dbar": nan if missing else float(e["Dbar"].max()),
            "has_reduced_zero": (not missing) and area_mean == 0 and bool(e["coverage_reduced"].any()),
            "provisional": bool((src.loc[g.index] == SOURCE_TAIL).any()),
            "complete": len(g) == m.days_in_month,
        })
    return pd.DataFrame(rows)


def annual_summary(days: pd.DataFrame, area_thresh: float) -> pd.DataFrame:
    """Annual burden from classified days over eligible days only (rejected days never count as 0)."""
    d = days.copy()
    d["year"] = d["date"].dt.year
    e = d[d["eligible"]]
    out = e.groupby("year").agg(
        n_eligible=("date", "count"),
        max_af=("area_frac", "max"),
        mean_af=("area_frac", "mean"),
        event_days=("area_frac", lambda x: int((x > area_thresh).sum())),
        max_Ibar=("Ibar", "max"),
        max_Dbar=("Dbar", "max"),
        max_Cbar=("Cbar", "max"),
    )
    out["n_rejected"] = d.groupby("year")["eligible"].apply(lambda s: int((~s).sum()))
    out["rows"] = d.groupby("year")["date"].count()
    return out.reset_index()


# ---------------------------------------------------------------------------
# Map rule: detected area is A·V·R; unscorable cells grey; excluded cells never coloured
# ---------------------------------------------------------------------------
CELL_HIDDEN = 0      # R = 0 (outside the zone or one of the 142 excluded cells): not drawn
CELL_SCORED = 1      # retained and scorable (V = 1): metric drawn where non-zero
CELL_ICE = 2         # retained, observed masked ice (reason 2): drawn in the ice colour
CELL_UNKNOWN = 3     # retained, otherwise unscorable (absent / missing SST / unknown ice / no θ90): grey

REASON_OBSERVED_ICE = 2


def map_cells(metric: str, values: np.ndarray, A: np.ndarray, V: np.ndarray, R: np.ndarray,
              reason: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """One day's map: (metric values to colour, cell class) on the (lat, lon) grid.

    Detected-event metrics (A, I, D, C) are shown only where A·V·R = 1; exceedance ``x`` only where
    V·R = 1 and x > 0. Everything else is NaN. The class array says how undrawn cells are painted.
    """
    R1 = np.asarray(R).astype(bool)
    V1 = np.asarray(V).astype(bool) & R1
    det = np.asarray(A).astype(bool) & V1
    vals = np.asarray(values, dtype=float)
    if metric == "A":
        out = np.where(det, 1.0, np.nan)
    elif metric == "x":
        out = np.where(V1 & (vals > 0), vals, np.nan)
    else:
        out = np.where(det & (vals > 0), vals, np.nan)
    cls = np.full(R1.shape, CELL_HIDDEN, dtype=np.int8)
    cls[R1 & ~V1] = CELL_UNKNOWN
    cls[R1 & ~V1 & (np.asarray(reason) == REASON_OBSERVED_ICE)] = CELL_ICE
    cls[V1] = CELL_SCORED
    return out, cls
