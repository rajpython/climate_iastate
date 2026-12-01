"""Routes describing the heatwave record the board serves: the sealed vintage and the live tail.

    GET /v1/record            identity of the sealed vintage + tail status (TAIL.json, verbatim)
    GET /v1/record/tail/flags  zone-days the tail flagged as not scored
    GET /v1/record/tail/runs   region-wide blank-ice runs found in the tail (admin reporting)
    GET /v1/record/tail/revisions  certified days the tail run revised (record-edge events)

Everything here is read from the staged record and the published tail folder; nothing is computed.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException

from mhw import record

router = APIRouter()


def _record_json() -> dict:
    p = record.record_dir() / "RECORD.json"
    if not p.exists():
        raise HTTPException(status_code=503, detail="heatwave record not staged")
    return json.loads(p.read_text())


@router.get("/record")
def get_record() -> dict:
    """The sealed vintage the board is pinned to, and the live tail's TAIL.json (or null)."""
    rec = _record_json()
    return {
        "record_id": record.RECORD_ID,
        "vintage": record.VINTAGE_LABEL,
        "certified_through": record.CERTIFIED_THROUGH.isoformat(),
        "manifest_sha256": rec.get("manifest_sha256"),
        "seal_sha256": rec.get("seal_sha256"),
        "staged": rec,
        "tail": record.tail_meta(),
        "tail_label": record.TAIL_LABEL,
    }


@router.get("/record/tail/flags")
def get_tail_flags() -> list[dict]:
    f = record.tail_flags()
    f["date"] = f["date"].dt.strftime("%Y-%m-%d")
    return f.to_dict("records")


@router.get("/record/tail/runs")
def get_tail_runs() -> list[dict]:
    p = record.tail_dir() / "blank_runs.csv"
    if record.tail_meta() is None or not p.exists():
        return []
    import pandas as pd
    return pd.read_csv(p).to_dict("records")


@router.get("/record/tail/revisions")
def get_tail_revisions() -> list[dict]:
    r = record.edge_revisions()
    r["date"] = r["date"].dt.strftime("%Y-%m-%d")
    return r.to_dict("records")
