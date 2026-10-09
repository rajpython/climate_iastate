"""Ice eligibility truth table (D1 policy, ice-gap rebuild 2026-10-09) -- ONE definition for baseline and detection.

Pure, IO-free. The policy tables (which cells/dates are unknown, which cells may use the all-year history exemption)
are supplied by :mod:`mhw.d1_policy`; this module only classifies.

Observed concentration first
----------------------------
A finite OISST ice value is an observation. Its range ([0, 1]) and 0.01 quantization are validated (fail closed), the
integer percentage is recovered with ``rint(100 * ice)``, and the cell is MASKED iff that percentage is > 15. Exactly
15 % stays eligible in both native float32 forms (0.15000000596 and 0.14999999106). No SST test is applied: observed
ice is kept even where SST > 2 degC (that combination is only flagged).

Blank (no stored value), in order
---------------------------------
1. in a bound cell run (``unknown_cell_runs``) or a bound regional interval  -> unknown (ineligible);
2. on a global outage date -> unknown, unless the cell is in the frozen all-year history exemption map
   -> ``inferred_open_history`` (eligible);
3. otherwise -> ``inferred_open_ordinary`` (eligible): the retained ordinary-blank inference. A NOAA no-value marker is
   never relabelled an observed zero.

Codes (``ICE_CLASS``, exclusive per cell-day) and orthogonal ``FLAG`` bits are part of the shipped data contract.
"""
from __future__ import annotations

import numpy as np

OBS_MASK_PCT = 15          # masked iff integer percent > 15
QUANT_TOL = 1e-3           # percent units: |100*ice - rint(100*ice)| tolerance for the 0.01 grid
WARM_CONFLICT_SST = 2.0    # flag only: observed ice > 15 % with SST > 2 degC

# exclusive ice state per cell-day
ICE_CLASS = {
    "observed_masked": 1,          # finite, pct > 15
    "observed_low": 2,             # finite, pct <= 15 (eligible)
    "unknown_run_or_regional": 3,  # blank inside a bound cell run or regional interval
    "unknown_outage": 4,           # blank on a global outage date, not history-exempt
    "inferred_open_history": 5,    # blank on a global outage date, cell in the exemption map (eligible)
    "inferred_open_ordinary": 6,   # any other blank (eligible)
}
# orthogonal facts (uint8 bits), kept even when an earlier exclusive reason wins
FLAG = {
    "in_cell_run": 1,              # date inside a bound cell run for this cell (blank or not)
    "in_regional_interval": 2,     # date inside a bound regional interval for this cell
    "global_outage_date": 4,
    "history_exempt_cell": 8,      # cell is in the frozen exemption map
    "warm_ice_conflict": 16,       # observed pct > 15 and SST > 2 degC
    "observed_le15_conflict": 32,  # listed in observed_conflicts.csv (finite <= 15 % with external ice)
    "sst_missing": 64,
}
# exclusive coverage reason per retained cell-day (D1 section 5 order; 0 = absent input is day-level)
REASON = {
    "absent_input": 0,
    "missing_sst": 1,
    "observed_masked_ice": 2,
    "unknown_ice": 3,
    "missing_threshold": 4,
    "observed_low_scorable": 5,
    "history_open_scorable": 6,
    "ordinary_open_scorable": 7,
}


class IceCertificationError(ValueError):
    """A finite ice value or a policy input cannot be certified (fail closed)."""


def observed_percent(ice: np.ndarray) -> np.ndarray:
    """Integer percent of observed ice values (-1 where blank).

    Only a decoded NaN is the permitted blank marker. +/-inf, values outside [0, 1] (no tolerance: the native
    maximum is exactly 1.0) and values off the 0.01 grid fail closed. The quantization tolerance (1e-3 percent) is
    far below the 0.01 grid step and far above float32 representation error (~1e-6 percent), so both float32 forms
    of 15 % map to 15.
    """
    ice = np.asarray(ice)
    if np.isinf(ice).any():
        raise IceCertificationError(f"ice contains {int(np.isinf(ice).sum())} infinite value(s); only NaN may be blank")
    finite = ~np.isnan(ice)
    v = ice[finite].astype(np.float64)
    if v.size:
        if (v < 0.0).any() or (v > 1.0).any():
            raise IceCertificationError(f"ice out of [0, 1]: min {v.min()!r} max {v.max()!r}")
        p = v * 100.0
        off = np.abs(p - np.rint(p))
        if (off > QUANT_TOL).any():
            raise IceCertificationError(f"ice off the 0.01 grid: max |100*ice - rint| = {off.max():.6f}")
    out = np.full(ice.shape, -1, dtype=np.int16)
    out[finite] = np.rint(v * 100.0).astype(np.int16)
    return out


def classify(
    sst: np.ndarray,
    ice: np.ndarray,
    *,
    in_cell_run: np.ndarray,
    in_regional: np.ndarray,
    outage_day: np.ndarray,
    exempt_cell: np.ndarray,
    obs_le15_conflict: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Classify a (T, lat, lon) block.

    in_cell_run, in_regional : (T, lat, lon) bool  -- policy membership of each cell-date
    outage_day               : (T,) bool            -- global outage dates
    exempt_cell              : (lat, lon) bool      -- frozen all-year history exemption map
    Returns (ice_ok bool, ice_class int8, flags uint8), all (T, lat, lon).
    """
    if np.isinf(np.asarray(sst)).any():
        raise IceCertificationError("SST contains infinite value(s); only NaN may be missing")
    pct = observed_percent(ice)
    finite = pct >= 0
    blank = ~finite
    T = ice.shape[0]
    out_b = np.broadcast_to(np.asarray(outage_day, bool).reshape(T, 1, 1), ice.shape)
    ex_b = np.broadcast_to(np.asarray(exempt_cell, bool)[None], ice.shape)
    unk_cr = blank & (in_cell_run | in_regional)
    blank_out = blank & out_b & ~unk_cr
    hist = blank_out & ex_b
    unk_out = blank_out & ~ex_b
    ordinary = blank & ~out_b & ~unk_cr

    cls = np.zeros(ice.shape, dtype=np.int8)
    cls[finite & (pct > OBS_MASK_PCT)] = ICE_CLASS["observed_masked"]
    cls[finite & (pct <= OBS_MASK_PCT)] = ICE_CLASS["observed_low"]
    cls[unk_cr] = ICE_CLASS["unknown_run_or_regional"]
    cls[unk_out] = ICE_CLASS["unknown_outage"]
    cls[hist] = ICE_CLASS["inferred_open_history"]
    cls[ordinary] = ICE_CLASS["inferred_open_ordinary"]
    if (cls == 0).any():
        raise IceCertificationError("truth table left a cell-day unclassified")
    ice_ok = np.isin(cls, (ICE_CLASS["observed_low"], ICE_CLASS["inferred_open_history"],
                           ICE_CLASS["inferred_open_ordinary"]))

    flags = np.zeros(ice.shape, dtype=np.uint8)
    flags |= np.where(in_cell_run, FLAG["in_cell_run"], 0).astype(np.uint8)
    flags |= np.where(in_regional, FLAG["in_regional_interval"], 0).astype(np.uint8)
    flags |= np.where(out_b, FLAG["global_outage_date"], 0).astype(np.uint8)
    flags |= np.where(ex_b, FLAG["history_exempt_cell"], 0).astype(np.uint8)
    sst_a = np.asarray(sst)
    warm = finite & (pct > OBS_MASK_PCT) & np.isfinite(sst_a) & (np.where(np.isfinite(sst_a), sst_a, -99.0) > WARM_CONFLICT_SST)
    flags |= np.where(warm, FLAG["warm_ice_conflict"], 0).astype(np.uint8)
    if obs_le15_conflict is not None:
        flags |= np.where(obs_le15_conflict, FLAG["observed_le15_conflict"], 0).astype(np.uint8)
    flags |= np.where(~np.isfinite(sst), FLAG["sst_missing"], 0).astype(np.uint8)
    return ice_ok, cls, flags


def coverage_reason(sst: np.ndarray, ice_class: np.ndarray, theta_finite: np.ndarray) -> np.ndarray:
    """Exclusive coverage reason (codes 1..7) per cell-day, D1 section 5 order. Day-level absence (0) is applied
    by the aggregator. ``theta_finite`` is (T, lat, lon) bool (supported finite threshold for the day's doy)."""
    r = np.zeros(ice_class.shape, dtype=np.int8)
    ok = np.isfinite(sst)
    r[~ok] = REASON["missing_sst"]
    rest = ok
    m = rest & (ice_class == ICE_CLASS["observed_masked"]); r[m] = REASON["observed_masked_ice"]; rest = rest & ~m
    m = rest & np.isin(ice_class, (ICE_CLASS["unknown_run_or_regional"], ICE_CLASS["unknown_outage"]))
    r[m] = REASON["unknown_ice"]; rest = rest & ~m
    m = rest & ~theta_finite; r[m] = REASON["missing_threshold"]; rest = rest & ~m
    r[rest & (ice_class == ICE_CLASS["observed_low"])] = REASON["observed_low_scorable"]
    r[rest & (ice_class == ICE_CLASS["inferred_open_history"])] = REASON["history_open_scorable"]
    r[rest & (ice_class == ICE_CLASS["inferred_open_ordinary"])] = REASON["ordinary_open_scorable"]
    if (r == 0).any():
        raise IceCertificationError("coverage reason left a cell-day unassigned")
    return r


def event_observability(A: np.ndarray, V: np.ndarray) -> np.ndarray:
    """Per cell-day uint8 event flags over the FULL series (events = maximal runs of A == 1):
       1  joined unscorable day (A = 1, V = 0)
       2  event start whose predecessor day is unscorable (V[s-1] = 0)   [set on every day of that event]
       4  event touches the record start (left-censored)                  [every day of that event]
       8  event touches the record end (right-censored)                   [every day of that event]
       16 event contains >= 1 joined unscorable day                       [every day of that event]
    """
    A = np.asarray(A).astype(bool); V = np.asarray(V).astype(bool)
    T = A.shape[0]
    f = np.zeros(A.shape, dtype=np.uint8)
    f[A & ~V] |= 1
    d = np.diff(np.concatenate([np.zeros((1,) + A.shape[1:], np.int8), A.astype(np.int8),
                                np.zeros((1,) + A.shape[1:], np.int8)]), axis=0)
    starts = np.argwhere(d == 1); ends = np.argwhere(d == -1)
    # pair starts/ends per cell (argwhere orders by time first; regroup by cell)
    order_s = np.lexsort((starts[:, 0], starts[:, 2], starts[:, 1]))
    order_e = np.lexsort((ends[:, 0], ends[:, 2], ends[:, 1]))
    for (s, i, j), (e1, _, _) in zip(starts[order_s], ends[order_e]):
        e = e1 - 1
        bits = 0
        if s > 0 and not V[s - 1, i, j]:
            bits |= 2
        if s == 0:
            bits |= 4
        if e == T - 1:
            bits |= 8
        if (~V[s:e + 1, i, j]).any():
            bits |= 16
        if bits:
            f[s:e + 1, i, j] |= bits
    return f
