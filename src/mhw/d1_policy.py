"""D1 ice-gap policy (2026-10-09): hash-checked loader, runtime conversion and the frozen history-exemption map.

CLI: python -m mhw.d1_policy history-map --out DIR      (build + freeze the all-year exemption map)
     python -m mhw.d1_policy convert     --out DIR      (record the per-zone runtime conversion for checking)

Mode
----
``MHW_ICE_POLICY`` selects the ice rule for BOTH the baseline and the state engine:
  * ``legacy`` (default): vintage-#6 rules (outage interpolation + SST > 2 degC override, no R). G0 regression mode.
  * ``d1``: the D1 truth table (:mod:`mhw.eligibility`). Requires
      ``MHW_D1_POLICY_DIR``   -- the bound ``decisions/D1-policy`` folder (SHA256SUMS must hash to POLICY_SUMS_SHA256);
      ``MHW_D1_HISTORY_MAP``  -- the frozen exemption map CSV written by ``history-map`` (sha in its sidecar JSON).
    Any missing/invalid input fails; nothing falls back to legacy.

Physical-cell identity
----------------------
Every table is keyed by ``cell_id = "<i_lat>_<i_lon>"`` on the native 0.25-degree OISST grid
(i_lat = (lat + 89.875) / 0.25, i_lon = (lon mod 360 - 0.125) / 0.25), so the same physical cell gets the same
policy in every leaf and parent file. Regional intervals apply to the cells of the named zone's ORIGINAL mask.

Certified window
----------------
1982-01-01 .. 2026-08-31 (``policy.json``). Processing a date outside it fails in d1 mode; annual source files may
hold later rows (2026 runs to 09-30) -- they are not processed, not classified and not certified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from mhw.exec_record import record_open

POLICY_SUMS_SHA256 = "fffae35310c5be8b0c1c4616cec68e20a4bae07d4344a168bc0f053584299c4d"
POLICY_FILES = (
    "fixed_exclusions.csv", "global_outage_dates.json", "history_inference_bar.csv", "observed_conflicts.csv",
    "policy.json", "reverse_sensitivity_cells.csv", "reverse_sensitivity_residuals_before_long9.csv",
    "reviewed_cell_disposition.csv", "source_inputs.json", "unknown_cell_runs.csv", "unknown_regional_intervals.csv",
)
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class PolicyError(RuntimeError):
    """A D1 policy input is missing, altered or inconsistent (fail closed)."""


def mode() -> str:
    m = os.environ.get("MHW_ICE_POLICY", "legacy")
    if m not in ("legacy", "d1"):
        raise PolicyError(f"MHW_ICE_POLICY={m!r}: expected 'legacy' or 'd1'")
    return m


def cell_key(lat, lon) -> np.ndarray:
    """Native-grid integer key i_lat * 1440 + i_lon (broadcasts)."""
    lat = np.asarray(lat, dtype=np.float64); lon = np.asarray(lon, dtype=np.float64)
    i = np.rint((lat + 89.875) / 0.25).astype(np.int64)
    j = np.rint(((lon % 360.0) - 0.125) / 0.25).astype(np.int64)
    if (np.abs((lat + 89.875) / 0.25 - i) > 1e-3).any() or (np.abs(((lon % 360.0) - 0.125) / 0.25 - j) > 1e-3).any():
        raise PolicyError("coordinate not on the native 0.25-degree OISST grid")
    return i * 1440 + j


def key_from_id(cid: str) -> int:
    a, b = cid.split("_")
    return int(a) * 1440 + int(b)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@dataclass
class Policy:
    root: Path
    start: date
    end: date
    outage_dates: frozenset
    fixed_keys: frozenset
    barred_keys: frozenset
    runs: dict                      # key -> list[(np.datetime64 start, end)]
    regional: list                  # [(zone, start, end)]
    obs_le15: frozenset             # {(key, 'YYYY-MM-DD')}
    exempt_keys: frozenset = field(default_factory=frozenset)
    history_map_sha: str | None = None
    hashes: dict = field(default_factory=dict)


def _verify_dir(root: Path) -> dict:
    sums = root / "SHA256SUMS"
    if not sums.exists():
        raise PolicyError(f"{sums} missing")
    record_open(sums, "d1_policy")
    if _sha(sums) != POLICY_SUMS_SHA256:
        raise PolicyError(f"{sums} sha {_sha(sums)} != bound {POLICY_SUMS_SHA256}")
    listed = {}
    for line in sums.read_text().splitlines():
        if line.strip():
            h, name = line.split(None, 1)
            listed[name.strip()] = h
    if set(listed) != set(POLICY_FILES):
        raise PolicyError(f"SHA256SUMS lists {sorted(listed)}; expected the 11 D1 files")
    for name, h in listed.items():
        p = root / name
        record_open(p, "d1_policy")
        if not p.exists() or _sha(p) != h:
            raise PolicyError(f"{p}: missing or hash mismatch")
    return listed


@lru_cache(maxsize=2)
def load(root: str | None = None, history_map: str | None = None, require_map: bool = True) -> Policy:
    root_p = Path(root or os.environ.get("MHW_D1_POLICY_DIR", ""))
    if not str(root_p) or not root_p.is_dir():
        raise PolicyError("MHW_D1_POLICY_DIR unset or not a directory")
    hashes = _verify_dir(root_p)
    pol = json.loads((root_p / "policy.json").read_text())
    if pol.get("observed_ice_mask_integer_pct_gt") != 15 or not pol.get("keep_observed_warm_ice"):
        raise PolicyError("policy.json does not state the D1 observed-ice rule")
    out = json.loads((root_p / "global_outage_dates.json").read_text())
    od = frozenset(np.datetime64(d, "D") for d in out["dates"])
    if len(od) != 171 or len(od) != int(pol["global_outage_dates"]):
        raise PolicyError(f"outage dates {len(od)} != 171 / policy.json")
    fx = pd.read_csv(root_p / "fixed_exclusions.csv", dtype={"cell_id": str})
    if len(fx) != int(pol["fixed_cells"]):
        raise PolicyError("fixed_exclusions row count != policy.json fixed_cells")
    fixed = frozenset(int(k) for k in cell_key(fx.lat.values, fx.lon.values))
    if fixed != frozenset(key_from_id(c) for c in fx.cell_id):
        raise PolicyError("fixed_exclusions cell_id disagrees with lat/lon")
    bar = pd.read_csv(root_p / "history_inference_bar.csv", dtype={"cell_id": str})
    if len(bar) != int(pol["history_inference_bar_cells"]):
        raise PolicyError("history bar row count != policy.json")
    barred = frozenset(key_from_id(c) for c in bar.cell_id)
    if not fixed <= barred:
        raise PolicyError("a fixed cell is not barred from the history exemption")
    # Only cell_id and the run bounds are runtime inputs. The ledger's other columns (incl. its legacy
    # `fixed_domain` annotation from the 89-cell proposal and original-zone weight shares) are evidence
    # provenance; final geography comes ONLY from fixed_exclusions.csv and the original masks/weights.
    ru = pd.read_csv(root_p / "unknown_cell_runs.csv", dtype={"cell_id": str})
    if len(ru) != int(pol["blank_runs"]):
        raise PolicyError("unknown_cell_runs row count != policy.json blank_runs")
    runs: dict = {}
    for cid, s, e in zip(ru.cell_id, ru.run_start, ru.run_end):
        runs.setdefault(key_from_id(cid), []).append((np.datetime64(s, "D"), np.datetime64(e, "D")))
    rg = pd.read_csv(root_p / "unknown_regional_intervals.csv")
    if len(rg) != int(pol["regional_intervals"]):
        raise PolicyError("regional interval count != policy.json")
    regional = [(z, np.datetime64(s, "D"), np.datetime64(e, "D")) for z, s, e in zip(rg.zone, rg.start, rg.end)]
    oc = pd.read_csv(root_p / "observed_conflicts.csv", dtype={"cell_id": str})
    obs = frozenset((key_from_id(c), str(d)) for c, d in zip(oc.cell_id, oc.evidence_date))
    p = Policy(root=root_p, start=date.fromisoformat(pol["start"]), end=date.fromisoformat(pol["certified_end"]),
               outage_dates=od, fixed_keys=fixed, barred_keys=barred, runs=runs, regional=regional,
               obs_le15=obs, hashes=hashes)
    if require_map:
        mp = Path(history_map or os.environ.get("MHW_D1_HISTORY_MAP", ""))
        if not str(mp) or not mp.exists():
            raise PolicyError("MHW_D1_HISTORY_MAP unset or missing")
        meta = mp.with_suffix(".json")
        record_open(mp, "d1_history_map"); record_open(meta, "d1_history_map")
        m = json.loads(meta.read_text())
        if m.get("map_sha256") != _sha(mp) or m.get("policy_sums_sha256") != POLICY_SUMS_SHA256:
            raise PolicyError("history map / sidecar / policy identity mismatch")
        hm = pd.read_csv(mp, dtype={"cell_id": str})
        ex = frozenset(key_from_id(c) for c in hm.cell_id[hm.qualifies.astype(bool)])
        if ex & barred:
            raise PolicyError("history map admits a barred cell")
        p.exempt_keys, p.history_map_sha = ex, m["map_sha256"]
    return p


def tail_end() -> date | None:
    """``MHW_D1_TAIL_END``: the last day an UNCERTIFIED live-tail run may process (board tail only).

    The frozen tables are unchanged; only the end of the processing window moves. A tail end before the
    certified end is refused (it would be a partial, not an extension). Output produced this way is never
    certified: it is the board's provisional tail (``mhw.tail``), gated nightly against the sealed record."""
    v = os.environ.get("MHW_D1_TAIL_END")
    if not v:
        return None
    d = date.fromisoformat(v)
    return d


def check_window(p: Policy, start: date, end: date) -> None:
    hi = p.end
    t = tail_end()
    if t is not None:
        if t < p.end:
            raise PolicyError(f"MHW_D1_TAIL_END={t} is before the certified end {p.end}")
        hi = t
    if start < p.start or end > hi:
        note = "" if t is None else f" (tail end {t})"
        raise PolicyError(f"processing {start}..{end} outside the certified window {p.start}..{p.end}{note}")


@lru_cache(maxsize=64)
def _zone_mask_keys(zone: str) -> frozenset:
    import xarray as xr
    path = PROJECT_ROOT / "data/derived/masks/region_masks.zarr"
    record_open(path, "region_masks")
    m = xr.open_zarr(str(path), consolidated=False)[zone]
    v = m.values > 0
    la, lo = np.meshgrid(m.lat.values, m.lon.values, indexing="ij")
    return frozenset(int(k) for k in cell_key(la[v], lo[v]))


def runtime_arrays(p: Policy, times: np.ndarray, lats: np.ndarray, lons: np.ndarray) -> dict:
    """Policy membership for one block: in_cell_run/in_regional (T,lat,lon) bool, outage_day (T,), exempt (lat,lon),
    fixed (lat,lon), obs_le15 (T,lat,lon). ``times`` must already be restricted to the processed interval."""
    t = np.asarray(times).astype("datetime64[D]")
    la, lo = np.meshgrid(lats, lons, indexing="ij")
    keys = cell_key(la, lo)
    T, (ny, nx) = len(t), keys.shape
    in_run = np.zeros((T, ny, nx), bool)
    for (iy, ix), k in np.ndenumerate(keys):
        for s, e in p.runs.get(int(k), ()):
            in_run[:, iy, ix] |= (t >= s) & (t <= e)
    in_reg = np.zeros((T, ny, nx), bool)
    for zone, s, e in p.regional:
        zk = _zone_mask_keys(zone)
        cells = np.vectorize(lambda k: int(k) in zk)(keys)
        tt = (t >= s) & (t <= e)
        in_reg |= tt[:, None, None] & cells[None]
    outage = np.isin(t, np.array(sorted(p.outage_dates), dtype="datetime64[D]"))
    exempt = np.vectorize(lambda k: int(k) in p.exempt_keys)(keys)
    fixed = np.vectorize(lambda k: int(k) in p.fixed_keys)(keys)
    obs = np.zeros((T, ny, nx), bool)
    if p.obs_le15:
        tstr = np.datetime_as_string(t, unit="D")
        for (k, d) in p.obs_le15:
            hit = np.argwhere(keys == k)
            for iy, ix in hit:
                obs[tstr == d, iy, ix] = True
    return {"in_cell_run": in_run, "in_regional": in_reg, "outage_day": outage, "exempt": exempt,
            "fixed": fixed, "obs_le15": obs, "keys": keys}


# ---------------------------------------------------------------------------
# CLI: frozen history exemption map, and the recorded conversion
# ---------------------------------------------------------------------------
LEAF_AND_PARENT = ["sebs", "nbs", "wgoa", "egoa", "ai_west", "ai_central", "ai_east", "chukchi", "beaufort",
                   "ebs", "goa", "ai"]


def build_history_map(out_dir: Path, raw_dir: Path | None = None) -> Path:
    """All-year exemption: SST present on EVERY non-outage date 1982-01-01..2026-08-31, complete calendar, no
    observed ice > 15 integer percent on any non-outage date, and not barred. Built from every zone-year file of the
    12 products; a cell seen in several files must agree exactly (else fail)."""
    import xarray as xr
    from mhw.eligibility import observed_percent
    p = load(require_map=False)
    raw_dir = raw_dir or PROJECT_ROOT / "data/raw"
    start, end = np.datetime64(p.start, "D"), np.datetime64(p.end, "D")
    expected = np.arange(start, end + np.timedelta64(1, "D"), dtype="datetime64[D]")
    nonout = ~np.isin(expected, np.array(sorted(p.outage_dates), dtype="datetime64[D]"))
    rows: dict = {}
    inputs = {}
    for z in LEAF_AND_PARENT:
        files = sorted(raw_dir.glob(f"oisst_{z}_[0-9][0-9][0-9][0-9].nc"))
        for f in files:
            record_open(f, "raw_sst_ice"); inputs[f.name] = _sha(f)
        ds = xr.open_mfdataset(files, combine="by_coords", data_vars="minimal", coords="minimal",
                               compat="override", join="exact")[["sst", "ice"]]
        t = pd.DatetimeIndex(ds.time.values).normalize().values.astype("datetime64[D]")
        sel = (t >= start) & (t <= end)
        tt = t[sel]
        if not np.array_equal(tt, expected):
            raise PolicyError(f"{z}: calendar is not the complete certified window")
        sst = ds["sst"].values[sel]; ice = ds["ice"].values[sel]
        pct = observed_percent(ice)
        n_sst = np.isfinite(sst[nonout]).sum(axis=0)
        n_hi = (pct[nonout] > 15).sum(axis=0)
        la, lo = np.meshgrid(ds.lat.values, ds.lon.values, indexing="ij")
        keys = cell_key(la, lo)
        for (iy, ix), k in np.ndenumerate(keys):
            rec = (int(n_sst[iy, ix]), int(n_hi[iy, ix]))
            k = int(k)
            if k in rows:
                if rows[k]["support"] != rec:
                    raise PolicyError(f"cell {k} differs between files: {rows[k]['support']} vs {rec} ({z})")
                rows[k]["files"].add(z)
            else:
                rows[k] = {"support": rec, "lat": float(la[iy, ix]), "lon": float(lo[iy, ix]), "files": {z}}
        ds.close()
    n_nonout = int(nonout.sum())
    recs = []
    for k, r in sorted(rows.items()):
        n_sst, n_hi = r["support"]; barred = k in p.barred_keys
        q = (n_sst == n_nonout) and (n_hi == 0) and not barred
        recs.append({"cell_id": f"{k // 1440}_{k % 1440}", "lat": r["lat"], "lon": r["lon"],
                     "zones": ";".join(sorted(r["files"])), "n_nonoutage_dates": n_nonout,
                     "n_sst_present_nonoutage": n_sst, "n_observed_gt15_nonoutage": n_hi,
                     "barred": barred, "qualifies": q})
    out_dir.mkdir(parents=True, exist_ok=False)
    mp = out_dir / "history_exemption_map.csv"
    pd.DataFrame(recs).to_csv(mp, index=False)
    meta = {"map_sha256": _sha(mp), "policy_sums_sha256": POLICY_SUMS_SHA256, "window": [str(p.start), str(p.end)],
            "n_nonoutage_dates": n_nonout, "n_cells": len(recs), "n_qualify": int(sum(r["qualifies"] for r in recs)),
            "n_barred": int(sum(r["barred"] for r in recs)), "rule": build_history_map.__doc__.strip(),
            "inputs_sha256": inputs}
    mp.with_suffix(".json").write_text(json.dumps(meta, indent=1))
    return mp


def conversion_report(out_dir: Path) -> Path:
    """Per product: R counts/weights and the policy footprint on the product grid, over the certified window."""
    import xarray as xr
    p = load()
    wpath = PROJECT_ROOT / "data/derived/weights/weights.zarr"; mpath = PROJECT_ROOT / "data/derived/masks/region_masks.zarr"
    record_open(wpath, "area_weights"); record_open(mpath, "region_masks")
    W = xr.open_zarr(str(wpath), consolidated=False)["weights"]; M = xr.open_zarr(str(mpath), consolidated=False)
    t = np.arange(np.datetime64(p.start, "D"), np.datetime64(p.end, "D") + np.timedelta64(1, "D"))
    rep = {"policy_sums_sha256": POLICY_SUMS_SHA256, "history_map_sha256": p.history_map_sha, "products": {}}
    out_dir.mkdir(parents=True, exist_ok=False)
    for z in LEAF_AND_PARENT:
        f = PROJECT_ROOT / "data/raw" / f"oisst_{z}_1982.nc"
        record_open(f, "conversion_grid")
        g = xr.open_dataset(f); lats, lons = g.lat.values, g.lon.values; g.close()
        from mhw.utils.grid import assert_same_grid
        msel = M[z].sel(lat=lats, lon=lons, method="nearest"); wsel = W.sel(lat=lats, lon=lons, method="nearest")
        assert_same_grid(msel.lat.values, msel.lon.values, lats, lons, where=f"conversion: mask vs {f.name}")
        assert_same_grid(wsel.lat.values, wsel.lon.values, lats, lons, where=f"conversion: weights vs {f.name}")
        m = msel.values > 0
        w = wsel.values.astype(np.float64)
        ra = runtime_arrays(p, t, lats, lons)
        R = m & ~ra["fixed"]
        rep["products"][z] = {
            "grid": [int(len(lats)), int(len(lons))], "original_cells": int(m.sum()), "retained_cells": int(R.sum()),
            "excluded_cells": int((m & ra["fixed"]).sum()), "original_weight": float((w * m).sum()),
            "retained_weight": float((w * R).sum()), "removed_weight_share": float((w * (m & ~R)).sum() / (w * m).sum()),
            "cell_run_cell_days_bbox": int(ra["in_cell_run"].sum()), "regional_cell_days_bbox": int(ra["in_regional"].sum()),
            "exempt_cells_bbox": int(ra["exempt"].sum()), "exempt_cells_retained": int((ra["exempt"] & R).sum()),
            "R_sha256": hashlib.sha256(np.ascontiguousarray(R.astype("<u1")).tobytes()).hexdigest(),
            "in_cell_run_sha256": hashlib.sha256(np.packbits(ra["in_cell_run"]).tobytes()).hexdigest(),
            "in_regional_sha256": hashlib.sha256(np.packbits(ra["in_regional"]).tobytes()).hexdigest(),
            "exempt_sha256": hashlib.sha256(np.packbits(ra["exempt"]).tobytes()).hexdigest()}
        print(z, rep["products"][z]["retained_cells"], flush=True)
    out = out_dir / "conversion_report.json"
    out.write_text(json.dumps(rep, indent=1))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mhw.d1_policy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("history-map"); a.add_argument("--out", required=True, type=Path)
    b = sub.add_parser("convert"); b.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "history-map":
        print(build_history_map(args.out))
    else:
        print(conversion_report(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
