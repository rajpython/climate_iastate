"""D1 ice-gap rebuild: truth table, policy loader, event observability and retained-domain aggregation.

Network-free. The policy-loader tests use the bound D1-policy folder when it is present (MHW_D1_POLICY_DIR) and skip otherwise.
"""
import os
import shutil
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mhw.eligibility import (FLAG, ICE_CLASS, REASON, IceCertificationError, classify, coverage_reason,
                             event_observability, observed_percent)
from mhw.states.update_states import active_flag_from_exc

POLICY_DIR = Path(os.environ.get("MHW_D1_POLICY_DIR", "/nonexistent-d1-policy"))


# ---------------------------------------------------------------------------
# observed concentration
# ---------------------------------------------------------------------------
def test_both_float32_forms_of_15_percent_are_15():
    a = np.array([np.float32(0.15), np.float32(np.int16(15) * np.float32(0.01))], dtype=np.float32)
    assert a[0] != a[1]                      # two distinct native representations
    assert observed_percent(a).tolist() == [15, 15]


def test_percent_values_and_blank():
    a = np.array([0.0, 0.16, 1.0, np.nan], dtype=np.float32)
    assert observed_percent(a).tolist() == [0, 16, 100, -1]


@pytest.mark.parametrize("bad", [np.inf, -np.inf, 1.0000005, -0.01, 0.155, 1.01])
def test_malformed_ice_fails_closed(bad):
    with pytest.raises(IceCertificationError):
        observed_percent(np.array([0.2, bad], dtype=np.float32))


def test_float32_just_above_one_is_rejected():
    v = np.nextafter(np.float32(1.0), np.float32(2.0))
    with pytest.raises(IceCertificationError):
        observed_percent(np.array([v], dtype=np.float32))


# ---------------------------------------------------------------------------
# truth table
# ---------------------------------------------------------------------------
def _one_day(ice, sst, run=None, reg=None, outage=False, exempt=None):
    ice = np.array(ice, dtype=np.float32)[None, None, :]
    sst = np.array(sst, dtype=np.float32)[None, None, :]
    n = ice.shape[-1]
    run = np.zeros((1, 1, n), bool) if run is None else np.array(run, bool)[None, None, :]
    reg = np.zeros((1, 1, n), bool) if reg is None else np.array(reg, bool)[None, None, :]
    ex = np.zeros((1, n), bool) if exempt is None else np.array(exempt, bool)[None, :]
    return classify(sst, ice, in_cell_run=run, in_regional=reg, outage_day=np.array([outage]), exempt_cell=ex)


def test_observed_first_and_strict_gt15():
    ok, cls, fl = _one_day([0.16, 0.15, 0.0], [5.0, 5.0, 5.0], run=[True, True, True])
    # observed values keep the observed branch even inside a bound blank run
    assert cls[0, 0].tolist() == [ICE_CLASS["observed_masked"], ICE_CLASS["observed_low"], ICE_CLASS["observed_low"]]
    assert ok[0, 0].tolist() == [False, True, True]
    assert (fl[0, 0, 0] & FLAG["warm_ice_conflict"]) and not (fl[0, 0, 1] & FLAG["warm_ice_conflict"])


def test_blank_precedence_run_regional_outage_history_ordinary():
    nan = np.nan
    ok, cls, _ = _one_day([nan] * 5, [1.0] * 5, run=[1, 0, 0, 0, 1], reg=[0, 1, 0, 0, 0], outage=True,
                          exempt=[1, 1, 1, 0, 1])
    assert cls[0, 0].tolist() == [ICE_CLASS["unknown_run_or_regional"], ICE_CLASS["unknown_run_or_regional"],
                                  ICE_CLASS["inferred_open_history"], ICE_CLASS["unknown_outage"],
                                  ICE_CLASS["unknown_run_or_regional"]]
    assert ok[0, 0].tolist() == [False, False, True, False, False]
    ok, cls, _ = _one_day([nan], [1.0])
    assert cls[0, 0, 0] == ICE_CLASS["inferred_open_ordinary"] and ok[0, 0, 0]


def test_warm_conflict_needs_finite_sst_and_inf_sst_fails():
    ok, cls, fl = _one_day([0.5], [np.nan])
    assert not (fl[0, 0, 0] & FLAG["warm_ice_conflict"]) and (fl[0, 0, 0] & FLAG["sst_missing"])
    with pytest.raises(IceCertificationError):
        _one_day([0.5], [np.inf])


def test_coverage_reason_order():
    nan = np.nan
    sst = np.array([[[nan, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0]]], dtype=np.float32)
    cls = np.array([[[ICE_CLASS["observed_masked"], ICE_CLASS["observed_masked"], ICE_CLASS["unknown_outage"],
                      ICE_CLASS["inferred_open_ordinary"], ICE_CLASS["observed_low"],
                      ICE_CLASS["inferred_open_history"], ICE_CLASS["inferred_open_ordinary"]]]], dtype=np.int8)
    th = np.array([[[True, True, False, False, True, True, True]]])
    r = coverage_reason(sst, cls, th)[0, 0].tolist()
    assert r == [REASON["missing_sst"], REASON["observed_masked_ice"], REASON["unknown_ice"],
                 REASON["missing_threshold"], REASON["observed_low_scorable"], REASON["history_open_scorable"],
                 REASON["ordinary_open_scorable"]]


# ---------------------------------------------------------------------------
# event conventions (preserved): <=2 invalid days bridge, 3 break
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("gap,merged", [(1, True), (2, True), (3, False)])
def test_gap_joining(gap, merged):
    exc = np.array([1] * 5 + [0] * gap + [1] * 5, bool)          # invalid days carry no exceedance
    act = active_flag_from_exc(exc, min_duration=5, max_gap=2)
    assert bool(act[5:5 + gap].all()) is merged


def test_event_observability_flags():
    A = np.array([0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 1, 1], np.uint8)[:, None, None]
    V = np.array([0, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 1], np.uint8)[:, None, None]
    f = event_observability(A, V)[:, 0, 0]
    assert f[3] & 1                                   # joined unscorable day
    assert f[1] & 2 and f[7] & 2                      # onset after an unscorable predecessor, whole event
    assert f[1] & 16                                  # event contains an unscorable day
    assert f[11] & 8 and not f[11] & 2                # right-censored second event
    assert f[0] == 0 and f[8] == 0


# ---------------------------------------------------------------------------
# policy loader (bound files)
# ---------------------------------------------------------------------------
needs_policy = pytest.mark.skipif(not (POLICY_DIR / "SHA256SUMS").exists(), reason="bound D1 policy not present")


@needs_policy
def test_policy_loads_and_counts():
    from mhw import d1_policy
    d1_policy.load.cache_clear()
    p = d1_policy.load(str(POLICY_DIR), require_map=False)
    assert len(p.fixed_keys) == 142 and len(p.outage_dates) == 171 and len(p.barred_keys) == 1433
    assert p.fixed_keys <= p.barred_keys
    assert sum(len(v) for v in p.runs.values()) == 1621 and len(p.regional) == 2
    assert d1_policy.key_from_id("578_780") == int(d1_policy.cell_key(54.625, -164.875))
    with pytest.raises(d1_policy.PolicyError):
        d1_policy.check_window(p, date(2026, 1, 1), date(2026, 9, 1))


@needs_policy
def test_policy_tamper_fails(tmp_path):
    from mhw import d1_policy
    d1_policy.load.cache_clear()
    t = tmp_path / "pol"; shutil.copytree(POLICY_DIR, t)
    for f in t.iterdir():
        f.chmod(0o644)
    with open(t / "unknown_regional_intervals.csv", "a") as fh:
        fh.write("nbs,2023-11-03,2023-11-05,x\n")
    with pytest.raises(d1_policy.PolicyError):
        d1_policy.load(str(t), require_map=False)


# ---------------------------------------------------------------------------
# retained-domain aggregation and coverage partition
# ---------------------------------------------------------------------------
def _toy_ds():
    T = 3
    t = pd.date_range("2020-01-01", periods=T)
    A = np.zeros((T, 1, 3), np.uint8); A[:, 0, 0] = 1; A[:, 0, 2] = 1
    V = np.ones((T, 1, 3), np.uint8); V[1, 0, 0] = 0
    reason = np.full((T, 1, 3), REASON["ordinary_open_scorable"], np.int8); reason[1, 0, 0] = REASON["unknown_ice"]
    cls = np.full((T, 1, 3), ICE_CLASS["inferred_open_ordinary"], np.int8); cls[1, 0, 0] = ICE_CLASS["unknown_outage"]
    z = np.zeros((T, 1, 3), np.float32)
    ds = xr.Dataset({"A": (("time", "lat", "lon"), A), "V": (("time", "lat", "lon"), V),
                     "I": (("time", "lat", "lon"), z + 1), "D": (("time", "lat", "lon"), z + 1),
                     "C": (("time", "lat", "lon"), z + 1), "O": (("time", "lat", "lon"), z),
                     "x": (("time", "lat", "lon"), z), "reason": (("time", "lat", "lon"), reason),
                     "ice_class": (("time", "lat", "lon"), cls),
                     "ice_flags": (("time", "lat", "lon"), np.zeros((T, 1, 3), np.uint8)),
                     "R": (("lat", "lon"), np.array([[1, 1, 0]], np.uint8)),
                     "input_present": (("time",), np.array([1, 1, 0], np.uint8))},
                    coords={"time": t, "lat": [60.125], "lon": [-170.125, -169.875, -169.625]})
    return ds


def test_retained_area_and_partition():
    from mhw.states.aggregates import aggregate_region, coverage_daily
    ds = _toy_ds()
    mask = np.ones((1, 3), np.uint8); w = np.array([[1.0, 2.0, 4.0]], np.float32)
    agg = aggregate_region(ds, mask, w)
    # excluded cell 3 (R=0) never counts; day 1: cell1 A=1,V=1 -> 1/3; day 2: cell1 unscorable -> 0
    assert agg.area_frac.iloc[0] == pytest.approx(1 / 3) and agg.area_frac.iloc[1] == 0
    assert np.isnan(agg.area_frac.iloc[2])                 # absent input -> NaN convention
    cov = coverage_daily(ds, mask, w)
    assert cov.share_detected.iloc[0] == pytest.approx(agg.area_frac.iloc[0])
    assert cov.share_unknown_ice.iloc[1] == pytest.approx(1 / 3)
    assert cov.status.tolist()[2] == "absent_input" and cov.n_retained_cells.iloc[0] == 2


def test_absent_day_coverage_and_monthly_denominator():
    """Codex 17 fixture: day 1 observed-low scorable, day 2 absent -> monthly observed-low 0.5, absent 0.5."""
    from mhw.states.aggregates import coverage_daily, coverage_monthly
    t = pd.date_range("2020-01-01", periods=2)
    one = np.ones((2, 1, 1))
    ds = xr.Dataset({"A": (("time", "lat", "lon"), np.zeros((2, 1, 1), np.uint8)),
                     "V": (("time", "lat", "lon"), np.array([1, 0], np.uint8).reshape(2, 1, 1)),
                     "reason": (("time", "lat", "lon"), np.array([REASON["observed_low_scorable"], 0], np.int8).reshape(2, 1, 1)),
                     "ice_class": (("time", "lat", "lon"), (one * ICE_CLASS["observed_low"]).astype(np.int8)),
                     "ice_flags": (("time", "lat", "lon"), np.zeros((2, 1, 1), np.uint8)),
                     "R": (("lat", "lon"), np.ones((1, 1), np.uint8)),
                     "input_present": (("time",), np.array([1, 0], np.uint8))},
                    coords={"time": t, "lat": [60.125], "lon": [-170.125]})
    cov = coverage_daily(ds, np.ones((1, 1), np.uint8), np.ones((1, 1), np.float32))
    assert cov.share_absent_input.tolist() == [0.0, 1.0]
    assert cov.share_observed_low_scorable.tolist() == [1.0, 0.0]
    assert np.isnan(cov.share_detected.iloc[1])
    mon = coverage_monthly(cov, date(2020, 1, 1), date(2020, 1, 2))
    assert mon.share_observed_low_scorable.iloc[0] == pytest.approx(0.5)
    assert mon.share_absent_input.iloc[0] == pytest.approx(0.5)
    assert mon.n_expected_days.iloc[0] == 2 and mon.n_input_days.iloc[0] == 1


def test_dropped_date_fails_monthly_coverage():
    from mhw.states.aggregates import coverage_daily, coverage_monthly
    ds = _toy_ds()
    cov = coverage_daily(ds, np.ones((1, 3), np.uint8), np.array([[1.0, 2.0, 4.0]], np.float32))
    with pytest.raises(RuntimeError):
        coverage_monthly(cov.drop(index=1), date(2020, 1, 1), date(2020, 1, 3))


def test_july_view_expects_one_day():
    from mhw.states.aggregates import coverage_daily, coverage_monthly
    t = pd.date_range("2026-06-29", periods=3)
    z = np.zeros((3, 1, 1))
    ds = xr.Dataset({"A": (("time", "lat", "lon"), z.astype(np.uint8)), "V": (("time", "lat", "lon"), (z + 1).astype(np.uint8)),
                     "reason": (("time", "lat", "lon"), (z + REASON["ordinary_open_scorable"]).astype(np.int8)),
                     "ice_class": (("time", "lat", "lon"), (z + ICE_CLASS["inferred_open_ordinary"]).astype(np.int8)),
                     "ice_flags": (("time", "lat", "lon"), z.astype(np.uint8)), "R": (("lat", "lon"), np.ones((1, 1), np.uint8)),
                     "input_present": (("time",), np.ones(3, np.uint8))},
                    coords={"time": t, "lat": [60.125], "lon": [-170.125]})
    cov = coverage_daily(ds, np.ones((1, 1), np.uint8), np.ones((1, 1), np.float32))
    mon = coverage_monthly(cov, date(2026, 6, 29), date(2026, 7, 1))
    assert mon.n_expected_days.tolist() == [2, 1]


def test_d1_rejects_bypassed_mask_config(monkeypatch):
    from mhw import d1_policy
    from mhw.climatology import build_mu_theta as b
    if not (POLICY_DIR / "SHA256SUMS").exists():
        pytest.skip("bound D1 policy not present")
    monkeypatch.setenv("MHW_ICE_POLICY", "d1")
    monkeypatch.setattr(d1_policy, "load", lambda *a, **k: d1_policy.Policy(
        root=POLICY_DIR, start=date(1982, 1, 1), end=date(2026, 8, 31), outage_dates=frozenset(),
        fixed_keys=frozenset(), barred_keys=frozenset(), runs={}, regional=[], obs_le15=frozenset()))
    monkeypatch.setattr(b, "_load_region_bbox", lambda r: {})
    cfg = b._load_config()
    cfg["climatology"]["masking"]["ice_threshold_percent"] = 20
    with pytest.raises(d1_policy.PolicyError):
        b.build_climatology("sebs", cfg)
