"""The live tail: a nightly, UNCERTIFIED extension of the board's heatwave record past the sealed vintage.

CLI: python -m mhw.tail init --root DIR --release DIR --record DIR
     python -m mhw.tail run  --root DIR --release DIR --record DIR --publish DIR
                             [--through YYYY-MM-DD] [--start 1982-01-01] [--blank-rule record|flag]
                             [--skip-fetch] [--lookback-days 60]

Authority: Col. Raj's release of 1 Dec 2026 (admin GO note 20261201-01, def58bdf…): the live board moves to
vintage #8 (D1F) and shows the days after 31 Aug 2026 as a live tail "computed under the D1F rules: the frozen
109-cell footprint, the 142 ice-reliability exclusions, θ90 and μ as in #8". The tail is not a registered
vintage, is never sealed, may change nightly and cannot be cited.

What one run does (fail-closed; any failure publishes nothing and leaves the previous tail in place):

1. **Inputs.** The run root holds the 540 zone-year OISST files of vintage #8. Every 1982–2025 file must hash
   to its MANIFEST row (``config/d1f_inputs_sha256.txt``); every 2026 file must still hold the sealed 2026
   days unchanged (decoded identity against the reference copy kept at ``init``; never-shrink). Then NCEI
   per-day files are appended (final where published, else preliminary, upgraded later) by
   :mod:`mhw.fetch.ncei_update`. Nothing is ever re-fetched from the PFEG aggregate.
2. **Per-day gates on the new days** (GO note, condition 4):
   (a) finite SST at any of the 109 footprint-excluded cells → **STOP** for review;
   (b) OISST version: every new per-day file must carry ``product_version = "Version v02r01"`` and the v2.1
       title/DOI → else STOP;
   (c) a new day whose ice field is absent in every zone (a new global outage day) → flagged for every zone.
3. **Engine.** One detection over the whole series (``--start`` … through), the same D1F code and frozen
   policy tables, θ90/μ copied from the sealed record (never rebuilt), in fresh output folders. The
   certified-window stop is lifted only to the tail end (``MHW_D1_TAIL_END``).
4. **Gate against the sealed record.** Over 1982-01-01 … 2026-08-31 the tail run must reproduce vintage #8:
   coverage identical; aggregates identical except record-edge revisions (an event that was censored at 31 Aug
   and continues: A-derived columns may change on the last 7 certified days, the onset rate on the start day of
   such an event). Every revised (zone, date, column) is listed with its cause; anything else → FAIL.
5. **Blank-ice census** (condition 2): for every new day and leaf zone, the share of retained cells whose ice
   value is blank; a region-wide blank day is ≥ 99 % blank on a day of year when ice is observed in the zone in
   ≥ 50 % of the years 2005–2024 (``config/tail_blank_climatology.csv``). Runs are written to
   ``blank_runs.csv``; runs of ≥ 5 days are reported in ``TAIL.json`` for admin. Under ``--blank-rule record``
   (the frozen truth table: an ordinary blank is inferred open) the days stay scored; under ``flag`` every
   region-wide blank day is written to ``tail_flags.csv`` and the board shows it as not scored.
6. **Publish** atomically into ``--publish`` (``TAIL.json``, aggregates, coverage, the tail-year state stores,
   ``tail_flags.csv``, ``blank_runs.csv``, ``edge_revisions.csv``, ``TAIL_SHA256SUMS``); the previous tail is
   kept as ``<publish>.prev``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import traceback
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from mhw import record

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LEAVES = ["sebs", "nbs", "wgoa", "egoa", "ai_west", "ai_central", "ai_east", "chukchi", "beaufort"]
PARENTS = {"ebs": ("sebs", "nbs"), "goa": ("wgoa", "egoa"), "ai": ("ai_west", "ai_central", "ai_east")}
PRODUCTS = LEAVES + list(PARENTS)

# OISST v2.1 identity of every new per-day file (gate 4b). From the final file of 2026-08-31.
OISST_PRODUCT_VERSION = "Version v02r01"
OISST_TITLE_PREFIX = ("NOAA/NCEI 1/4 Degree Daily Optimum Interpolation Sea Surface Temperature (OISST) "
                      "Analysis, Version 2.1")
OISST_DOI = "https://doi.org/10.25921/RE9P-PT57"

# Record-edge tolerance (gate 4): an event needs 5 consecutive exceedance days and may bridge a 2-day gap, so
# a run that was too short at 31 Aug can qualify once September is known and change A on the last 7 days.
EDGE_DAYS = 7
A_COLUMNS_MAY_REVISE_FROM = record.CERTIFIED_THROUGH - timedelta(days=EDGE_DAYS - 1)   # 2026-08-25
ONSET_MAY_REVISE_FROM = date(record.CERTIFIED_THROUGH.year, record.CERTIFIED_THROUGH.month, 1)  # 2026-08-01

# Blank-ice census
BLANK_SHARE_MIN = 0.99
P_OBS_MIN = 0.50
REPORT_MIN_DAYS = 5
BLANK_CLASSES = (3, 4, 5, 6)          # ice_class codes for a blank raw ice value (mhw.eligibility.ICE_CLASS)
RETAINED_EXCLUDED_CLASSES = ()


class TailStop(RuntimeError):
    """A fail-closed gate stopped the tail; nothing is published."""


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def _log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}Z] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Frozen tables
# ---------------------------------------------------------------------------
def read_inputs_list(path: Path | None = None) -> dict[str, str]:
    p = path or PROJECT_ROOT / "config" / "d1f_inputs_sha256.txt"
    out = {}
    for line in p.read_text().splitlines():
        if line.startswith("#") or not line.strip():
            continue
        h, name = line.split()
        out[name] = h
    if len(out) != 540:
        raise TailStop(f"{p}: expected 540 input hashes, found {len(out)}")
    return out


def read_blank_climatology(path: Path | None = None) -> pd.DataFrame:
    p = path or PROJECT_ROOT / "config" / "tail_blank_climatology.csv"
    df = pd.read_csv(p, comment="#")
    need = {"zone", "doy", "p_obs"}
    if not need <= set(df.columns):
        raise TailStop(f"{p}: columns {sorted(df.columns)} lack {sorted(need)}")
    return df


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested)
# ---------------------------------------------------------------------------
def check_oisst_attrs(attrs: dict) -> list[str]:
    """Problems with one per-day NCEI file's global attributes (empty list = same OISST version)."""
    bad = []
    if str(attrs.get("product_version", "")) != OISST_PRODUCT_VERSION:
        bad.append(f"product_version={attrs.get('product_version')!r}")
    if not str(attrs.get("title", "")).startswith(OISST_TITLE_PREFIX):
        bad.append(f"title={str(attrs.get('title'))[:60]!r}")
    if str(attrs.get("metadata_link", "")) != OISST_DOI:
        bad.append(f"metadata_link={attrs.get('metadata_link')!r}")
    for k in ("geospatial_lat_resolution", "geospatial_lon_resolution"):
        if str(attrs.get(k, "")) != "0.25":
            bad.append(f"{k}={attrs.get(k)!r}")
    return bad


def earliest_onset(active: np.ndarray, duration: np.ndarray, end: date) -> date | None:
    """Start day of the longest-running event active on ``end`` (D = running duration on active cells)."""
    a = np.asarray(active).astype(bool)
    if not a.any():
        return None
    mx = float(np.nanmax(np.where(a, np.asarray(duration, dtype=float), 0.0)))
    return end - timedelta(days=int(mx) - 1) if mx >= 1 else None


def onset_revise_from(record_dir: Path, zone: str) -> date:
    """First day on which the sealed onset rate may legitimately differ for ``zone``: the start of the
    oldest event still active on the certified end day (its peak, hence its onset rate, can move once the
    days after the edge are seen), floored by the generic edge window."""
    import xarray as xr
    end = record.CERTIFIED_THROUGH
    store = record_dir / "states_grid" / f"states_{zone}_{end.year}-01-01_{end.isoformat()}.zarr"
    if not store.exists():
        raise TailStop(f"sealed state store for {zone} ending {end} not found: {store}")
    with xr.open_zarr(str(store), consolidated=False) as ds:
        t = pd.DatetimeIndex(ds.time.values).normalize()
        idx = np.flatnonzero(t == pd.Timestamp(end))
        if len(idx) != 1:
            raise TailStop(f"{store.name}: certified end day {end} not in the store")
        onset = earliest_onset(ds["A"].isel(time=int(idx[0])).values, ds["D"].isel(time=int(idx[0])).values, end)
    return min(onset, A_COLUMNS_MAY_REVISE_FROM) if onset else A_COLUMNS_MAY_REVISE_FROM


def classify_revision(day: date, column: str, obar_from: date | None = None) -> str | None:
    """Cause of an allowed record-edge revision, or None when the difference is NOT allowed.

    Columns derived from the active flag (area, intensity, duration, cumulative, counts) may change only in
    the last ``EDGE_DAYS`` certified days. The onset rate depends on an event's peak, so it may change on
    any day from ``obar_from`` — the start of the oldest event still active at the edge (see
    :func:`onset_revise_from`); without that date only the generic edge window is allowed."""
    if column.startswith("Obar") or column.startswith("onset"):
        if day >= (obar_from or A_COLUMNS_MAY_REVISE_FROM):
            return "onset rate of an event that continues past 31 Aug (peak seen after the edge)"
        return None
    if day >= A_COLUMNS_MAY_REVISE_FROM:
        return "record-edge event: qualification/bridging completed by days after 31 Aug"
    return None


def compare_frames(sealed: pd.DataFrame, tail: pd.DataFrame, zone: str,
                   through: date = record.CERTIFIED_THROUGH, obar_from: date | None = None) -> tuple[list[dict], list[str]]:
    """Cell-by-cell comparison of two region_daily frames over dates ≤ ``through``.

    Returns (revisions, violations): revisions are allowed differences with their cause; violations are
    human-readable descriptions of differences the gate does not allow (empty = PASS)."""
    s = sealed.copy()
    t = tail.copy()
    s["date"] = pd.to_datetime(s["date"]).dt.normalize()
    t["date"] = pd.to_datetime(t["date"]).dt.normalize()
    s = s[s["date"].dt.date <= through].set_index("date").sort_index()
    t = t[t["date"].dt.date <= through].set_index("date").sort_index()
    revisions, violations = [], []
    if not s.index.equals(t.index):
        violations.append(f"{zone}: date axis differs over the certified period "
                          f"({len(s)} sealed rows vs {len(t)} tail rows)")
        return revisions, violations
    cols = [c for c in s.columns if c in t.columns]
    missing = sorted(set(s.columns) - set(t.columns))
    if missing:
        violations.append(f"{zone}: tail lacks columns {missing}")
    for c in cols:
        a, b = s[c].to_numpy(), t[c].to_numpy()
        if np.issubdtype(a.dtype, np.number) and np.issubdtype(b.dtype, np.number):
            diff = ~np.isclose(a.astype(float), b.astype(float), rtol=0, atol=0, equal_nan=True)
        else:
            diff = pd.Series(a).astype(str).to_numpy() != pd.Series(b).astype(str).to_numpy()
        for i in np.flatnonzero(diff):
            d = s.index[i].date()
            cause = classify_revision(d, c, obar_from)
            row = {"zone": zone, "date": d.isoformat(), "column": c, "sealed": a[i], "tail": b[i]}
            if cause is None:
                violations.append(f"{zone} {d} {c}: sealed {a[i]!r} vs tail {b[i]!r} (outside the edge rule)")
            else:
                revisions.append({**row, "cause": cause})
    return revisions, violations


def blank_runs(days: pd.DataFrame, clim: pd.DataFrame, *, share_min: float = BLANK_SHARE_MIN,
               p_obs_min: float = P_OBS_MIN) -> pd.DataFrame:
    """Region-wide blank-ice runs from a per-(zone, date) census frame with ``share_blank``.

    A candidate day has share_blank ≥ share_min on a day of year with climatological p_obs ≥ p_obs_min.
    Returns one row per run: zone, start, end, days, max_share_blank, n_retained."""
    d = days.copy()
    d["date"] = pd.to_datetime(d["date"]).dt.normalize()
    d["doy"] = d["date"].dt.dayofyear
    d = d.merge(clim[["zone", "doy", "p_obs"]], on=["zone", "doy"], how="left")
    d["cand"] = (d["share_blank"] >= share_min) & (d["p_obs"].fillna(0) >= p_obs_min)
    rows = []
    for z, g in d.sort_values("date").groupby("zone", sort=True):
        run_start = None
        prev = None
        peak = 0.0
        n = 0
        for _, r in g.iterrows():
            if r["cand"] and (run_start is not None) and prev is not None and (r["date"] - prev).days == 1:
                n += 1
                peak = max(peak, float(r["share_blank"]))
                prev = r["date"]
                continue
            if run_start is not None:
                rows.append({"zone": z, "start": run_start.date().isoformat(), "end": prev.date().isoformat(),
                             "days": n, "max_share_blank": round(peak, 4),
                             "n_retained": int(g["n_retained"].iloc[0]) if "n_retained" in g else None})
                run_start = None
            if r["cand"]:
                run_start, prev, peak, n = r["date"], r["date"], float(r["share_blank"]), 1
        if run_start is not None:
            rows.append({"zone": z, "start": run_start.date().isoformat(), "end": prev.date().isoformat(),
                         "days": n, "max_share_blank": round(peak, 4),
                         "n_retained": int(g["n_retained"].iloc[0]) if "n_retained" in g else None})
    return pd.DataFrame(rows, columns=["zone", "start", "end", "days", "max_share_blank", "n_retained"])


def flags_from_runs(runs: pd.DataFrame, reason: str = "region-wide blank ice run (flag rule)") -> pd.DataFrame:
    """One flag row per zone-day of every run, parents flagged whenever a member leaf is."""
    rows = []
    for _, r in runs.iterrows():
        for d in pd.date_range(r["start"], r["end"], freq="D"):
            rows.append({"zone": r["zone"], "date": d.date().isoformat(), "reason": reason})
    f = pd.DataFrame(rows, columns=["zone", "date", "reason"])
    extra = []
    for p, members in PARENTS.items():
        for d in sorted(set(f.loc[f["zone"].isin(members), "date"])):
            extra.append({"zone": p, "date": d, "reason": reason + " in a member zone"})
    return pd.concat([f, pd.DataFrame(extra, columns=f.columns)], ignore_index=True)


# ---------------------------------------------------------------------------
# Run root
# ---------------------------------------------------------------------------
def _clone(src: Path, dst: Path) -> None:
    """Copy-on-write clone where the filesystem supports it (APFS), else a plain copy."""
    if sys.platform == "darwin":
        r = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True)
        if r.returncode == 0:
            return
    shutil.copyfile(src, dst)


def init_root(root: Path, release: Path, record_dir: Path) -> None:
    """Create the persistent tail run root from the sealed release and the staged record."""
    if root.exists() and any(root.iterdir()):
        raise TailStop(f"{root} exists and is not empty")
    payload = release / "payload"
    want = read_inputs_list()
    (root / "data" / "raw").mkdir(parents=True)
    (root / "reference").mkdir()
    _log(f"init: cloning 540 inputs from {payload / 'inputs/raw'}")
    for name, h in want.items():
        src = payload / "inputs" / "raw" / name
        if _sha(src) != h:
            raise TailStop(f"release input {name} does not match its manifest row")
        _clone(src, root / "data" / "raw" / name)
        if name.endswith(f"_{record.CERTIFIED_THROUGH.year}.nc"):
            _clone(src, root / "reference" / name)      # the sealed version of the current-year file
    for sub in ("masks", "weights"):
        shutil.copytree(payload / "inputs" / sub, root / "data" / "derived" / sub)
    shutil.copytree(record_dir / "climatology", root / "data" / "derived" / "climatology")
    shutil.copytree(PROJECT_ROOT / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(PROJECT_ROOT / "config", root / "config")
    (root / "data" / "incoming" / "ncei_daily").mkdir(parents=True)
    commit = _git_commit()
    (root / "SOURCE_COMMIT").write_text((commit or "unknown") + "\n")
    (root / "ROOT.json").write_text(json.dumps({
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "release": str(release), "record_dir": str(record_dir), "board_commit": commit,
        "record_id": record.RECORD_ID}, indent=1) + "\n")
    _log(f"init: root ready at {root} (board commit {commit})")


def _git_commit() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(PROJECT_ROOT), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:
        return None


def verify_inputs(root: Path) -> dict:
    """1982–2025 files hash-identical to vintage #8; current-year files hold the sealed days unchanged."""
    import xarray as xr
    want = read_inputs_list()
    raw = root / "data" / "raw"
    n_ok = 0
    for name, h in want.items():
        p = raw / name
        if not p.exists():
            raise TailStop(f"input missing: {name}")
        if name.endswith(f"_{record.CERTIFIED_THROUGH.year}.nc"):
            ref = root / "reference" / name
            with xr.open_dataset(ref) as a, xr.open_dataset(p) as b:
                ta = pd.DatetimeIndex(a.time.values)
                tb = pd.DatetimeIndex(b.time.values)
                idx = tb.get_indexer(ta)
                if (idx < 0).any():
                    raise TailStop(f"{name}: a sealed day is missing from the tail input (never-shrink)")
                for v in ("sst", "ice"):
                    if not np.array_equal(a[v].values, b[v].values[idx], equal_nan=True):
                        raise TailStop(f"{name}: sealed day values changed ({v})")
            n_ok += 1
        else:
            if _sha(p) != h:
                raise TailStop(f"{name}: sha256 differs from vintage #8 input")
            n_ok += 1
    return {"inputs_verified": n_ok}


def fetch_inputs(root: Path, through: date | None, lookback: int) -> dict:
    """Append new NCEI days to the current-year files (final, else preliminary) and report."""
    from mhw.fetch import ncei_update
    today = (through + timedelta(days=1)) if through else pd.Timestamp.utcnow().date()
    raw = root / "data" / "raw"
    ncei_dir = root / "data" / "incoming" / "ncei_daily"
    rep = ncei_update.run(today, lookback, ncei_dir, raw)
    counts: dict[str, int] = {}
    for _, _, act in rep:
        counts[act] = counts.get(act, 0) + 1
    prelim = sorted(d.isoformat() for d in ncei_update.load_prelim(raw))
    return {"fetched_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "actions": counts, "preliminary_days": prelim}


def tail_end(root: Path) -> date | None:
    """Last day held in every current-year zone file (the safe engine end), or None if ≤ certified end."""
    from mhw.fetch.ncei_update import last_common_day
    y = record.CERTIFIED_THROUGH.year
    d = last_common_day(root / "data" / "raw", y + 1) or last_common_day(root / "data" / "raw", y)
    return d if d and d > record.CERTIFIED_THROUGH else None


def _fetch_day_file(d: date, ncei_dir: Path, listings: dict[str, dict]) -> Path | None:
    """Download NCEI's per-day file for ``d`` (final, else preliminary) into ``ncei_dir``; None if unlisted."""
    from mhw.fetch import ncei_update
    ym = d.strftime("%Y%m")
    if ym not in listings:
        listings[ym] = ncei_update.fetch_listing(ym)
    av = listings[ym].get(d, {})
    name = av.get("final") or av.get("preliminary")
    return ncei_update.download(name, ncei_dir) if name else None


def gate_new_days(root: Path, release: Path, through: date) -> dict:
    """Gates (a) footprint cells, (b) OISST version, (c) new global outage days, over the new days."""
    import xarray as xr
    new_days = pd.date_range(record.CERTIFIED_THROUGH + timedelta(days=1), through, freq="D")
    fp = pd.read_csv(release / "payload" / "policy" / "D1F-footprint" / "footprint_exclusions.csv")
    raw = root / "data" / "raw"
    out: dict = {"new_days": len(new_days), "footprint_hits": [], "version_checked": 0, "outage_days": [],
                 "domain_blank_days": [], "global_ice_cells": {}}
    ice_absent_all = {d: True for d in new_days}
    for z in PRODUCTS:
        files = sorted(raw.glob(f"oisst_{z}_{record.CERTIFIED_THROUGH.year}.nc")) + \
                sorted(raw.glob(f"oisst_{z}_{record.CERTIFIED_THROUGH.year + 1}.nc"))
        with xr.open_mfdataset(files, combine="by_coords") as ds:
            t = pd.DatetimeIndex(ds.time.values).normalize()
            sel = t.isin(new_days)
            if not sel.any():
                continue
            sst = ds["sst"].values[sel]
            ice = ds["ice"].values[sel]
            tt = t[sel]
            lats, lons = ds.lat.values, ds.lon.values
        # ice absent over this zone on a new day (information only: a domain-wide blank is NOT an outage —
        # at the September minimum the whole domain can be ice-free; the census covers region-wide blanks)
        for i, d in enumerate(tt):
            if np.isfinite(ice[i]).any():
                ice_absent_all[d] = False
        # (a) SST at an excluded cell
        cells = fp[fp["zone"] == z]
        for _, c in cells.iterrows():
            iy = np.where(np.isclose(lats, c["lat"]))[0]
            ix = np.where(np.isclose(lons, c["lon"]))[0]
            if len(iy) != 1 or len(ix) != 1:
                continue
            hit = np.isfinite(sst[:, iy[0], ix[0]])
            for i in np.flatnonzero(hit):
                out["footprint_hits"].append({"zone": z, "cell_id": c["cell_id"], "date": tt[i].date().isoformat(),
                                              "sst": float(sst[i, iy[0], ix[0]])})
    if out["footprint_hits"]:
        raise TailStop(f"SST appeared at {len(out['footprint_hits'])} excluded footprint cell-day(s): "
                       f"{out['footprint_hits'][:3]} … — tail stopped for review (GO note 4a)")
    out["domain_blank_days"] = sorted(d.date().isoformat() for d, absent in ice_absent_all.items() if absent)
    # (b) OISST version of every new per-day file we hold, and (c) the record's outage test on the same file:
    # a global outage day has not one ice value anywhere on Earth (mhw.climatology.ice_outage; 171 such days
    # in the sealed record). Such a day is flagged for every zone until admin rules on it (note 05 §4).
    ncei_dir = root / "data" / "incoming" / "ncei_daily"
    log_p = root / "version_log.json"
    seen = json.loads(log_p.read_text()) if log_p.exists() else {}
    listings: dict[str, dict] = {}
    for d in new_days:
        key = d.strftime("%Y%m%d")
        cands = sorted(ncei_dir.glob(f"oisst-avhrr-v02r01.{key}*.nc"))
        if not cands and key in seen:          # checked on an earlier night; the per-day file is gone
            out["version_checked"] += 1
            n_prev = seen[key].get("global_ice_cells")
            if n_prev is not None:
                out["global_ice_cells"][d.date().isoformat()] = n_prev
                if n_prev == 0:
                    out["outage_days"].append(d.date().isoformat())
            continue
        if not cands:
            # A new day already held in the frozen inputs (the release's current-year files run past the
            # certified end, to 2026-09-30) has no per-day file here: fetch it from NCEI for the check.
            got = _fetch_day_file(d.date(), ncei_dir, listings)
            if got is None:
                raise TailStop(f"no per-day NCEI file held or listed for {d.date()} and no earlier version "
                               "check on record")
            cands = [got]
        for p in cands:
            with xr.open_dataset(p) as ds:
                bad = check_oisst_attrs(dict(ds.attrs))
                n_ice = int(np.isfinite(ds["ice"].values).sum())
            out["global_ice_cells"][d.date().isoformat()] = n_ice
            if n_ice == 0:
                out["outage_days"].append(d.date().isoformat())
            if bad:
                raise TailStop(f"{p.name}: OISST version differs from v2.1 ({'; '.join(bad)}) — a new version "
                               "needs a fresh footprint review (GO note 4b)")
            seen[key] = {"file": p.name, "product_version": OISST_PRODUCT_VERSION, "global_ice_cells": n_ice}
        out["version_checked"] += 1
    log_p.write_text(json.dumps(seen, indent=0, sort_keys=True))
    return out


def engine_env(root: Path, release: Path, through: date) -> dict:
    """The frozen D1F run environment: frozen source copy, policy dirs from the release payload, tail end."""
    payload = release / "payload"
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1", "MHW_FROZEN_INPUTS": "1",
        "MHW_ICE_POLICY": "d1", "MHW_REPORTING_DOMAIN": "d1f", "MHW_D1_TAIL_END": through.isoformat(),
        "MHW_D1_POLICY_DIR": str(payload / "policy" / "D1-policy"),
        "MHW_D1_HISTORY_MAP": str(payload / "policy_runtime" / "history_map" / "history_exemption_map.csv"),
        "MHW_D1F_FOOTPRINT_DIR": str(payload / "policy" / "D1F-footprint"),
    })
    env.pop("MHW_EXEC_RECORD", None)
    return env


def run_engine(root: Path, release: Path, start: date, through: date, python: str) -> dict:
    """Fresh detection over start…through for all 12 products with the frozen D1F code and policy."""
    for sub in ("states_grid", "aggregates_region", "risk"):
        shutil.rmtree(root / "data" / "derived" / sub, ignore_errors=True)
    env = engine_env(root, release, through)
    (root / "logs").mkdir(exist_ok=True)
    t0 = datetime.now(timezone.utc)
    for z in PRODUCTS:
        _log(f"engine: {z} {start} → {through}")
        code = ("import sys; from mhw.states.update_states import backfill_main; "
                f"backfill_main(['--region', '{z}', '--start', '{start}', '--end', '{through}', '--skip-risk'])")
        with open(root / "logs" / f"backfill_{z}.log", "w") as lf:
            r = subprocess.run([python, "-c", code], cwd=root, env=env, stdout=lf, stderr=subprocess.STDOUT)
        if r.returncode != 0:
            tail = (root / "logs" / f"backfill_{z}.log").read_text().splitlines()[-20:]
            raise TailStop(f"engine failed for {z} (rc={r.returncode}):\n" + "\n".join(tail))
    return {"engine_started_utc": t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "engine_seconds": round((datetime.now(timezone.utc) - t0).total_seconds())}


_COVERAGE_CODE = r"""
import sys, shutil
from pathlib import Path
import pandas as pd, xarray as xr
from mhw.states.aggregates import _load_mask_weights, coverage_daily
root = Path(sys.argv[1]); products = sys.argv[2].split(",")
out_dir = root / "out" / "coverage_daily"
shutil.rmtree(root / "out", ignore_errors=True)
out_dir.mkdir(parents=True)
for z in products:
    frames = []
    for p in sorted((root / "data" / "derived" / "states_grid").glob(f"states_{z}_[0-9]*.zarr")):
        ds = xr.open_zarr(str(p), consolidated=False)
        mask, weights = _load_mask_weights(z, ds["lat"].values, ds["lon"].values)
        frames.append(coverage_daily(ds, mask, weights))
        ds.close()
    cov = pd.concat(frames, ignore_index=True).sort_values("date").reset_index(drop=True)
    cov.to_csv(out_dir / f"coverage_daily_{z}.csv", index=False)
"""


def build_coverage(root: Path, release: Path, through: date, python: str) -> None:
    """Coverage sidecars for every product from the run's own state stores, computed in the frozen
    environment (same source copy, policy and masks as the engine) so the footprint check applies."""
    (root / "logs").mkdir(exist_ok=True)
    with open(root / "logs" / "coverage.log", "w") as lf:
        r = subprocess.run([python, "-c", _COVERAGE_CODE, str(root), ",".join(PRODUCTS)], cwd=root,
                           env=engine_env(root, release, through), stdout=lf, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        tail = (root / "logs" / "coverage.log").read_text().splitlines()[-20:]
        raise TailStop(f"coverage build failed (rc={r.returncode}):\n" + "\n".join(tail))


def gate_against_record(root: Path, record_dir: Path) -> tuple[list[dict], dict]:
    """Aggregates and coverage of the tail run vs the sealed record over the certified period."""
    revisions: list[dict] = []
    violations: list[str] = []
    windows: dict[str, str] = {}
    for z in PRODUCTS:
        s = pd.read_parquet(record_dir / "aggregates_region" / f"region_daily_{z}.parquet")
        t = pd.read_parquet(root / "data" / "derived" / "aggregates_region" / f"region_daily_{z}.parquet")
        of = onset_revise_from(record_dir, z)
        windows[z] = of.isoformat()
        rev, bad = compare_frames(s, t, z, obar_from=of)
        revisions += rev
        violations += bad
        cs = pd.read_csv(record_dir / "coverage_daily" / f"coverage_daily_{z}.csv")
        ct = pd.read_csv(root / "out" / "coverage_daily" / f"coverage_daily_{z}.csv")
        cs["date"] = pd.to_datetime(cs["date"])
        ct["date"] = pd.to_datetime(ct["date"])
        ct = ct[ct["date"] <= pd.Timestamp(record.CERTIFIED_THROUGH)].reset_index(drop=True)
        cs = cs[cs["date"] <= pd.Timestamp(record.CERTIFIED_THROUGH)].reset_index(drop=True)
        if len(cs) != len(ct) or not cs["date"].equals(ct["date"]):
            violations.append(f"{z}: coverage date axis differs")
            continue
        for c in cs.columns:
            if c == "date" or c not in ct.columns:
                continue
            a, b = cs[c].to_numpy(), ct[c].to_numpy()
            same = (np.allclose(a.astype(float), b.astype(float), rtol=0, atol=1e-12, equal_nan=True)
                    if np.issubdtype(a.dtype, np.number) else (a.astype(str) == b.astype(str)).all())
            if not same:
                if c in ("share_detected",) or c.startswith("detected"):
                    # detected area follows A and may move on the edge days only
                    d = cs["date"].dt.date.to_numpy()
                    idx = np.flatnonzero(~np.isclose(a.astype(float), b.astype(float), equal_nan=True))
                    for i in idx:
                        cause = classify_revision(d[i], "area_frac")
                        if cause is None:
                            violations.append(f"{z} coverage {c} differs on {d[i]} (outside the edge rule)")
                        else:
                            revisions.append({"zone": z, "date": d[i].isoformat(), "column": f"coverage:{c}",
                                              "sealed": a[i], "tail": b[i], "cause": cause})
                else:
                    violations.append(f"{z}: coverage column {c} differs over the certified period")
    if violations:
        raise TailStop("the tail run does not reproduce the sealed record:\n  " + "\n  ".join(violations[:25])
                       + (f"\n  … {len(violations) - 25} more" if len(violations) > 25 else ""))
    return revisions, {"edge_revisions": len(revisions), "obar_revise_from": windows}


def census(root: Path, through: date) -> pd.DataFrame:
    """Per (leaf zone, new day): share of retained cells with a blank raw ice value, plus the retained count."""
    import xarray as xr
    rows = []
    for z in LEAVES:
        for p in sorted((root / "data" / "derived" / "states_grid").glob(f"states_{z}_[0-9]*.zarr")):
            ds = xr.open_zarr(str(p), consolidated=False)
            t = pd.DatetimeIndex(ds.time.values).normalize()
            sel = (t > pd.Timestamp(record.CERTIFIED_THROUGH)) & (t <= pd.Timestamp(through))
            if not sel.any():
                ds.close()
                continue
            R = ds["R"].values.astype(bool)
            ic = ds["ice_class"].values[sel][:, R]
            blank = np.isin(ic, BLANK_CLASSES).sum(1) / R.sum()
            rows.append(pd.DataFrame({"zone": z, "date": t[sel], "share_blank": blank, "n_retained": int(R.sum())}))
            ds.close()
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(
        columns=["zone", "date", "share_blank", "n_retained"])


def publish(root: Path, publish_dir: Path, meta: dict, flags: pd.DataFrame, runs: pd.DataFrame,
            revisions: list[dict]) -> Path:
    """Assemble the tail folder atomically; keep the previous one as ``<publish>.prev``."""
    tmp = publish_dir.with_name(publish_dir.name + ".tmp")
    prev = publish_dir.with_name(publish_dir.name + ".prev")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "aggregates_region").mkdir(parents=True)
    (tmp / "coverage_daily").mkdir()
    (tmp / "states_grid").mkdir()
    for z in PRODUCTS:
        shutil.copyfile(root / "data" / "derived" / "aggregates_region" / f"region_daily_{z}.parquet",
                        tmp / "aggregates_region" / f"region_daily_{z}.parquet")
        shutil.copyfile(root / "out" / "coverage_daily" / f"coverage_daily_{z}.csv",
                        tmp / "coverage_daily" / f"coverage_daily_{z}.csv")
        for p in sorted((root / "data" / "derived" / "states_grid").glob(f"states_{z}_[0-9]*.zarr")):
            end = p.name.rsplit("_", 1)[1].replace(".zarr", "")
            if end > record.CERTIFIED_THROUGH.isoformat():
                shutil.copytree(p, tmp / "states_grid" / p.name)
    flags.to_csv(tmp / "tail_flags.csv", index=False)
    runs.to_csv(tmp / "blank_runs.csv", index=False)
    pd.DataFrame(revisions, columns=["zone", "date", "column", "sealed", "tail", "cause"]).to_csv(
        tmp / "edge_revisions.csv", index=False)
    (tmp / "TAIL.json").write_text(json.dumps(meta, indent=1, default=str) + "\n")
    sums = []
    for p in sorted(tmp.rglob("*")):
        if p.is_file() and p.name != "TAIL_SHA256SUMS":
            sums.append(f"{_sha(p)}  {p.relative_to(tmp)}")
    (tmp / "TAIL_SHA256SUMS").write_text("\n".join(sums) + "\n")
    shutil.rmtree(prev, ignore_errors=True)
    if publish_dir.exists():
        publish_dir.rename(prev)
    tmp.rename(publish_dir)
    return publish_dir


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def run(root: Path, release: Path, record_dir: Path, publish_dir: Path, *, through: date | None,
        start: date, blank_rule: str, skip_fetch: bool, lookback: int, python: str) -> dict:
    meta: dict = {"status": "running", "record_id": record.RECORD_ID,
                  "certified_through": record.CERTIFIED_THROUGH.isoformat(),
                  "produced_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "pipeline_commit": (root / "SOURCE_COMMIT").read_text().strip() if (root / "SOURCE_COMMIT").exists() else None,
                  "board_commit": _git_commit(), "blank_rule": blank_rule, "start": start.isoformat(),
                  "label": record.TAIL_LABEL, "gates": {}}
    try:
        _log("verify inputs")
        meta["gates"]["inputs"] = verify_inputs(root)
        if not skip_fetch:
            _log("fetch NCEI days")
            meta["fetch"] = fetch_inputs(root, through, lookback)
        end = tail_end(root)
        if end is None:
            meta["status"] = "no_tail"
            meta["reason"] = "no complete day beyond the certified end in the inputs"
            return meta
        if through and through < end:
            end = through
        meta["through"] = end.isoformat()
        _log(f"gates on new days through {end}")
        meta["gates"]["new_days"] = gate_new_days(root, release, end)
        _log("engine")
        meta["gates"]["engine"] = run_engine(root, release, start, end, python)
        _log("coverage")
        build_coverage(root, release, end, python)
        _log("gate against the sealed record")
        revisions, g = gate_against_record(root, record_dir)
        meta["gates"]["record"] = g
        _log("blank-ice census")
        cen = census(root, end)
        runs = blank_runs(cen, read_blank_climatology())
        reports = runs[runs["days"] >= REPORT_MIN_DAYS].to_dict("records")
        flags = flags_from_runs(runs) if blank_rule == "flag" else pd.DataFrame(columns=["zone", "date", "reason"])
        for d in meta["gates"]["new_days"]["outage_days"]:
            for z in PRODUCTS:
                flags = pd.concat([flags, pd.DataFrame([{"zone": z, "date": d,
                                                         "reason": "ice field absent in every zone (new outage day)"}])],
                                  ignore_index=True)
        meta.update({"status": "ok", "n_flagged": int(len(flags)), "n_blank_runs": int(len(runs)),
                     "reports_for_admin": reports, "n_edge_revisions": len(revisions)})
        out = publish(root, publish_dir, meta, flags, runs, revisions)
        _log(f"published {out} through {end}: {len(flags)} flagged zone-days, {len(runs)} blank runs "
             f"({len(reports)} reportable), {len(revisions)} edge revisions")
        return meta
    except TailStop as e:
        meta["status"] = "stopped"
        meta["reason"] = str(e)
        _log(f"STOPPED: {e}")
        (root / "LAST_STOP.json").write_text(json.dumps(meta, indent=1, default=str) + "\n")
        return meta
    except Exception as e:   # any other failure is also a stop: nothing is published
        meta["status"] = "stopped"
        meta["reason"] = f"{type(e).__name__}: {e}"
        meta["traceback"] = traceback.format_exc()
        _log(f"STOPPED (error): {type(e).__name__}: {e}")
        (root / "LAST_STOP.json").write_text(json.dumps(meta, indent=1, default=str) + "\n")
        return meta


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m mhw.tail", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("init", help="create the persistent run root from the sealed release + staged record")
    b = sub.add_parser("run", help="one nightly tail run (fail-closed; publishes only on PASS)")
    for p in (a, b):
        p.add_argument("--root", type=Path, required=True)
        p.add_argument("--release", type=Path, default=PROJECT_ROOT / "data" / "derived" / "releases" / record.RECORD_ID)
        p.add_argument("--record", type=Path, default=None, help="staged record dir (default mhw.record.record_dir())")
    b.add_argument("--publish", type=Path, default=None, help="tail dir (default mhw.record.tail_dir())")
    b.add_argument("--through", type=date.fromisoformat, default=None, help="last day to process (default: all held)")
    b.add_argument("--start", type=date.fromisoformat, default=date(1982, 1, 1))
    b.add_argument("--blank-rule", choices=["record", "flag"], default="record")
    b.add_argument("--skip-fetch", action="store_true", help="do not contact NCEI; use the days already held")
    b.add_argument("--lookback-days", type=int, default=60)
    b.add_argument("--python", default=sys.executable, help="interpreter for the engine subprocesses")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    rec = a.record or record.record_dir()
    if a.cmd == "init":
        init_root(a.root, a.release, rec)
        return 0
    meta = run(a.root, a.release, rec, a.publish or record.tail_dir(), through=a.through, start=a.start,
               blank_rule=a.blank_rule, skip_fetch=a.skip_fetch, lookback=a.lookback_days, python=a.python)
    print(json.dumps({k: meta.get(k) for k in ("status", "through", "reason", "n_flagged", "n_edge_revisions")},
                     default=str))
    return 0 if meta["status"] in ("ok", "no_tail") else 1


if __name__ == "__main__":
    raise SystemExit(main())
