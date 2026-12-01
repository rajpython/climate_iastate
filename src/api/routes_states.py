"""Routes for regional state aggregates and event detection (v1).

URL conventions (under /v1 router prefix added in main.py):
    GET /regions                       List all regions
    GET /regions/{id}                  Single region metadata
    GET /regions/{id}/states           Daily aggregate time series
    GET /regions/{id}/events           Regional MHW event summaries

Parquet columns (Ibar/Dbar/Cbar/Obar) follow Hobday-paper notation; the API
exposes them as mean_intensity / mean_duration / cumul_intensity / onset_rate
to keep the JSON contract snake_case.

Source: the board's heatwave record, sealed vintage #8 (D1F), certified 1982-01-01 … 2026-08-31, joined to
its coverage sidecar, followed by the live tail (uncertified, provisional; ``source = "tail"``). Values are
the record's own, except that a no-coverage day (unknown share > 0.25 and nothing scorable) returns null
metrics instead of 0; each day also carries its unknown share, eligibility (unknown share ≤ 0.25), board
label and source. Event detection skips ineligible days (they neither start, extend nor break an event).
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd
import yaml
from fastapi import APIRouter, HTTPException, Query

from api.schema import DailyState, EventSummary, RegionInfo
from mhw import record

router = APIRouter()

ROOT         = Path(__file__).parents[2]
AGG_DIR      = record.agg_dir()   # the staged heatwave record (vintage #7, D1)
_cfg         = yaml.safe_load((ROOT / "config" / "climatology.yml").read_text())
AREA_THRESH  = float(_cfg["regional_events"]["area_frac_threshold"])
GAP_DAYS     = int(_cfg["mhw_definition"]["gap_days"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _list_regions() -> list[str]:
    return sorted(
        p.stem.replace("region_daily_", "")
        for p in AGG_DIR.glob("region_daily_*.parquet")
    )


def _tail_key() -> str:
    """Cache key component: the published tail's identity, so a nightly tail update is picked up."""
    m = record.tail_meta()
    return "" if m is None else f"{m.get('through')}|{m.get('produced_at_utc')}"


@lru_cache(maxsize=32)
def _load_zone_keyed(region: str, tail_key: str) -> pd.DataFrame | None:
    df = record.load_zone(region)
    if df is not None:
        df["date"] = pd.to_datetime(df["date"]).dt.date
    return df


def _load_zone_cached(region: str) -> pd.DataFrame | None:
    # The sealed record is static; the tail changes nightly, so the cache is keyed by its identity.
    return _load_zone_keyed(region, _tail_key())


def _load_agg(region: str) -> pd.DataFrame:
    df = _load_zone_cached(region) if region in _list_regions() else None
    if df is None:
        raise HTTPException(status_code=404, detail=f"No data for region '{region}'")
    return df.copy()


def _region_info(region: str) -> RegionInfo:
    df = _load_agg(region)
    return RegionInfo(
        region_id=region,
        start_date=df["date"].min(),
        end_date=df["date"].max(),
        n_days=len(df),
    )


def _detect_events(df: pd.DataFrame) -> list[EventSummary]:
    """Detect MHW events from aggregates using area_frac > AREA_THRESH."""
    events: list[EventSummary] = []
    in_event = False
    start_idx = 0
    event_id = 0
    gap_count = 0

    for i, row in df.iterrows():
        if not row.get("eligible", True):
            continue   # incomplete coverage: neither starts, extends nor breaks an event
        active = row["area_frac"] > AREA_THRESH
        if not in_event:
            if active:
                in_event = True
                start_idx = i
                gap_count = 0
        else:
            if active:
                gap_count = 0
            else:
                gap_count += 1
                if gap_count > GAP_DAYS:
                    end_idx = i - gap_count
                    seg = df.loc[start_idx:end_idx]
                    if len(seg) >= 5:
                        peak = seg.loc[seg["area_frac"].idxmax()]
                        event_id += 1
                        events.append(EventSummary(
                            event_id=event_id,
                            start_date=seg["date"].iloc[0],
                            end_date=seg["date"].iloc[-1],
                            duration_days=len(seg),
                            peak_date=peak["date"],
                            peak_area_frac=round(float(peak["area_frac"]), 4),
                            peak_intensity=round(float(peak["Ibar"]), 3),
                            mean_cumul_intensity=round(float(seg["Cbar"].mean()), 3),
                        ))
                    in_event = False
                    gap_count = 0

    if in_event:
        seg = df.loc[start_idx:]
        if len(seg) >= 5:
            peak = seg.loc[seg["area_frac"].idxmax()]
            event_id += 1
            events.append(EventSummary(
                event_id=event_id,
                start_date=seg["date"].iloc[0],
                end_date=seg["date"].iloc[-1],
                duration_days=len(seg),
                peak_date=peak["date"],
                peak_area_frac=round(float(peak["area_frac"]), 4),
                peak_intensity=round(float(peak["Ibar"]), 3),
                mean_cumul_intensity=round(float(seg["Cbar"].mean()), 3),
            ))

    return events


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/regions", response_model=list[RegionInfo])
def list_regions():
    """List all regions that have aggregated daily data."""
    return [_region_info(r) for r in _list_regions()]


@router.get("/regions/{region_id}", response_model=RegionInfo)
def get_region(region_id: str):
    """Return metadata for a single region (date range and row count)."""
    return _region_info(region_id)


@router.get("/regions/{region_id}/states", response_model=list[DailyState])
def get_daily_states(
    region_id: str,
    start: date | None = Query(None, description="Start date YYYY-MM-DD"),
    end:   date | None = Query(None, description="End date YYYY-MM-DD"),
):
    """Return daily aggregated MHW state metrics for a region (sealed vintage #8, D1F, plus live tail).

    A day with ``eligible = false`` (unknown share above 0.25) is incomplete coverage. Where
    nothing in the zone could be scored on such a day, every metric is null (the record's 0 there
    is not an observed zero); otherwise the record's published value is returned with the flag.
    ``source`` says whether the day is from the sealed record or the uncertified live tail; a tail
    day ``flagged`` for review carries null metrics.
    """
    df = _load_agg(region_id)
    if start:
        df = df[df["date"] >= start]
    if end:
        df = df[df["date"] <= end]
    if df.empty:
        raise HTTPException(status_code=404, detail="No data in requested date range")

    def _v(r, col, nd):
        # A no-coverage day (gap) is never reported as 0: its metrics are null.
        return None if r["gap"] else round(float(r[col]), nd)

    return [
        DailyState(
            date=r["date"],
            area_frac=_v(r, "area_frac", 4),
            mean_intensity=_v(r, "Ibar", 3),
            mean_duration=_v(r, "Dbar", 2),
            cumul_intensity=_v(r, "Cbar", 3),
            onset_rate=_v(r, "Obar", 3),
            unknown_share=round(float(r["unknown_share"]), 4),
            eligible=bool(r["eligible"]),
            coverage=str(r["label"]),
            source=str(r["source"]) if "source" in df else record.SOURCE_SEALED,
            flagged=bool(r["flagged"]) if "flagged" in df else False,
        )
        for _, r in df.iterrows()
    ]


@router.get("/regions/{region_id}/events", response_model=list[EventSummary])
def get_events(
    region_id: str,
    start: date | None = Query(None, description="Start date YYYY-MM-DD"),
    end:   date | None = Query(None, description="End date YYYY-MM-DD"),
    min_duration: int  = Query(5, ge=1, description="Minimum event duration in days"),
):
    """Detect and return MHW events for a region."""
    df = _load_agg(region_id)
    if start:
        df = df[df["date"] >= start]
    if end:
        df = df[df["date"] <= end]
    events = _detect_events(df)
    return [e for e in events if e.duration_days >= min_duration]
