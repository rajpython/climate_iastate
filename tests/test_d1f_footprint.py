"""D1F reporting domain: footprint table invariants, hash-checked loader, store-domain refusal and split removed shares.

Network-free. The loader tests use the bound D1-policy folder and the draft footprint folder when present
(MHW_D1_POLICY_DIR, MHW_D1F_FOOTPRINT_DIR) and skip otherwise.
"""
import hashlib
import os
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mhw import d1f_footprint as dfp
from mhw.d1_policy import cell_key

POLICY_DIR = Path(os.environ.get("MHW_D1_POLICY_DIR", "/nonexistent-d1-policy"))
FOOT_DIR = Path(os.environ.get("MHW_D1F_FOOTPRINT_DIR", "/nonexistent-d1f-footprint"))


# ---------------------------------------------------------------------------
# synthetic 109-row table with the bound per-zone counts
# ---------------------------------------------------------------------------
def _table(start_lat=40.125) -> pd.DataFrame:
    rows, i = [], 0
    for z, n in dfp.EXPECTED_COUNTS.items():
        for _ in range(n):
            lat, lon = start_lat + 0.25 * (i // 40), -170.125 + 0.25 * (i % 40)
            k = int(cell_key(lat, lon))
            rows.append({"zone": z, "cell_id": f"{k // 1440}_{k % 1440}", "lat": lat, "lon": lon})
            i += 1
    return pd.DataFrame(rows)


def test_good_table_passes_and_parents_are_unions():
    by_zone = dfp.verify_table(_table())
    assert {z: len(v) for z, v in by_zone.items()} == dfp.EXPECTED_COUNTS
    fp = dfp.Footprint(root=Path("."), sums_sha256="x", keys=frozenset().union(*by_zone.values()), by_zone=by_zone)
    assert fp.zone_keys("ebs") == by_zone["sebs"] | by_zone["nbs"]
    assert len(fp.zone_keys("goa")) == 80 and len(fp.zone_keys("ai")) == 1 and len(fp.zone_keys("ebs")) == 10


@pytest.mark.parametrize("tamper", ["drop_row", "duplicate", "id_mismatch", "wrong_zone", "missing_column"])
def test_tampered_table_fails_closed(tamper):
    t = _table()
    if tamper == "drop_row":
        t = t.iloc[1:]
    elif tamper == "duplicate":
        t.loc[1, "cell_id"] = t.loc[0, "cell_id"]
    elif tamper == "id_mismatch":
        t.loc[0, "lat"] = t.loc[0, "lat"] + 0.25
    elif tamper == "wrong_zone":
        t.loc[0, "zone"] = "ai_west"
    elif tamper == "missing_column":
        t = t.drop(columns="lon")
    with pytest.raises(dfp.FootprintError):
        dfp.verify_table(t)


def test_overlap_with_the_142_fails_closed():
    t = _table()
    k = int(cell_key(t.lat[5], t.lon[5]))
    with pytest.raises(dfp.FootprintError, match="overlaps"):
        dfp.verify_table(t, fixed_keys=frozenset({k}))


def test_grid_marks_exactly_the_table_cells():
    t = _table()
    by_zone = dfp.verify_table(t)
    fp = dfp.Footprint(root=Path("."), sums_sha256="x", keys=frozenset().union(*by_zone.values()), by_zone=by_zone)
    lats = np.arange(40.125, 44.0, 0.25); lons = np.arange(-170.125, -159.0, 0.25)
    g = fp.grid(lats, lons)
    assert g.sum() == 109
    la, lo = np.meshgrid(lats, lons, indexing="ij")
    assert set(cell_key(la[g], lo[g]).tolist()) == fp.keys


# ---------------------------------------------------------------------------
# mode
# ---------------------------------------------------------------------------
def test_mode_default_is_d1_and_invalid_fails(monkeypatch):
    monkeypatch.delenv("MHW_REPORTING_DOMAIN", raising=False)
    assert dfp.reporting_domain() == "d1" and dfp.active() is None
    monkeypatch.setenv("MHW_REPORTING_DOMAIN", "D1F")
    with pytest.raises(dfp.FootprintError):
        dfp.reporting_domain()


def test_d1f_requires_the_d1_ice_policy(monkeypatch):
    monkeypatch.setenv("MHW_REPORTING_DOMAIN", "d1f")
    monkeypatch.setenv("MHW_ICE_POLICY", "legacy")
    with pytest.raises(dfp.FootprintError, match="MHW_ICE_POLICY=d1"):
        dfp.reporting_domain()


def test_d1f_without_a_folder_fails(monkeypatch):
    monkeypatch.setenv("MHW_REPORTING_DOMAIN", "d1f"); monkeypatch.setenv("MHW_ICE_POLICY", "d1")
    monkeypatch.delenv("MHW_D1F_FOOTPRINT_DIR", raising=False)
    dfp.load.cache_clear()
    with pytest.raises(dfp.FootprintError, match="unset"):
        dfp.active()


# ---------------------------------------------------------------------------
# loader on the real folders (skip when absent)
# ---------------------------------------------------------------------------
needs_folders = pytest.mark.skipif(not (POLICY_DIR.is_dir() and FOOT_DIR.is_dir()),
                                   reason="bound D1 policy / D1F footprint folders not present")


@needs_folders
def test_bound_folder_loads_with_109_cells_disjoint_from_the_142():
    dfp.load.cache_clear()
    fp = dfp.load(str(FOOT_DIR))
    assert len(fp.keys) == 109 and fp.sums_sha256 == dfp.FOOTPRINT_SUMS_SHA256


@needs_folders
@pytest.mark.parametrize("victim", ["footprint_exclusions.csv", "SOURCE.json", "SHA256SUMS"])
def test_tampered_folder_fails_closed(tmp_path, victim):
    d = tmp_path / "fp"; shutil.copytree(FOOT_DIR, d)
    with open(d / victim, "a") as f:
        f.write("\n")
    dfp.load.cache_clear()
    with pytest.raises(dfp.FootprintError):
        dfp.load(str(d))


@needs_folders
def test_resealed_but_unbound_folder_fails(tmp_path):
    d = tmp_path / "fp"; shutil.copytree(FOOT_DIR, d)
    t = pd.read_csv(d / "footprint_exclusions.csv", dtype={"cell_id": str}).iloc[1:]
    t.to_csv(d / "footprint_exclusions.csv", index=False)
    lines = [f"{hashlib.sha256((d / n).read_bytes()).hexdigest()}  {n}\n" for n in sorted(dfp.FOOTPRINT_FILES)]
    (d / "SHA256SUMS").write_text("".join(lines))
    dfp.load.cache_clear()
    with pytest.raises(dfp.FootprintError, match="bound"):
        dfp.load(str(d))


# ---------------------------------------------------------------------------
# store-domain refusal and the coverage sidecar under d1f
# ---------------------------------------------------------------------------
LATS = np.array([60.125, 60.375]); LONS = np.array([-170.125, -169.875, -169.625])


def _fp_one_cell():
    k = int(cell_key(LATS[0], LONS[2]))
    return dfp.Footprint(root=Path("."), sums_sha256="SUMS", keys=frozenset({k}), by_zone={"sebs": frozenset({k})})


def _store(R, attrs=None, T=4):
    shp = (T, len(LATS), len(LONS))
    reason = np.full(shp, 7, np.int8)          # ordinary open scorable
    reason[:, 0, 2] = 1                        # the never-observed cell: missing SST every day
    V = (reason >= 5).astype(np.uint8)
    A = np.zeros(shp, np.uint8); A[1, 1, :] = 1; A[2, :, 0] = 1
    cls = np.full(shp, 6, np.int8)             # inferred open, ordinary (blank ice) -- also on the land cell
    ds = xr.Dataset({"reason": (("time", "lat", "lon"), reason), "ice_class": (("time", "lat", "lon"), cls),
                     "ice_flags": (("time", "lat", "lon"), np.zeros(shp, np.uint8)), "V": (("time", "lat", "lon"), V),
                     "A": (("time", "lat", "lon"), A), "R": (("lat", "lon"), R.astype(np.uint8)),
                     "input_present": (("time",), np.ones(T, np.uint8))},
                    coords={"time": pd.date_range("2000-01-01", periods=T), "lat": LATS, "lon": LONS})
    ds.attrs.update(attrs or {})
    return ds


def test_check_store_refuses_mixed_domains(monkeypatch):
    fp = _fp_one_cell()
    R_d1 = np.ones((2, 3), bool); R_d1f = R_d1 & ~fp.grid(LATS, LONS)
    monkeypatch.setattr(dfp, "active", lambda: None)
    with pytest.raises(dfp.FootprintError, match="d1 mode"):
        dfp.check_store(_store(R_d1f, {dfp.ATTR: "SUMS"}))
    monkeypatch.setattr(dfp, "active", lambda: fp)
    with pytest.raises(dfp.FootprintError, match="d1f mode"):
        dfp.check_store(_store(R_d1f))
    with pytest.raises(dfp.FootprintError, match="retains"):
        dfp.check_store(_store(R_d1, {dfp.ATTR: "SUMS"}))
    assert dfp.check_store(_store(R_d1f, {dfp.ATTR: "SUMS"})) is fp


def test_coverage_under_d1f_matches_the_algebra_and_splits_removed_shares(monkeypatch):
    from mhw.states.aggregates import coverage_daily
    fp = _fp_one_cell()
    mask = np.ones((2, 3), np.uint8)
    w = np.array([[0.5, 0.5, 0.5], [0.49, 0.49, 0.49]], np.float32)
    R_d1 = np.ones((2, 3), bool); R_d1[1, 1] = False           # one "fixed" (ice-reliability) cell
    R_d1f = R_d1 & ~fp.grid(LATS, LONS)
    monkeypatch.setattr(dfp, "active", lambda: None)
    old = coverage_daily(_store(R_d1), mask, w)
    monkeypatch.setattr(dfp, "active", lambda: fp)
    new = coverage_daily(_store(R_d1f, {dfp.ATTR: "SUMS"}), mask, w)
    W = float((w.astype(np.float64) * R_d1).sum()); Wn = float((w.astype(np.float64) * R_d1f).sum()); F = 1 - Wn / W
    assert np.allclose(new.share_detected, old.share_detected / (1 - F), rtol=1e-12, atol=0)       # C5
    assert (new.share_missing_sst == 0).all() and (old.share_missing_sst > 0).all()                 # C7
    for c in ("share_ordinary_open_scorable", "share_scorable"):                                     # C8
        assert np.allclose(new[c], old[c] * W / Wn, rtol=1e-12, atol=0)
    # C9: orthogonal shares are NOT the algebra -- the land cell carried class 6 in d1
    assert not np.allclose(new.share_inferred_open_ordinary, old.share_inferred_open_ordinary / (1 - F))
    assert np.allclose(new.share_inferred_open_ordinary, 1.0)
    assert (old.status == "partially_scorable").all() and (new.status == "fully_scorable").all()    # C10
    Wo = float(w.astype(np.float64).sum())
    assert np.isclose(new.removed_share_ice_reliability.iloc[0], 0.49 / Wo, rtol=1e-6)
    assert np.isclose(new.outside_footprint_share.iloc[0], 0.5 / Wo, rtol=1e-6)
    assert np.isclose(new.removed_weight_share.iloc[0],
                      new.removed_share_ice_reliability.iloc[0] + new.outside_footprint_share.iloc[0], rtol=1e-12)
    assert "outside_footprint_share" not in old.columns                                            # d1 schema unchanged


def test_lsmask_lookup_is_exact(tmp_path):
    lat = np.arange(59.875, 61.0, 0.25, dtype=np.float32); lon = np.arange(189.875, 191.0, 0.25, dtype=np.float32)
    v = np.ones((1, len(lat), len(lon)), np.float32); v[0, 1, 2] = 0
    xr.Dataset({"lsmask": (("time", "lat", "lon"), v)},
               coords={"time": [np.datetime64("1981-09-01")], "lat": lat, "lon": lon}).to_netcdf(tmp_path / "m.nc")
    got = dfp._lsmask_on(tmp_path / "m.nc", np.array([60.125, 60.375]), np.array([-169.875, -169.625, -169.375]))
    assert got.tolist() == [[1, 0, 1], [1, 1, 1]]
    with pytest.raises(dfp.FootprintError):
        dfp._lsmask_on(tmp_path / "m.nc", np.array([60.2]), np.array([-169.875]))
