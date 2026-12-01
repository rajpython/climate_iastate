"""The board's live tail (vintage #8 + uncertified tail): the sealed/tail join, one date one value,
flagged zone-days, edge revisions, store lookup and the tail-mode window check.

Network-free; every test builds a tiny sealed record and tail under tmp_path and points
``MHW_RECORD_DIR`` / ``MHW_TAIL_DIR`` at them.
"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from mhw import record

ZONE = "sebs"


def _frames(dates, area, unk_ice=0.0, status="partially_scorable"):
    n = len(dates)
    bc = lambda v: np.broadcast_to(np.asarray(v, dtype=float), n).copy()  # noqa: E731
    agg = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "area_frac": np.asarray(area, "float32"),
                        "Ibar": np.ones(n, "float32"), "Dbar": np.ones(n, "float32"),
                        "Cbar": np.ones(n, "float32"), "Obar": np.zeros(n, "float32")})
    cov = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "share_absent_input": bc(0.0),
                        "share_missing_sst": bc(0.0), "share_unknown_ice": bc(unk_ice),
                        "share_missing_threshold": bc(0.0), "share_observed_masked_ice": bc(0.0),
                        "share_scorable": 1 - bc(unk_ice), "share_unknown_run_or_regional": bc(0.0),
                        "share_unknown_outage": bc(0.0),
                        "status": np.broadcast_to(np.asarray(status, dtype=object), n).copy()})
    return agg, cov


def _write(root, agg, cov):
    (root / "aggregates_region").mkdir(parents=True)
    (root / "coverage_daily").mkdir(parents=True)
    agg.to_parquet(root / "aggregates_region" / f"region_daily_{ZONE}.parquet", index=False)
    cov.to_csv(root / "coverage_daily" / f"coverage_daily_{ZONE}.csv", index=False)


@pytest.fixture
def sealed_and_tail(tmp_path, monkeypatch):
    """Sealed record 2026-08-25…08-31 (area 0.10); tail run 2026-08-25…09-05 (area 0.20, so the
    overlap days differ); tail meta ok; one flagged tail day (09-03)."""
    rec, tail = tmp_path / "rec", tmp_path / "tail"
    s_dates = pd.date_range("2026-08-25", "2026-08-31", freq="D")
    _write(rec, *_frames(s_dates, 0.10))
    t_dates = pd.date_range("2026-08-25", "2026-09-05", freq="D")
    _write(tail, *_frames(t_dates, 0.20))
    (tail / "TAIL.json").write_text(json.dumps({
        "status": "ok", "record_id": record.RECORD_ID, "through": "2026-09-05",
        "produced_at_utc": "2026-09-06T14:30:00Z"}))
    pd.DataFrame({"zone": [ZONE], "date": ["2026-09-03"], "reason": ["region-wide blank ice run"]}
                 ).to_csv(tail / "tail_flags.csv", index=False)
    pd.DataFrame({"zone": [ZONE], "date": ["2026-08-30"], "column": ["area_frac"], "sealed": [0.10],
                  "tail": [0.20], "cause": ["record-edge event continues past 31 Aug"]}
                 ).to_csv(tail / "edge_revisions.csv", index=False)
    monkeypatch.setenv("MHW_RECORD_DIR", str(rec))
    monkeypatch.setenv("MHW_TAIL_DIR", str(tail))
    return rec, tail


def test_certified_days_are_sealed_except_listed_revisions(sealed_and_tail):
    df = record.load_zone(ZONE)
    assert df["date"].is_unique
    cert = df[df["date"].dt.date <= record.CERTIFIED_THROUGH]
    assert (cert["source"] == record.SOURCE_SEALED).all()
    unrevised = cert[cert["date"] != pd.Timestamp("2026-08-30")]
    assert np.allclose(unrevised["area_frac"], 0.10) and not unrevised["revised"].any()
    tail = df[df["date"].dt.date > record.CERTIFIED_THROUGH]
    assert (tail["source"] == record.SOURCE_TAIL).all()
    assert list(tail["date"].dt.strftime("%Y-%m-%d")) == [f"2026-09-0{i}" for i in range(1, 6)]
    assert df.attrs["tail_through"] == date(2026, 9, 5)


def test_flagged_tail_day_is_not_scored_never_zero(sealed_and_tail):
    df = record.load_zone(ZONE)
    d = df[df["date"] == pd.Timestamp("2026-09-03")].iloc[0]
    assert d["flagged"] and d["hatched"] and d["gap"] and not d["eligible"]
    assert np.isnan(d["area_plot"]) and d["label"] == record.LABEL_FLAGGED
    other = df[df["date"] == pd.Timestamp("2026-09-02")].iloc[0]
    assert not other["flagged"] and other["eligible"] and other["area_plot"] == pytest.approx(0.20)


def test_edge_revision_is_shown_marked_revised_with_sealed_value_kept(sealed_and_tail):
    """Col. Raj, 1 Dec 2026: the sealed vintage never changes, but the board may show the revised
    value for a late-August day, marked as revised relative to the sealed record."""
    r = record.edge_revisions(ZONE)
    assert len(r) == 1 and r.iloc[0]["date"] == pd.Timestamp("2026-08-30")
    df = record.load_zone(ZONE)
    row = df[df["date"] == pd.Timestamp("2026-08-30")].iloc[0]
    assert row["revised"] and row["source"] == record.SOURCE_SEALED
    assert row["area_frac"] == pytest.approx(0.20)            # the revised value is shown …
    assert row["sealed_area_frac"] == pytest.approx(0.10)     # … with the sealed value kept beside it
    assert df["date"].is_unique and len(df) == 12


def test_monthly_summary_marks_tail_months_provisional(sealed_and_tail):
    m = record.monthly_summary(record.load_zone(ZONE), area_thresh=0.05).set_index("month")
    assert not m.loc[pd.Period("2026-08", "M"), "provisional"]
    assert m.loc[pd.Period("2026-09", "M"), "provisional"]
    assert not m.loc[pd.Period("2026-09", "M"), "complete"]   # 5 of 30 days present


def test_no_tail_when_meta_missing_or_not_ok(sealed_and_tail):
    rec, tail = sealed_and_tail
    (tail / "TAIL.json").write_text(json.dumps({"status": "failed", "record_id": record.RECORD_ID,
                                                "through": "2026-09-05"}))
    df = record.load_zone(ZONE)
    assert (df["source"] == record.SOURCE_SEALED).all() and df.attrs["tail_through"] is None
    assert record.tail_flags(ZONE).empty and record.edge_revisions(ZONE).empty
    (tail / "TAIL.json").unlink()
    assert record.tail_through() is None
    assert len(record.load_zone(ZONE)) == 7


def test_tail_for_another_record_id_is_ignored(sealed_and_tail):
    rec, tail = sealed_and_tail
    (tail / "TAIL.json").write_text(json.dumps({"status": "ok", "record_id": record.PREDECESSOR_ID,
                                                "through": "2026-09-05"}))
    assert record.tail_meta() is None


def test_states_store_lookup_sealed_then_tail(tmp_path, monkeypatch):
    rec, tail = tmp_path / "rec", tmp_path / "tail"
    (rec / "states_grid" / f"states_{ZONE}_2026-01-01_2026-08-31.zarr").mkdir(parents=True)
    (tail / "states_grid" / f"states_{ZONE}_2026-01-01_2026-09-05.zarr").mkdir(parents=True)
    (tail / "TAIL.json").write_text(json.dumps({"status": "ok", "record_id": record.RECORD_ID,
                                                "through": "2026-09-05"}))
    monkeypatch.setenv("MHW_RECORD_DIR", str(rec))
    monkeypatch.setenv("MHW_TAIL_DIR", str(tail))
    stores = record.list_states_stores()
    assert [s["source"] for s in stores] == [record.SOURCE_SEALED, record.SOURCE_TAIL]
    assert stores[1]["start"] == "2026-09-01"    # the tail store is listed only after the certified end
    assert record.find_states_store(ZONE, date(2026, 8, 31))["source"] == record.SOURCE_SEALED
    assert record.find_states_store(ZONE, date(2026, 9, 1))["source"] == record.SOURCE_TAIL
    assert record.find_states_store(ZONE, date(2026, 9, 6)) is None


def test_banner_text_states_tail_status():
    assert "certified to 31 August 2026" in record.banner_text(None)
    t = record.banner_text(date(2026, 11, 13))
    assert "13 November 2026" in t and "uncertified" in t and "cannot be cited" in t


def test_tail_window_check(monkeypatch):
    from mhw import d1_policy

    class P:  # minimal stand-in for d1_policy.Policy
        start, end = date(1982, 1, 1), date(2026, 8, 31)

    monkeypatch.delenv("MHW_D1_TAIL_END", raising=False)
    with pytest.raises(d1_policy.PolicyError):
        d1_policy.check_window(P, date(1982, 1, 1), date(2026, 9, 1))
    monkeypatch.setenv("MHW_D1_TAIL_END", "2026-11-13")
    d1_policy.check_window(P, date(1982, 1, 1), date(2026, 11, 13))      # tail end admits the extension
    with pytest.raises(d1_policy.PolicyError):
        d1_policy.check_window(P, date(1982, 1, 1), date(2026, 11, 14))  # but not beyond it
    monkeypatch.setenv("MHW_D1_TAIL_END", "2026-08-30")
    with pytest.raises(d1_policy.PolicyError):                           # before the certified end: refused
        d1_policy.check_window(P, date(1982, 1, 1), date(2026, 8, 30))
