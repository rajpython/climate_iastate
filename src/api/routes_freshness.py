"""Operations: data-freshness report.

    GET /v1/freshness   the last run of ``mhw-freshness-check`` (config/freshness.yml), verbatim —
                        per layer: what the board serves, what the upstream source has, status.

Lets anyone (including an outside auditor) see when each layer was last compared with its source
and what the comparison found. 503 until the checker has run once on this host.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException

ROOT = Path(__file__).parents[2]
REPORT = ROOT / "data" / "derived" / "ops" / "freshness.json"

router = APIRouter()


@router.get("/freshness")
def get_freshness() -> dict:
    """Latest freshness report (see config/freshness.yml for the layer registry)."""
    if not REPORT.exists():
        raise HTTPException(status_code=503, detail="Freshness report not produced yet. Run: mhw-freshness-check")
    return json.loads(REPORT.read_text())
