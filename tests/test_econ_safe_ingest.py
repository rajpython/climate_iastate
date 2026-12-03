"""Pure-transform tests for the Economic SAFE ingest (no IO)."""
import pandas as pd

from mhw.econ.areas import fmp_area_code, fmp_area_label
from mhw.econ.confidential import normalize_suppression
from mhw.econ.ingest_safe import tidy_report
from mhw.econ.safe_reports import get_report


def test_fmp_area_normalization():
    assert fmp_area_code("Bering Sea and Aleutian Islands") == "bsai"
    assert fmp_area_code("Gulf of Alaska") == "goa"
    assert fmp_area_code("All Alaska") == "ak"
    assert fmp_area_code("Narnia") is None
    assert fmp_area_label("goa") == "Gulf of Alaska"


def test_tidy_report_gfsafe002():
    raw = pd.DataFrame({
        "FMP_AREA": ["Bering Sea and Aleutian Islands", "Gulf of Alaska"],
        "HARVEST_SECTOR": ["All Sectors", "All Sectors"],
        "SPECIES_GROUP": ["Pollock", "Pacific Cod"],
        "YEAR": [2024, 2024],
        "RETAINED_CATCH_MT": ["1298586", "20000"],
        "EXVESSEL_VALUE": ["373983694", "50000000"],
    })
    out = tidy_report(raw, get_report("gfsafe002"))
    assert list(out["area_code"]) == ["bsai", "goa"]
    assert out["area_label"].iloc[0] == "Bering Sea & Aleutian Islands"
    assert out["year"].dtype == "Int64" and out["year"].iloc[0] == 2024
    # measures coerced to numeric
    assert out["retained_catch_mt"].iloc[0] == 1298586
    assert out["exvessel_value"].iloc[0] == 373983694
    assert (out["report_id"] == "gfsafe002").all()
    assert (out["family"] == "value").all()
    assert "fmp_area" not in out.columns


def test_suppression_bands():
    raw = pd.DataFrame({"PERCENT_VAL_SUPPRESSED": ["0%", "1-5%", "100%", "weird", None]})
    out = normalize_suppression(raw, "PERCENT_VAL_SUPPRESSED")
    assert list(out["suppressed"]) == [False, True, True, False, False]
    assert out["suppressed_pct"].iloc[1] == 3.0
    assert out["suppressed_band"].iloc[2] == "100%"
    assert pd.isna(out["suppressed_band"].iloc[3])          # 'weird' not a band
    assert "PERCENT_VAL_SUPPRESSED" not in out.columns


def test_missing_sentinel_blanked():
    raw = pd.DataFrame({
        "FMP_AREA": ["Gulf of Alaska", "Gulf of Alaska", "Gulf of Alaska"],
        "FLEET_PORT": ["Inshore Floating Processors", "Kodiak Shoreside Processors", "AFA CP"],
        "YEAR": [2024, 2024, 2024],
        "WSVAL_M": [-9999, 42.5, -8888],     # both negative sentinels are blanked
        "PROCESSING_PERMITS": [-9999, 5, 3],  # undeclared numeric col also cleaned
    })
    out = tidy_report(raw, get_report("gfsafe014"))
    assert pd.isna(out["wsval_m"].iloc[0]) and out["wsval_m"].iloc[1] == 42.5
    assert pd.isna(out["wsval_m"].iloc[2])            # -8888 sentinel also blanked
    assert pd.isna(out["processing_permits"].iloc[0])
    assert (out.select_dtypes("number").drop(columns=["year"]) < 0).sum().sum() == 0


def test_tidy_report_with_suppression():
    raw = pd.DataFrame({
        "FMP_AREA": ["Bering Sea and Aleutian Islands"],
        "GEAR": ["Trawl"], "SECTOR": ["Catcher Vessels"], "SPECIES": ["Pollock"],
        "YEAR": [2024], "EXVES_VAL": [100], "PERCENT_VAL_SUPPRESSED": ["1-5%"],
    })
    out = tidy_report(raw, get_report("gfsafe007"))
    assert out["suppressed"].iloc[0] is True or bool(out["suppressed"].iloc[0])
    assert "percent_val_suppressed" not in out.columns


def test_discover_files_prefix_glob_and_overlap_guard(tmp_path):
    """Exports are found by AKFIN code prefix (a new vintage's filename needs no registry change);
    a split export with disjoint years is accepted, overlapping vintages are refused."""
    import pytest

    from mhw.econ.ingest_safe import _check_disjoint_years, discover_files

    r = get_report("gfsafe004")
    (tmp_path / "GFSAFE004-2003-2009.csv").write_text("YEAR,X\n2003,1\n")
    (tmp_path / "GFSAFE004-2010-2025.csv").write_text("YEAR,X\n2010,1\n2025,1\n")
    (tmp_path / "GFSAFE004-2003-2009.numbers").write_text("not a csv")
    (tmp_path / "GFSAFE001-2003-2025.csv").write_text("YEAR,X\n2003,1\n")
    found = discover_files(r, tmp_path)
    assert [p.name for p in found] == ["GFSAFE004-2003-2009.csv", "GFSAFE004-2010-2025.csv"]
    frames = [pd.read_csv(p) for p in found]
    _check_disjoint_years(frames, found, r.code)          # disjoint → fine
    (tmp_path / "GFSAFE004-2010-2024.csv").write_text("YEAR,X\n2010,1\n2024,1\n")   # stale vintage
    found2 = discover_files(r, tmp_path)
    with pytest.raises(ValueError, match="overlap"):
        _check_disjoint_years([pd.read_csv(p) for p in found2], found2, r.code)
    with pytest.raises(FileNotFoundError):
        discover_files(get_report("gfsafe002"), tmp_path)   # nothing for that code, registry file absent


def test_dedupe_rows_drops_exact_copies_and_keeps_first_key_clash(capsys):
    from mhw.econ.ingest_safe import dedupe_rows
    r = get_report("gfsafe011")
    df = pd.DataFrame({"year": [2023, 2023, 2023, 2024], "area_code": ["GOA"] * 4,
                       "fleet": ["Jig", "Jig", "Jig", "Jig"], "vessels": [5, 5, 5, 6],
                       "exvesvalpervessel_k": [413.07, 413.07, 413.01, 400.0]})
    out = dedupe_rows(df, r)
    assert len(out) == 2 and out.loc[out.year == 2023, "exvesvalpervessel_k"].iloc[0] == 413.07
    assert "GFSAFE011" in capsys.readouterr().out
    # a genuine clash (values differ materially) is kept, not merged
    df2 = pd.DataFrame({"year": [2023, 2023], "area_code": ["GOA"] * 2, "fleet": ["Jig"] * 2,
                        "vessels": [5, 9], "exvesvalpervessel_k": [413.0, 250.0]})
    assert len(dedupe_rows(df2, r)) == 2
