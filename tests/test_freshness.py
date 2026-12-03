"""Freshness checker — pure helpers only (no network)."""
import datetime as dt

import pytest

from mhw.ops.freshness import (
    classify,
    get_field,
    load_layers,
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
        assert ly["action"] and ly["season"]
    assert isinstance(dt.date.today(), dt.date)
