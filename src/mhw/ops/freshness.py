"""Data-freshness checker — is every layer the board serves as current as its upstream source?

Reads ``config/freshness.yml`` (one entry per layer: an UPSTREAM probe, a BOARD probe, how to
compare them, and what to do when behind), runs the probes, classifies each layer and writes
``data/derived/ops/freshness.json`` (served at ``/v1/freshness``) plus a Markdown summary.

Statuses
    CURRENT      board >= upstream (within ``max_lag_days`` for daily/monthly series)
    BEHIND       upstream has something newer than the board serves
    UNREACHABLE  the upstream probe failed (network/format) — not evidence of staleness
    UNKNOWN      the board probe failed (artifact missing, API down)
    SKIPPED      a local-file board probe that only makes sense on the other host (``only_on``)

This is the reminder mechanism for sources that publish on no fixed date (AKFIN Economic SAFE,
AFSC coldpool package, CEFI MOM6 releases, NCEI CTD accessions): a weekly cron runs it on the VM
and the Mac (plus once after every deployment); a BEHIND line is the cue to run the layer's
``action``. The companion calendar is ``docs/operations/maintenance_calendar.md``.

The report is a dated SNAPSHOT, not a live probe: ``checked_at_utc`` says when it was taken and
``schedule`` / ``next_scheduled_utc`` (from the ``schedule:`` block of the registry) say when the
next one is due, so a reader can tell a stale snapshot from a stale layer (auditor finding,
2026-12-03: the daily 15:00–15:30 UTC jobs had moved AO on while the Thursday snapshot still showed
the previous day).

CLI: mhw-freshness-check [--board-url https://marine.iastate.ai/api] [--only id,id] [--out DIR]
                         [--no-network-upstream] [--json]
Pure helpers (classify, parse_* ) are network-free and unit-tested; probes live behind ``PROBES``.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CONFIG = PROJECT_ROOT / "config" / "freshness.yml"
OUT_DIR = PROJECT_ROOT / "data" / "derived" / "ops"
DEFAULT_BOARD = "https://marine.iastate.ai/api"
UA = {"User-Agent": "marine.iastate.ai freshness-check (contact: rsingh@iastate.edu)"}
TIMEOUT = 60


# ---------------------------------------------------------------------------
# Pure helpers (no network)
# ---------------------------------------------------------------------------
def classify(kind: str, compare: str, board: Any, upstream: Any, max_lag_days: int = 0,
             today: dt.date | None = None) -> str:
    """CURRENT / BEHIND from comparable board and upstream values (None → UNKNOWN/UNREACHABLE)."""
    if upstream is None:
        return "UNREACHABLE"
    if board is None:
        return "UNKNOWN"
    if compare == "date":
        b, u = _to_date(board), _to_date(upstream)
        if b is None or u is None:
            return "UNKNOWN" if b is None else "UNREACHABLE"
        return "CURRENT" if (u - b).days <= max_lag_days else "BEHIND"
    if compare == "month":
        b, u = _to_month(board), _to_month(upstream)
        return "CURRENT" if b >= u else "BEHIND"
    if compare == "year":
        return "CURRENT" if int(board) >= int(upstream) else "BEHIND"
    if compare == "release":
        return "CURRENT" if str(board) == str(upstream) else "BEHIND"
    raise ValueError(f"unknown compare {compare!r}")


def _to_date(v: Any) -> dt.date | None:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v)[:10]
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def _to_month(v: Any) -> str:
    return str(v)[:7]


def get_field(payload: Any, spec: str) -> Any:
    """Tiny path language for board probes: ``a.b``, ``records[-1].date``, ``max(records.year)``,
    ``max(reports.year_span)`` (year_span "2003-2025" → 2025)."""
    m = re.fullmatch(r"max\((\w+)\.(\w+)\)", spec)
    if m:
        vals = [r.get(m.group(2)) for r in payload[m.group(1)]]
        vals = [_span_end(v) for v in vals if v is not None]
        return max(vals) if vals else None
    cur = payload
    for part in spec.split("."):
        im = re.fullmatch(r"(\w+)\[(-?\d+)\]", part)
        if im:
            cur = cur[im.group(1)][int(im.group(2))]
        else:
            cur = cur[part]
    return cur


def _span_end(v: Any) -> Any:
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{4}", v):
        return int(v[5:])
    return v


def parse_ncei_latest(listing_html: str) -> str | None:
    """Newest OISST day in an NCEI month-directory listing (final or preliminary)."""
    days = re.findall(r"oisst-avhrr-v02r01\.(\d{8})(?:_preliminary)?\.nc", listing_html)
    if not days:
        return None
    d = max(days)
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def parse_cpc_ao_last(csv_text: str) -> str | None:
    """Last ``year,month,day,value`` row of CPC's daily AO CSV."""
    last = None
    for line in csv_text.splitlines():
        m = re.match(r"\s*(\d{4}),\s*(\d{1,2}),\s*(\d{1,2}),", line)
        if m:
            last = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return last


def parse_psl_pdo_last(csv_text: str) -> str | None:
    """Last PDO month whose value is not the −9999 sentinel."""
    last = None
    for line in csv_text.splitlines():
        m = re.match(r"\s*(\d{4}-\d{2}-\d{2}),\s*(-?\d+(?:\.\d+)?)", line)
        if m and float(m.group(2)) > -999:
            last = m.group(1)
    return last


def parse_psl_forecast_init(html: str) -> str | None:
    """'Forecast initial time November 2026' → '2026-11'."""
    m = re.search(r"Forecast initial time\s+([A-Z][a-z]+)\s+(\d{4})", html)
    if not m:
        return None
    month = dt.datetime.strptime(m.group(1)[:3], "%b").month
    return f"{m.group(2)}-{month:02d}"


def latest_init_month(times: Any) -> str:
    """'YYYY-MM' of the newest value of a forecast file's ``start_time`` coordinate.

    Accepts datetimes, cftime objects or numpy datetime64 — anything with ``year``/``month`` or
    parseable by ``str()[:7]``. PSL's NMME file carries every initialization since 2021-01, so the
    newest one is the current initialization."""
    best = None
    for t in times:
        ym = f"{t.year}-{t.month:02d}" if hasattr(t, "year") and hasattr(t, "month") else str(t)[:7]
        if best is None or ym > best:
            best = ym
    if best is None:
        raise RuntimeError("empty start_time coordinate")
    return best


_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}


def next_scheduled_run(now: dt.datetime, weekday: str, hhmm: str, tz: str = "UTC") -> str:
    """ISO-8601 UTC instant of the next weekly run (``weekday`` name, ``HH:MM`` in zone ``tz``)
    strictly after ``now`` (aware or UTC-naive)."""
    from zoneinfo import ZoneInfo
    zone = ZoneInfo(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    local = now.astimezone(zone)
    hh, mm = (int(x) for x in hhmm.split(":"))
    target_wd = _WEEKDAYS[weekday.strip().lower()]
    cand = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    cand += dt.timedelta(days=(target_wd - cand.weekday()) % 7)
    if cand <= local:
        cand += dt.timedelta(days=7)
    return cand.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_akfin_item_value(html: str, item: str) -> str | None:
    """Value of a hidden Apex page item, e.g. P2001_MAXRPTYR."""
    m = re.search(rf'id="{re.escape(item)}"[^>]*\svalue="([^"]*)"', html) or \
        re.search(rf'name="{re.escape(item)}"[^>]*\svalue="([^"]*)"', html)
    return m.group(1) if m else None


def parse_akfin_select_max_year(html: str, item: str) -> str | None:
    """Largest 4-digit option of an Apex select item (e.g. P950_MAX_YEAR) in the page HTML."""
    m = re.search(rf'<select[^>]*id="{re.escape(item)}"[^>]*>(.*?)</select>', html, re.S)
    if not m:
        return None
    years = re.findall(r'value="(\d{4})"', m.group(1))
    return max(years) if years else None


def parse_cefi_latest_release(index_json: Any) -> str | None:
    """Newest rNNNNNNNN among the regrid monthly hindcast entries of the CEFI data index."""
    text = json.dumps(index_json)
    rels = set(re.findall(r"/monthly/regrid/(r\d{8})/", text)) or set(re.findall(r"\b(r\d{8})\b", text))
    return max(rels) if rels else None


def parse_ncei_accession_latest_year(version_listing_html: str, year_listing_html: str) -> dict:
    vers = re.findall(r'href="(\d+\.\d+)/"', version_listing_html)
    years = re.findall(r'href="(\d{4})/"', year_listing_html)
    return {"version": max(vers, key=lambda v: [int(x) for x in v.split(".")]) if vers else None,
            "year": max(years) if years else None}


# ---------------------------------------------------------------------------
# Network probes (each returns a comparable value or raises)
# ---------------------------------------------------------------------------
def _get(url: str, timeout: int = TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _get_text(url: str) -> str:
    return _get(url).decode("utf-8", "replace")


def probe_ncei_listing(cfg: dict) -> str:
    base = "https://www.ncei.noaa.gov/data/sea-surface-temperature-optimum-interpolation/v2.1/access/avhrr"
    today = dt.date.today()
    for back in (0, 1):
        ym = (today.replace(day=1) - dt.timedelta(days=back * 28)).strftime("%Y%m")
        try:
            v = parse_ncei_latest(_get_text(f"{base}/{ym}/"))
        except urllib.error.HTTPError as e:  # month directory not created yet
            if e.code == 404:
                continue
            raise
        if v:
            return v
    raise RuntimeError("no OISST days found in the last two month directories")


def probe_csv_last_date(cfg: dict) -> str:
    text = _get_text(cfg["url"])
    return parse_cpc_ao_last(text) if cfg.get("fmt") == "cpc_ao" else None


def probe_psl_pdo(cfg: dict) -> str:
    return parse_psl_pdo_last(_get_text(cfg["url"]))


def probe_psl_forecast_file(cfg: dict) -> str:
    """Newest initialization month in the product file the cron fetches, read from the file's own
    ``start_time`` coordinate over an HTTP byte-range (netCDF-C ``#mode=bytes``; ~6 s, no download).

    NOT the HTTP ``Last-Modified`` header: PSL rewrites ``NMME_prob90_latest.nc`` daily (observed
    00:04 and 19:04 UTC on 2026-12-03 with ``start_time`` still ending 2026-11-01), so the header
    month is not the initialization month — the first version of this probe reported a December
    initialization that did not exist (auditor finding, 2026-12-03). The PSL page's 'Forecast
    initial time' is filled by script and is only a fallback when no ``file`` is configured."""
    if cfg.get("file"):
        import netCDF4
        ds = netCDF4.Dataset(cfg["file"] + "#mode=bytes")
        try:
            v = ds.variables[cfg.get("time_var", "start_time")]
            return latest_init_month(netCDF4.num2date(v[:], v.units))
        finally:
            ds.close()
    return parse_psl_forecast_init(_get_text(cfg["url"]))


def probe_afsc_rda(cfg: dict) -> int:
    import pyreadr  # optional dependency; only needed for this probe
    import tempfile
    raw = _get(cfg["url"])
    with tempfile.NamedTemporaryFile(suffix=".rda", delete=False) as f:
        f.write(raw)
        path = f.name
    df = next(iter(pyreadr.read_r(path).values()))
    return int(df[cfg.get("year_col", "YEAR")].max())


def probe_foss_landings(cfg: dict) -> int:
    url = ("https://apps-st.fisheries.noaa.gov/ods/foss/landings/?q=%7B%22state_name%22%3A%22ALASKA%22%2C"
           "%22collection%22%3A%22Commercial%22%2C%22%24orderby%22%3A%7B%22year%22%3A%22desc%22%7D%7D&limit=1")
    d = json.loads(_get(url))
    return int(d["items"][0]["year"])


def probe_akfin_menu(cfg: dict) -> int:
    v = parse_akfin_item_value(_get_text(cfg["url"]), cfg["field"])
    if v is None:
        raise RuntimeError(f"{cfg['field']} not found on the AKFIN menu page")
    return int(v)


def probe_akfin_page_maxyear(cfg: dict) -> int:
    v = parse_akfin_select_max_year(_get_text(cfg["url"]), cfg["item"])
    if v is None:
        raise RuntimeError(f"{cfg['item']} select not found on the AKFIN page")
    return int(v)


def probe_cefi_index(cfg: dict) -> str:
    return parse_cefi_latest_release(json.loads(_get(cfg["url"])))


def probe_github_release(cfg: dict) -> str:
    d = json.loads(_get(f"https://api.github.com/repos/{cfg['repo']}/releases/latest"))
    return d["tag_name"]


def probe_opendap_time(cfg: dict) -> str:
    import xarray as xr
    ds = xr.open_dataset(cfg["url"], decode_times=True, drop_variables=list(cfg.get("drop_vars", [])))
    t = ds[cfg.get("time_var", "time")].values[-1]
    return str(t)[:10]


def probe_ncei_accession(cfg: dict) -> int:
    vlist = _get_text(cfg["url"])
    info = parse_ncei_accession_latest_year(vlist, "")
    ylist = _get_text(f"{cfg['url'].rstrip('/')}/{info['version']}/{cfg['subdir'].strip('/')}/")
    years = [int(y) for y in re.findall(r'href="(\d{4})/"', ylist) if int(y) not in set(cfg.get("exclude_years", []))]
    if not years:
        raise RuntimeError("no year directories found")
    return max(years)


PROBES: dict[str, Callable[[dict], Any]] = {
    "ncei_listing": probe_ncei_listing, "csv_last_date": probe_csv_last_date, "psl_pdo": probe_psl_pdo,
    "psl_forecast_file": probe_psl_forecast_file, "psl_forecast_page": probe_psl_forecast_file,  # old name kept
    "afsc_rda": probe_afsc_rda, "foss_landings": probe_foss_landings,
    "akfin_menu": probe_akfin_menu, "akfin_page_maxyear": probe_akfin_page_maxyear, "cefi_index": probe_cefi_index,
    "github_release": probe_github_release, "opendap_time": probe_opendap_time, "ncei_accession": probe_ncei_accession,
}


# ---------------------------------------------------------------------------
# Board-side probes
# ---------------------------------------------------------------------------
def probe_board(cfg: dict, board_url: str) -> Any:
    t = cfg["type"]
    if t == "constant":
        return cfg["value"]
    if t == "api":
        payload = json.loads(_get(board_url.rstrip("/") + cfg["path"]))
        v = get_field(payload, cfg["field"])
        if cfg.get("regex"):
            m = re.search(cfg["regex"], str(v))
            v = m.group(1) if m else None
        if cfg.get("as_year_end") and v is not None:
            v = f"{int(v)}-12-31"
        return v
    if t == "parquet":
        import pandas as pd
        p = PROJECT_ROOT / cfg["path"]
        if not p.exists():
            raise FileNotFoundError(p)
        col = pd.read_parquet(p, columns=[cfg["column"]])[cfg["column"]].dropna()
        v = col.max()
        if cfg.get("as") == "month":
            return str(pd.Timestamp(v))[:7]
        return int(v) if str(v).isdigit() else str(v)[:10]
    raise ValueError(f"unknown board probe {t!r}")


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def load_config(path: Path = CONFIG) -> dict:
    return yaml.safe_load(path.read_text())


def load_layers(path: Path = CONFIG) -> list[dict]:
    return load_config(path)["layers"]


def schedule_fields(schedule_cfg: dict | None, host: str, now: dt.datetime) -> dict:
    """``schedule`` (verbatim registry entry for this host) + ``next_scheduled_utc`` for the report."""
    sch = (schedule_cfg or {}).get(host)
    if not sch:
        return {"schedule": None, "next_scheduled_utc": None}
    try:
        nxt = next_scheduled_run(now, sch["weekday"], sch["time"], sch.get("tz", "UTC"))
    except Exception as e:  # noqa: BLE001 — a malformed schedule must not sink the report
        nxt = f"unparseable schedule: {type(e).__name__}: {e}"[:120]
    return {"schedule": sch, "next_scheduled_utc": nxt}


def detect_host() -> str:
    """'vm' when running where production data lives, else 'mac' (the producer workstation)."""
    return "vm" if Path("/opt/iastate-ai/projects/mhw").exists() or Path("/app/data").exists() else "mac"


def check_layer(layer: dict, board_url: str, network_upstream: bool = True, host: str | None = None) -> dict:
    res = {"id": layer["id"], "label": layer["label"], "kind": layer["kind"], "compare": layer["compare"],
           "season": layer.get("season", ""), "action": layer.get("action", "")}
    only_on = layer["board"].get("only_on")
    if only_on and only_on != (host or detect_host()):
        # a local-file probe that is only meaningful on the production host (no API for it)
        res.update(board=None, upstream=None, status="SKIPPED", board_error=f"checked on the {only_on} host only")
        return res
    try:
        res["board"] = probe_board(layer["board"], board_url)
    except Exception as e:  # noqa: BLE001 — recorded, classified UNKNOWN
        res["board"], res["board_error"] = None, f"{type(e).__name__}: {e}"[:200]
    up = layer["upstream"]
    try:
        res["upstream"] = PROBES[up["type"]](up) if network_upstream else None
    except Exception as e:  # noqa: BLE001 — recorded, classified UNREACHABLE
        res["upstream"], res["upstream_error"] = None, f"{type(e).__name__}: {e}"[:200]
    res["status"] = classify(layer["kind"], layer["compare"], res["board"], res["upstream"],
                             int(layer.get("max_lag_days", 0)))
    return res


def to_markdown(report: dict) -> str:
    sch = report.get("schedule") or {}
    lines = [f"# Data freshness — {report['checked_at_utc']}", "",
             f"Board: {report['board_url']}  ·  CURRENT {report['counts'].get('CURRENT', 0)} · "
             f"BEHIND {report['counts'].get('BEHIND', 0)} · UNREACHABLE {report['counts'].get('UNREACHABLE', 0)} · "
             f"UNKNOWN {report['counts'].get('UNKNOWN', 0)}", "",
             f"Snapshot taken {report['checked_at_utc']} on host '{report.get('host')}'; schedule: "
             f"{sch.get('cron', '?')} ({sch.get('weekday', '?')} {sch.get('time', '?')} {sch.get('tz', 'UTC')}; "
             f"{sch.get('note', '')}); next scheduled run {report.get('next_scheduled_utc')}.", "",
             "| status | layer | board has | upstream has | kind | action when behind |", "|---|---|---|---|---|---|"]
    order = {"BEHIND": 0, "UNKNOWN": 1, "UNREACHABLE": 2, "CURRENT": 3, "SKIPPED": 4}
    for r in sorted(report["layers"], key=lambda r: (order[r["status"]], r["id"])):
        note = r.get("upstream_error") or r.get("board_error") or ""
        lines.append(f"| **{r['status']}** | {r['label']} | {r['board']} | {r['upstream'] if r['upstream'] is not None else note[:60]} "
                     f"| {r['kind']} | {r['action'] if r['status'] == 'BEHIND' else ''} |")
    return "\n".join(lines) + "\n"


def run(board_url: str = DEFAULT_BOARD, only: list[str] | None = None, out_dir: Path = OUT_DIR,
        network_upstream: bool = True) -> dict:
    cfg = load_config()
    layers = [ly for ly in cfg["layers"] if not only or ly["id"] in only]
    host = detect_host()
    results = [check_layer(ly, board_url, network_upstream, host) for ly in layers]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    now = dt.datetime.now(dt.timezone.utc)
    report = {"checked_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "board_url": board_url, "host": host,
              **schedule_fields(cfg.get("schedule"), host, now),
              "counts": counts, "layers": results}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "freshness.json").write_text(json.dumps(report, indent=1, default=str))
    (out_dir / "freshness.md").write_text(to_markdown(report))
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Check every board data layer against its upstream source.")
    p.add_argument("--board-url", default=DEFAULT_BOARD, help="Board API base (…/api); use http://localhost:8000 inside the container")
    p.add_argument("--only", default="", help="comma-separated layer ids")
    p.add_argument("--out", default=str(OUT_DIR))
    p.add_argument("--no-network-upstream", action="store_true", help="board probes only (upstream → UNREACHABLE)")
    p.add_argument("--json", action="store_true", help="print the JSON report instead of the table")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    rep = run(a.board_url, [s for s in a.only.split(",") if s], Path(a.out), not a.no_network_upstream)
    sys.stdout.write(json.dumps(rep, indent=1, default=str) if a.json else to_markdown(rep))
    return 1 if rep["counts"].get("BEHIND") else 0


if __name__ == "__main__":
    sys.exit(main())
