"""The live-tail producer's pure helpers: the OISST-version gate, the record-edge rule, the frame gate, the
blank-ice census runs and the flag expansion. Network-free."""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd


from mhw import record, tail

GOOD_ATTRS = {
    "product_version": "Version v02r01",
    "title": ("NOAA/NCEI 1/4 Degree Daily Optimum Interpolation Sea Surface Temperature (OISST) Analysis, "
              "Version 2.1 - Final"),
    "metadata_link": "https://doi.org/10.25921/RE9P-PT57",
    "geospatial_lat_resolution": "0.25", "geospatial_lon_resolution": "0.25",
}


def test_oisst_version_gate_accepts_v21_final_and_preliminary():
    assert tail.check_oisst_attrs(GOOD_ATTRS) == []
    prelim = {**GOOD_ATTRS, "title": GOOD_ATTRS["title"].replace("Final", "Preliminary")}
    assert tail.check_oisst_attrs(prelim) == []


def test_oisst_version_gate_refuses_other_versions_or_missing_attrs():
    assert tail.check_oisst_attrs({**GOOD_ATTRS, "product_version": "Version v03r00"})
    assert tail.check_oisst_attrs({**GOOD_ATTRS, "title": "OISST Version 3.0"})
    assert tail.check_oisst_attrs({**GOOD_ATTRS, "geospatial_lat_resolution": "0.5"})
    assert len(tail.check_oisst_attrs({})) == 5


def test_edge_rule_dates():
    assert tail.A_COLUMNS_MAY_REVISE_FROM == date(2026, 8, 25)
    assert tail.classify_revision(date(2026, 8, 25), "area_frac")
    assert tail.classify_revision(date(2026, 8, 24), "area_frac") is None
    # the onset rate may move back to the start of the oldest event active at the edge, else only the edge window
    assert tail.classify_revision(date(2026, 7, 17), "Obar", obar_from=date(2026, 7, 14))
    assert tail.classify_revision(date(2026, 7, 13), "Obar", obar_from=date(2026, 7, 14)) is None
    assert tail.classify_revision(date(2026, 8, 25), "Obar")
    assert tail.classify_revision(date(2026, 8, 24), "Obar") is None
    assert tail.classify_revision(date(2026, 8, 31), "Dbar")


def test_earliest_onset_from_active_and_running_duration():
    A = np.array([[1, 0], [1, 0]])
    D = np.array([[56.0, 0.0], [3.0, 0.0]])
    assert tail.earliest_onset(A, D, date(2026, 8, 31)) == date(2026, 7, 7)
    assert tail.earliest_onset(np.zeros((2, 2)), np.zeros((2, 2)), date(2026, 8, 31)) is None


def _agg(dates, area, obar=0.0):
    n = len(dates)
    return pd.DataFrame({"date": dates, "area_frac": np.asarray(area, "float32"),
                         "Ibar": np.ones(n, "float32"), "Dbar": np.ones(n, "float32"),
                         "Cbar": np.ones(n, "float32"), "Obar": np.broadcast_to(np.asarray(obar, "float32"), n).copy()})


def test_compare_frames_allows_edge_revisions_and_refuses_the_rest():
    dates = pd.date_range("2026-08-20", "2026-09-05", freq="D")
    sealed = _agg(dates, 0.10)
    t = sealed.copy()
    t.loc[t["date"] == pd.Timestamp("2026-08-30"), "area_frac"] = 0.20     # allowed: last 7 certified days
    t.loc[t["date"] == pd.Timestamp("2026-09-02"), "area_frac"] = 0.50     # after the edge: not compared
    rev, bad = tail.compare_frames(sealed, t, "sebs")
    assert bad == [] and len(rev) == 1 and rev[0]["date"] == "2026-08-30" and rev[0]["column"] == "area_frac"
    t2 = sealed.copy()
    t2.loc[t2["date"] == pd.Timestamp("2026-08-21"), "area_frac"] = 0.20   # too early: a violation
    rev, bad = tail.compare_frames(sealed, t2, "sebs")
    assert rev == [] and len(bad) == 1 and "2026-08-21" in bad[0]


def test_compare_frames_refuses_a_different_date_axis():
    dates = pd.date_range("2026-08-20", "2026-08-31", freq="D")
    rev, bad = tail.compare_frames(_agg(dates, 0.1), _agg(dates[:-1], 0.1), "nbs")
    assert bad and "date axis" in bad[0]


def _clim(p_obs_by_zone):
    rows = []
    for z, p in p_obs_by_zone.items():
        for doy in range(1, 367):
            rows.append({"zone": z, "doy": doy, "p_obs": p})
    return pd.DataFrame(rows)


def test_blank_runs_find_consecutive_region_wide_blank_days_only_where_ice_is_expected():
    dates = pd.date_range("2026-09-01", "2026-09-10", freq="D")
    share = [0.5, 1.0, 1.0, 1.0, 0.98, 1.0, 1.0, 0.0, 1.0, 1.0]
    cen = pd.concat([
        pd.DataFrame({"zone": "chukchi", "date": dates, "share_blank": share, "n_retained": 700}),
        pd.DataFrame({"zone": "sebs", "date": dates, "share_blank": 1.0, "n_retained": 1400}),   # ice never expected
    ], ignore_index=True)
    runs = tail.blank_runs(cen, _clim({"chukchi": 1.0, "sebs": 0.0}))
    assert list(runs["zone"]) == ["chukchi"] * 3
    assert list(runs["days"]) == [3, 2, 2]
    assert runs.iloc[0]["start"] == "2026-09-02" and runs.iloc[0]["end"] == "2026-09-04"
    assert (runs["days"] >= tail.REPORT_MIN_DAYS).sum() == 0


def test_flags_from_runs_expand_days_and_parents():
    runs = pd.DataFrame([{"zone": "nbs", "start": "2026-09-02", "end": "2026-09-04", "days": 3,
                          "max_share_blank": 1.0, "n_retained": 500}])
    f = tail.flags_from_runs(runs)
    assert sorted(set(f["zone"])) == ["ebs", "nbs"]
    assert len(f) == 6 and set(f["date"]) == {"2026-09-02", "2026-09-03", "2026-09-04"}


def test_frozen_tables_load():
    inputs = tail.read_inputs_list()
    assert len(inputs) == 540 and all(len(h) == 64 for h in inputs.values())
    assert inputs["oisst_sebs_2026.nc"]
    clim = tail.read_blank_climatology()
    assert set(clim["zone"]) == set(tail.LEAVES) and clim["p_obs"].between(0, 1).all()
    assert len(clim) == 9 * 366


def test_products_and_identity():
    assert len(tail.PRODUCTS) == 12 and set(tail.PARENTS) == {"ebs", "goa", "ai"}
    assert record.CERTIFIED_THROUGH == date(2026, 8, 31)
