"""Ingest AKFIN Groundfish Economic SAFE exports (GFSAFE*) into tidy parquet — one per report.

Reads the CSV exports in ``data/raw/akfin_exports/`` (downloaded from AKFIN's public Apex reports),
normalizes each against its :class:`mhw.econ.safe_reports.EconReport` descriptor, and caches one
parquet per report under ``data/raw/econ_safe/``. Source-specific facts live in the registry, not
here — adding/adjusting a report is a registry edit.

Normalization (pure, per report): lower-case columns, FMP_AREA → ``area_code``/``area_label``
(BSAI/GOA/All-Alaska), numeric coercion of the report's measures, and the suppression band column →
``suppressed_band``/``suppressed_pct``/``suppressed`` annotations (values are kept, never dropped —
AKFIN publishes these as non-confidential aggregates). GFSAFE004's two-file export (a download
size-limit split) is concatenated into one report.

CLI: mhw-ingest-econ-safe [--report gfsafe002] [--family value]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from mhw.econ import areas
from mhw.econ.confidential import normalize_suppression
from mhw.econ.safe_reports import (
    ALL_REPORTS,
    CRAB_REPORTS,
    SAFE_REPORTS,
    EconReport,
    get_report,
    reports_by_family,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
EXPORTS_DIR = PROJECT_ROOT / "data" / "raw" / "akfin_exports"
OUT_DIR = PROJECT_ROOT / "data" / "raw" / "econ_safe"

# AKFIN codes suppressed / not-available cells with negative sentinels (-9999, -8888, …). Every
# Economic SAFE measure (catch, value, price, counts, weeks, lengths, tonnage, shares) is
# non-negative, so any negative value is a sentinel to blank.


# ---------------------------------------------------------------------------
# Pure transform (network-free, unit-testable)
# ---------------------------------------------------------------------------

def tidy_report(df: pd.DataFrame, report: EconReport) -> pd.DataFrame:
    """Normalize one report's raw rows to the tidy schema (network-free).

    Lower-cases columns, maps FMP_AREA → ``area_code`` + ``area_label``, coerces YEAR and the
    report's measures to numbers, annotates the suppression band, and stamps ``report_id`` +
    ``family``. Rows with an unrecognised FMP area are kept with a null ``area_code``.
    """
    out = df.copy()
    out.columns = [c.strip().lower() for c in out.columns]

    if "fmp_area" in out.columns:
        out["area_code"] = out["fmp_area"].map(areas.fmp_area_code)
        out["area_label"] = out["area_code"].map(areas.fmp_area_label)
        out = out.drop(columns=["fmp_area"])

    if "year" in out.columns:
        out["year"] = pd.to_numeric(out["year"], errors="coerce").astype("Int64")

    for m in report.measures:
        c = m.col.lower()
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")

    # Blank negative suppressed/missing sentinels (-9999, -8888, …) to NaN across every numeric
    # column (except year) so they are never plotted, summed, or returned by the API. All SAFE
    # measures are non-negative, so a negative value is always a sentinel.
    num_cols = [c for c in out.select_dtypes("number").columns if c != "year"]
    if num_cols:
        out[num_cols] = out[num_cols].where(out[num_cols] >= 0)

    if report.suppression_col:
        out = normalize_suppression(out, report.suppression_col.lower())

    out["report_id"] = report.id
    out["family"] = report.family
    return out.reset_index(drop=True)


# ---------------------------------------------------------------------------
# IO / orchestration
# ---------------------------------------------------------------------------

def discover_files(report: EconReport, exports_dir: Path = EXPORTS_DIR) -> list[Path]:
    """The CSV export(s) for *report*: every ``<CODE>-*.csv`` in *exports_dir* (AKFIN names exports
    ``<CODE>-<first year>-<last year>.csv``, so a new vintage lands under a new name and nothing in
    the registry has to change); falls back to the registry's ``files`` when none match. Multi-part
    exports (GFSAFE004 is split by an export size limit) are all returned, sorted."""
    found = sorted(exports_dir.glob(f"{report.code}-*.csv"))
    if found:
        return found
    paths = [exports_dir / f for f in report.files]
    missing = [p for p in paths if not p.exists()]
    if missing:
        raise FileNotFoundError(f"Missing export for {report.code}: {missing[0]}")
    return paths


def _check_disjoint_years(frames: list[pd.DataFrame], paths: list[Path], code: str) -> None:
    """Multi-file exports must cover disjoint YEAR ranges (a split export). Overlap means a stale
    vintage sits beside a new one (e.g. ``-2003-2024.csv`` and ``-2003-2025.csv``) — refuse rather
    than double count; the operator moves the old vintage to a subfolder."""
    spans = []
    for f, p in zip(frames, paths):
        if "YEAR" in f.columns and f["YEAR"].notna().any():
            spans.append((int(f["YEAR"].min()), int(f["YEAR"].max()), p.name))
    spans.sort()
    for (a0, a1, an), (b0, b1, bn) in zip(spans, spans[1:]):
        if b0 <= a1:
            raise ValueError(
                f"{code}: exports {an} ({a0}-{a1}) and {bn} ({b0}-{b1}) overlap in YEAR — a stale "
                f"vintage is sitting beside a new one; move the old file out of the exports folder.")


def read_report(report: EconReport, exports_dir: Path = EXPORTS_DIR) -> pd.DataFrame:
    """Read a report's CSV file(s) (concatenating multi-file exports) and tidy it."""
    paths = discover_files(report, exports_dir)
    frames = [pd.read_csv(p) for p in paths]
    if len(frames) > 1:
        _check_disjoint_years(frames, paths, report.code)
    raw = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    return dedupe_rows(tidy_report(raw, report), report)


def dedupe_rows(df: pd.DataFrame, report: EconReport, rel_tol: float = 1e-3) -> pd.DataFrame:
    """Drop exact duplicate rows; merge rows that share a key AND agree on every measure to within
    *rel_tol* (keep first); leave genuine key clashes alone and say so.

    AKFIN's GFSAFE011 table shipped every 2009–2024 row twice in the 2026 vintage (exact copies,
    plus three 2023 keys that differ only in the last decimal of value-per-vessel). Exact copies
    are always safe to drop and near-identical pairs are the same fact twice; anything else is kept
    because the registry key may be incomplete (e.g. season-keyed crab tables) and summing or
    dropping would be wrong. The NOTE line makes every case visible in the ingest log."""
    n0 = len(df)
    out = df.drop_duplicates().reset_index(drop=True)
    # Key = every text column plus year/season (NOT just the registry's dimensions: a report can
    # carry a text column the registry does not model, e.g. GFSAFE012's PRODUCT, and two products
    # with all-zero measures must not be merged). Metadata columns added by tidy_report excluded.
    meta = {"area_label", "report_id", "family"}
    key = [c for c in ("year", "season") if c in out.columns] + \
          [c for c in out.columns if out[c].dtype == object and c not in meta and c not in ("year", "season")]
    merged = kept = 0
    if key and out.duplicated(key, keep=False).any():
        num = [c for c in out.select_dtypes("number").columns if c not in key]
        def _near(g: pd.DataFrame) -> bool:
            if len(g) < 2:
                return False
            a = g[num].astype(float)
            na = a.isna()
            if not na.eq(na.iloc[0], axis=1).all().all():
                return False              # a blanked suppression row beside a value row is NOT a duplicate
            a = a.loc[:, ~na.iloc[0]]     # compare the columns that are populated in every row
            span = (a.max() - a.min()).fillna(0.0)
            scale = a.abs().max().fillna(0.0)
            return bool((span <= rel_tol * scale + 1e-9).all())
        flags = out.groupby(key, dropna=False, sort=False).apply(_near)
        near_keys = set(flags[flags].index)
        is_dup = out.duplicated(key, keep="first")
        in_near = pd.MultiIndex.from_frame(out[key]).isin(near_keys) if len(key) > 1 else out[key[0]].isin(near_keys)
        drop = is_dup & pd.Series(in_near, index=out.index)
        merged = int(drop.sum())
        kept = int((is_dup & ~drop).sum())
        out = out[~drop].reset_index(drop=True)
    if n0 - len(df.drop_duplicates()) or merged or kept:
        print(f"  NOTE {report.code}: dropped {n0 - len(df.drop_duplicates())} exact duplicate rows; "
              f"merged {merged} near-identical key duplicates; kept {kept} genuine key clashes")
    return out


def save_parquet(df: pd.DataFrame, report: EconReport, out_dir: Path = OUT_DIR) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / report.parquet_name
    df.to_parquet(out, index=False)
    return out


def build(reports: list[EconReport], exports_dir: Path = EXPORTS_DIR,
          out_dir: Path = OUT_DIR) -> list[Path]:
    """Ingest each report → parquet; returns the written paths."""
    written = []
    for r in reports:
        df = read_report(r, exports_dir)
        p = save_parquet(df, r, out_dir)
        yrs = f"{int(df['year'].min())}–{int(df['year'].max())}" if "year" in df else "?"
        print(f"  {r.code:10s} {len(df):>7,} rows  {yrs}  → {p.name}")
        written.append(p)
    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Ingest AKFIN Groundfish Economic SAFE CSV exports into tidy parquet.")
    p.add_argument("--report", default=None, help="Single report id (e.g. gfsafe002)")
    p.add_argument("--family", default=None, help="Ingest a whole family (e.g. value)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.report:
        r = get_report(args.report)
        if r is None:
            print(f"Unknown report {args.report!r}; known: {sorted(SAFE_REPORTS)}")
            return
        reports = [r]
    elif args.family:
        reports = reports_by_family(args.family) or [
            r for r in CRAB_REPORTS.values() if r.family == args.family]
        if not reports:
            print(f"No reports in family {args.family!r}")
            return
    else:
        reports = list(ALL_REPORTS.values())

    print(f"Ingesting {len(reports)} Economic SAFE report(s) from {EXPORTS_DIR} …")
    paths = build(reports)
    print(f"Done — {len(paths)} parquet(s) in {OUT_DIR}")


if __name__ == "__main__":
    main()
