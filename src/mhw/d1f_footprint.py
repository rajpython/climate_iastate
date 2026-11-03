"""D1F reporting domain (2026-11-02): the frozen OISST ocean footprint -- hash-checked loader, grid mask and the P0 gates.

CLI: python -m mhw.d1f_footprint gates --release DIR --mask lsmask.oisst.nc --out DIR   (P0: both gates, both directions)

Mode
----
``MHW_REPORTING_DOMAIN`` selects the retained reporting membership R (detection is NOT affected by it):
  * ``d1`` (default): R = original zone mask minus the 142 D1 fixed exclusions. Vintage #7 exactly.
  * ``d1f``: R additionally removes the 109 cells of ``footprint_exclusions.csv`` -- retained cells that OISST v2.1
    treats as land (PSL ``lsmask.oisst.nc`` = 0; no finite SST on any day of the certified record). Requires
    ``MHW_ICE_POLICY=d1`` and ``MHW_D1F_FOOTPRINT_DIR`` -- the bound ``D1F-footprint`` folder, whose SHA256SUMS
    must hash to FOOTPRINT_SUMS_SHA256. Any missing/invalid input fails; nothing falls back to d1.

The footprint is a separate policy folder: the D1 policy folder (and so ``d1_policy_sums_sha256`` in every state store)
is byte-unchanged. A d1f state store carries one extra attribute, ``d1f_footprint_sha256``; readers refuse a store
whose domain disagrees with the active mode (no mixing of d1 and d1f stores).

Rule for this vintage (contract A5): the footprint is fixed; a future missing day inside it is ordinary unknown; SST
appearing at an excluded cell stops any extension for review; a new OISST version requires a fresh footprint review.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from mhw.exec_record import record_open

# Bound when the table is frozen at P0 (contract A1). A changed table is a new commit with a new constant.
FOOTPRINT_SUMS_SHA256 = "5dbd6f8c6dcce6696c613a79834d24ecd6b2cdd33b2da77f21542041cb2ce34f"   # DRAFT-1 (2026-11-03); confirmed or replaced at P0
FOOTPRINT_FILES = ("footprint_exclusions.csv", "lsmask.oisst.nc", "SOURCE.json", "README.md")
LSMASK_SHA256 = "91205a24d3f11ce285bf47d5b046a26c4bdf845cba14e54ffd7c20c434755966"
EXPECTED_COUNTS = {"sebs": 7, "nbs": 3, "wgoa": 24, "egoa": 56, "ai_west": 0, "ai_central": 0, "ai_east": 1,
                   "chukchi": 13, "beaufort": 5}
PARENTS = {"ebs": ("sebs", "nbs"), "goa": ("wgoa", "egoa"), "ai": ("ai_west", "ai_central", "ai_east")}
ATTR = "d1f_footprint_sha256"


class FootprintError(RuntimeError):
    """A D1F footprint input is missing, altered or inconsistent, or a store's domain disagrees (fail closed)."""


def reporting_domain() -> str:
    m = os.environ.get("MHW_REPORTING_DOMAIN", "d1")
    if m not in ("d1", "d1f"):
        raise FootprintError(f"MHW_REPORTING_DOMAIN={m!r}: expected 'd1' or 'd1f'")
    if m == "d1f" and os.environ.get("MHW_ICE_POLICY") != "d1":
        raise FootprintError("MHW_REPORTING_DOMAIN=d1f requires MHW_ICE_POLICY=d1")
    return m


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


@dataclass
class Footprint:
    root: Path
    sums_sha256: str
    keys: frozenset                      # native-grid keys (mhw.d1_policy.cell_key) of the 109 cells
    by_zone: dict = field(default_factory=dict)   # leaf zone -> frozenset of keys

    def zone_keys(self, zone: str) -> frozenset:
        if zone in PARENTS:
            return frozenset().union(*(self.by_zone[z] for z in PARENTS[zone]))
        return self.by_zone[zone]

    def grid(self, lats, lons) -> np.ndarray:
        """Boolean (lat, lon) array: True at footprint-excluded cells."""
        from mhw.d1_policy import cell_key
        la, lo = np.meshgrid(np.asarray(lats), np.asarray(lons), indexing="ij")
        k = cell_key(la, lo)
        return np.isin(k, np.fromiter(self.keys, dtype=np.int64, count=len(self.keys)))


def verify_table(df: pd.DataFrame, fixed_keys: frozenset | None = None) -> dict:
    """The table's own invariants (pure; used by load() and the tests). Returns {zone: frozenset(keys)}."""
    from mhw.d1_policy import cell_key, key_from_id
    need = {"zone", "cell_id", "lat", "lon"}
    if not need <= set(df.columns):
        raise FootprintError(f"footprint table lacks columns {sorted(need - set(df.columns))}")
    if len(df) != sum(EXPECTED_COUNTS.values()):
        raise FootprintError(f"footprint table has {len(df)} rows; expected {sum(EXPECTED_COUNTS.values())}")
    if df.cell_id.duplicated().any():
        raise FootprintError("footprint table repeats a cell_id")
    k_ll = cell_key(df.lat.values, df.lon.values)
    k_id = np.array([key_from_id(c) for c in df.cell_id], dtype=np.int64)
    if not (k_ll == k_id).all():
        raise FootprintError("footprint cell_id disagrees with lat/lon")
    counts = df.zone.value_counts().to_dict()
    if {z: int(counts.get(z, 0)) for z in EXPECTED_COUNTS} != EXPECTED_COUNTS or set(counts) - set(EXPECTED_COUNTS):
        raise FootprintError(f"footprint per-zone counts {counts} != {EXPECTED_COUNTS}")
    keys = frozenset(int(k) for k in k_id)
    if fixed_keys is not None and keys & fixed_keys:
        raise FootprintError(f"footprint overlaps the 142 fixed exclusions at {len(keys & fixed_keys)} cell(s)")
    return {z: frozenset(int(k) for k in k_id[df.zone.values == z]) for z in EXPECTED_COUNTS}


@lru_cache(maxsize=2)
def load(root: str | None = None, sums_sha256: str | None = None) -> Footprint:
    raw = root or os.environ.get("MHW_D1F_FOOTPRINT_DIR", "")
    root_p = Path(raw)
    if not raw.strip() or not root_p.is_dir():          # Path("") is "." -- test the raw string
        raise FootprintError("MHW_D1F_FOOTPRINT_DIR unset or not a directory")
    bound = sums_sha256 or FOOTPRINT_SUMS_SHA256
    sums = root_p / "SHA256SUMS"
    if not sums.exists():
        raise FootprintError(f"{sums} missing")
    record_open(sums, "d1f_footprint")
    if _sha(sums) != bound:
        raise FootprintError(f"{sums} sha {_sha(sums)} != bound {bound}")
    listed = {}
    for line in sums.read_text().splitlines():
        if line.strip():
            h, name = line.split(None, 1)
            listed[name.strip()] = h
    if set(listed) != set(FOOTPRINT_FILES):
        raise FootprintError(f"SHA256SUMS lists {sorted(listed)}; expected {sorted(FOOTPRINT_FILES)}")
    for name, h in listed.items():
        p = root_p / name
        record_open(p, "d1f_footprint")
        if not p.exists() or _sha(p) != h:
            raise FootprintError(f"{p}: missing or hash mismatch")
    if listed["lsmask.oisst.nc"] != LSMASK_SHA256:
        raise FootprintError("lsmask.oisst.nc is not the PSL mask bound by the contract")
    src = json.loads((root_p / "SOURCE.json").read_text())
    if src.get("lsmask_sha256") != LSMASK_SHA256:
        raise FootprintError("SOURCE.json does not name the bound PSL mask")
    from mhw import d1_policy
    fixed = d1_policy.load(require_map=False).fixed_keys if os.environ.get("MHW_D1_POLICY_DIR") else None
    if fixed is None:
        raise FootprintError("MHW_D1_POLICY_DIR is required to prove the footprint is disjoint from the 142")
    df = pd.read_csv(root_p / "footprint_exclusions.csv", dtype={"cell_id": str})
    by_zone = verify_table(df, fixed)
    return Footprint(root=root_p, sums_sha256=_sha(sums), keys=frozenset().union(*by_zone.values()), by_zone=by_zone)


def active() -> Footprint | None:
    """The bound footprint in d1f mode, None in d1 mode."""
    return load() if reporting_domain() == "d1f" else None


def check_store(ds) -> Footprint | None:
    """Refuse a state store whose reporting domain disagrees with the active mode; return the active footprint."""
    fp = active()
    have = ds.attrs.get(ATTR)
    if fp is None and have:
        raise FootprintError(f"d1 mode but the store carries {ATTR}={have} (a d1f store)")
    if fp is not None:
        if have != fp.sums_sha256:
            raise FootprintError(f"d1f mode but the store's {ATTR}={have!r} != bound {fp.sums_sha256}")
        if "R" in ds.data_vars and (ds["R"].values.astype(bool) & fp.grid(ds["lat"].values, ds["lon"].values)).any():
            raise FootprintError("d1f store retains a footprint-excluded cell")
    return fp


# ---------------------------------------------------------------------------
# P0 gates (contract A2-A4): both directions, all 12 product boxes
# ---------------------------------------------------------------------------
def _lsmask_on(mask_path: Path, lats, lons) -> np.ndarray:
    import xarray as xr
    m = xr.open_dataset(mask_path)["lsmask"]
    if "time" in m.dims:
        m = m.isel(time=0)
    plat, plon = m["lat"].values, m["lon"].values
    i = np.array([np.flatnonzero(np.abs(plat - la) < 1e-6) for la in lats], dtype=object)
    j = np.array([np.flatnonzero(np.abs(plon - (lo % 360.0)) < 1e-6) for lo in lons], dtype=object)
    if any(len(x) != 1 for x in i) or any(len(x) != 1 for x in j):
        raise FootprintError("product grid centre not found exactly once on the PSL mask grid (1e-6 deg)")
    v = m.values[np.ix_([x[0] for x in i], [x[0] for x in j])]
    return np.asarray(v)


def gates(release: Path, mask_path: Path, table: Path, out: Path) -> dict:
    """Gate 1 (static mask) and Gate 2 (full record), each in both directions, over every retained cell of every
    product box. Every raw input is hash-checked against the release MANIFEST before it is read."""
    import xarray as xr
    from mhw import d1_policy
    if _sha(mask_path) != LSMASK_SHA256:
        raise FootprintError("mask file is not the bound PSL mask")
    payload = release / "payload"
    man = pd.read_csv(release / "records" / "MANIFEST.tsv", sep="\t", dtype=str)     # relpath (under payload/), bytes, sha256
    man_sha = dict(zip(man["relpath"], man["sha256"]))
    fixed = d1_policy.load(require_map=False).fixed_keys
    df = pd.read_csv(table, dtype={"cell_id": str})
    by_zone = verify_table(df, fixed)
    fp = Footprint(root=table.parent, sums_sha256="(gate)", keys=frozenset().union(*by_zone.values()), by_zone=by_zone)
    masks = xr.open_zarr(str(payload / "inputs/masks/region_masks.zarr"), consolidated=False)
    rep = {"release": str(release), "mask_sha256": LSMASK_SHA256, "table_sha256": _sha(table), "products": {}, "pass": True}
    out.mkdir(parents=True, exist_ok=False)
    for z in list(EXPECTED_COUNTS) + list(PARENTS):
        files = sorted((payload / "inputs/raw").glob(f"oisst_{z}_[12][0-9][0-9][0-9].nc"))
        if len(files) != 45:
            raise FootprintError(f"{z}: {len(files)} raw files, expected 45")
        for f in files:
            rel = f"inputs/raw/{f.name}"
            if man_sha.get(rel) != _sha(f):
                raise FootprintError(f"{rel}: not byte-identical to the release MANIFEST")
        g = xr.open_dataset(files[0]); lats, lons = g["lat"].values, g["lon"].values; g.close()
        msel = masks[z].sel(lat=lats, lon=lons, method="nearest")
        if not (np.allclose(msel["lat"].values, lats) and np.allclose(msel["lon"].values, lons)):
            raise FootprintError(f"{z}: zone mask grid != raw grid")
        la, lo = np.meshgrid(lats, lons, indexing="ij")
        keys = d1_policy.cell_key(la, lo)
        R = (msel.values > 0) & ~np.isin(keys, np.fromiter(fixed, np.int64, len(fixed)))
        tab = fp.grid(lats, lons)
        own = np.isin(keys, np.fromiter(fp.zone_keys(z), np.int64, len(fp.zone_keys(z))))   # this zone's own table cells
        land = _lsmask_on(mask_path, lats, lons) == 0
        n_sst = np.zeros(R.shape, np.int64); n_days = 0
        for f in files:
            ds = xr.open_dataset(f)
            t = pd.DatetimeIndex(ds["time"].values)
            sel = t.normalize() <= pd.Timestamp("2026-08-31")      # OISST stamps are 12:00; compare calendar days
            v = ds["sst"].values[sel]
            n_sst += np.isfinite(v).sum(axis=0); n_days += int(sel.sum()); ds.close()
        never = n_sst == 0
        exp_tab = sum(EXPECTED_COUNTS[c] for c in PARENTS.get(z, (z,)))
        r = {"n_days": n_days, "retained": int(R.sum()), "table_in_box_retained": int((tab & R).sum()),
             "table_outside_retained": int((own & ~R).sum()), "expected_table_count": exp_tab,
             "other_zone_table_cells_in_box_outside_R": int((tab & ~own & ~R).sum()),   # neighbours' cells; report only
             "gate1_table_not_land": int((tab & R & ~land).sum()), "gate1_land_not_in_table": int((R & land & ~tab).sum()),
             "gate2_table_has_sst": int((tab & R & ~never).sum()), "gate2_never_not_in_table": int((R & never & ~tab).sum())}
        r["pass"] = (n_days == 16314 and r["table_in_box_retained"] == exp_tab and r["table_outside_retained"] == 0
                     and r["gate1_table_not_land"] == 0 and r["gate1_land_not_in_table"] == 0
                     and r["gate2_table_has_sst"] == 0 and r["gate2_never_not_in_table"] == 0)
        rep["products"][z] = r; rep["pass"] &= r["pass"]
        print(z, r, flush=True)
    (out / "gates_report.json").write_text(json.dumps(rep, indent=1))
    if not rep["pass"]:
        raise FootprintError(f"P0 gate failure; see {out / 'gates_report.json'}")
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mhw.d1f_footprint")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gates")
    g.add_argument("--release", required=True, type=Path); g.add_argument("--mask", required=True, type=Path)
    g.add_argument("--table", required=True, type=Path); g.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "gates":
        gates(a.release, a.mask, a.table, a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
