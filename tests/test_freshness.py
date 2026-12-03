"""Freshness checker — pure helpers only (no network)."""
import datetime as dt

import pytest

from mhw.ops.freshness import (
    PROBES,
    classify,
    get_field,
    latest_init_month,
    load_config,
    load_layers,
    next_scheduled_run,
    parse_akfin_item_value,
    parse_akfin_select_max_year,
    parse_cefi_latest_release,
    parse_cpc_ao_last,
    parse_ncei_accession_latest_year,
    parse_ncei_latest,
    parse_psl_forecast_init,
    parse_psl_pdo_last,
)


def test_classify_dates_with_lag():
    assert classify("continuous", "date", "2026-11-28", "2026-11-28", 2) == "CURRENT"
    assert classify("continuous", "date", "2026-11-26", "2026-11-28", 2) == "CURRENT"
    assert classify("continuous", "date", "2026-11-25", "2026-11-28", 2) == "BEHIND"
    assert classify("continuous", "date", None, "2026-11-28") == "UNKNOWN"
    assert classify("continuous", "date", "2026-11-28", None) == "UNREACHABLE"


def test_classify_year_month_release():
    assert classify("periodic", "year", 2024, 2025) == "BEHIND"
    assert classify("periodic", "year", "2025", 2025) == "CURRENT"
    assert classify("continuous", "month", "2026-11", "2026-11") == "CURRENT"
    assert classify("continuous", "month", "2026-10", "2026-11") == "BEHIND"
    assert classify("release", "release", "r20250912", "r20260701") == "BEHIND"
    with pytest.raises(ValueError):
        classify("x", "weird", 1, 1)


def test_get_field_paths():
    payload = {"tail": {"through": "2026-11-28"}, "records": [{"date": "a"}, {"date": "b", "year": 2025}],
               "reports": [{"year_span": "2003-2024"}, {"year_span": "2009-2025"}]}
    assert get_field(payload, "tail.through") == "2026-11-28"
    assert get_field(payload, "records[-1].date") == "b"
    assert get_field(payload, "max(records.year)") == 2025
    assert get_field(payload, "max(reports.year_span)") == 2025


def test_parsers():
    html = 'oisst-avhrr-v02r01.20261127.nc  oisst-avhrr-v02r01.20261128_preliminary.nc'
    assert parse_ncei_latest(html) == "2026-11-28"
    assert parse_cpc_ao_last("year,month,day,v\n2026,11,28,0.1\n2026,11,29,0.33\n") == "2026-11-29"
    assert parse_psl_pdo_last("Date,Value\n2026-09-01,   -1.082\n2026-10-01,-9999.000\n") == "2026-09-01"
    assert parse_psl_forecast_init("<p>Forecast initial time November 2026</p>") == "2026-11"
    assert parse_akfin_item_value('<input type="hidden" name="P2001_MAXRPTYR" id="P2001_MAXRPTYR" value="2025">',
                                  "P2001_MAXRPTYR") == "2025"
    sel = '<select id="P950_MAX_YEAR" name="x"><option value="2023">2023</option><option value="2024">2024</option></select>'
    assert parse_akfin_select_max_year(sel, "P950_MAX_YEAR") == "2024"
    idx = {"a": [{"path": ".../monthly/regrid/r20250912/x.nc"}, {"path": ".../monthly/regrid/r20260701/x.nc"}]}
    assert parse_cefi_latest_release(idx) == "r20260701"
    acc = parse_ncei_accession_latest_year('href="2.1/" href="2.2/"', 'href="2022/" href="2024/"')
    assert acc == {"version": "2.2", "year": "2024"}


def test_registry_loads_and_is_well_formed():
    layers = load_layers()
    ids = [ly["id"] for ly in layers]
    assert len(ids) == len(set(ids)) and len(layers) >= 15
    for ly in layers:
        assert ly["kind"] in ("continuous", "periodic", "release")
        assert ly["compare"] in ("date", "month", "year", "release")
        assert "type" in ly["upstream"] and "type" in ly["board"]
        assert ly["upstream"]["type"] in PROBES
        assert ly["action"] and ly["season"]
    assert isinstance(dt.date.today(), dt.date)


def test_psl_forecast_layer_reads_the_file_time_coordinate_not_a_header():
    """Regression for the 2026-12-03 auditor finding: PSL rewrites NMME_prob90_latest.nc daily, so
    the Last-Modified month is not the initialization month. The probe must read start_time."""
    psl = next(ly for ly in load_layers() if ly["id"] == "psl_mhw_forecast")
    assert psl["upstream"]["type"] == "psl_forecast_file"
    assert psl["upstream"]["file"].endswith("NMME_prob90_latest.nc")
    # the pure part of the probe: newest start_time → 'YYYY-MM'
    times = [dt.datetime(2021, 1, 1), dt.datetime(2026, 10, 1), dt.datetime(2026, 11, 1)]
    assert latest_init_month(times) == "2026-11"
    assert latest_init_month(["2026-11-01 00:00:00", "2026-09-01"]) == "2026-11"
    with pytest.raises(RuntimeError):
        latest_init_month([])


def test_schedule_block_and_next_run():
    cfg = load_config()
    for host in ("vm", "mac"):
        s = cfg["schedule"][host]
        assert s["weekday"] == "Monday" and s["cron"] and s["time"] and s["tz"]
    # Thursday 3 Dec 2026 19:00Z → the VM's Monday 15:45 UTC run is 7 Dec
    thu = dt.datetime(2026, 12, 3, 19, 0, tzinfo=dt.timezone.utc)
    assert next_scheduled_run(thu, "Monday", "15:45", "UTC") == "2026-12-07T15:45:00Z"
    # exactly at the run instant → the following week (strictly after)
    mon = dt.datetime(2026, 12, 7, 15, 45, tzinfo=dt.timezone.utc)
    assert next_scheduled_run(mon, "Monday", "15:45", "UTC") == "2026-12-14T15:45:00Z"
    assert next_scheduled_run(mon - dt.timedelta(minutes=1), "Monday", "15:45") == "2026-12-07T15:45:00Z"
    # Mac: 08:45 America/Chicago on a Monday in December (CST = UTC−6) → 14:45Z
    assert next_scheduled_run(thu, "Monday", "08:45", "America/Chicago") == "2026-12-07T14:45:00Z"
