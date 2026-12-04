"""Caller-side pre-flight: turn raw MCP rows into series you can trust.

Static Charts is Path B — the caller fetches the data and the engine only draws
it. That split is deliberate, but it means the engine cannot see the two mistakes
that most reliably produce a wrong chart:

* **A period label that does not match.** The InSync MCP returns a restated
  quarter as ``R-1Q25``. Key a lookup on the raw string and it silently fails to
  match ``1Q25``, so a quarter that exists becomes a hole in the chart. The engine
  receives a clean period list and a ``None``, and has no way to tell that apart
  from data that is genuinely absent — it will faithfully mark ``n/a``, raise a
  coverage finding, and disclose a gap the caller invented.
* **Quarters that do not add up.** Four quarters summing to half the
  reported year is a 50% discrepancy. The engine has never seen the
  annual figure and cannot check it.

Both are easy to make. Use these helpers rather than
re-implementing them per caller:

    from insync_charts.preflight import normalise_rows, reconcile

    rows = normalise_rows(mcp_rows)                 # strips R-, keeps CY-
    values = [rows.get((tid, code, q)) for q in quarters]
    reconcile(values, reported_annual=annual_from_saved_reply, label="revenue")

`reconcile` raises only when an additive flow line's complete fiscal year does
not add up: such a series must not reach a chart, because once it is drawn every
disclosure the engine prints will describe the caller's error as though it were a
property of the data. Missing data never stops a chart: a year with no reported
annual figure (part-complete) or a missing quarter returns None and adds a
footnote line (to ``notes`` and as a PreflightWarning); chart the gap as n/a.
EPS, margins, multiples, per-share and KPI lines do not add up across quarters
and are not reconciled. `expect_rows` warns on a short fetch the same way.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

Number = Optional[float]


class PreflightError(AssertionError):
    pass


class PreflightWarning(UserWarning):
    """A gap the chart shows as n/a with a footnote; never a reason to stop."""


import re as _re
import warnings as _warnings

_FLOW = _re.compile(r"revenue|sales|ebitda|\bebit\b|operating (income|profit)|net (income|profit|earnings)"
                    r"|\bfcf\b|free cash flow|\bocf\b|operating cash flow|cash from operations"
                    r"|\bcapex\b|capital expenditure", _re.I)
_NOT_FLOW = _re.compile(r"margin|\beps\b|per share|/ ?share|multiple|ratio|\byield\b|growth|%|\bx\b"
                        r"|ev ?/|p ?/ ?e\b|\bavg\b|average|\bkpi\b|per unit|per day|\barpu\b", _re.I)


def is_additive_flow(label: str) -> bool:
    """True for revenue, EBITDA, operating income, net income, FCF, OCF and capex lines."""
    s = str(label or "")
    return bool(_FLOW.search(s)) and not _NOT_FLOW.search(s)


def _gap_note(msg: str, notes: Optional[List[str]]) -> None:
    if notes is not None:
        notes.append(msg)
    _warnings.warn(msg, PreflightWarning, stacklevel=3)


def normalise_period(label: str) -> str:
    s = str(label).strip()
    return s[2:] if s.startswith("R-") else s


def is_restated(label: str) -> bool:
    return str(label).strip().startswith("R-")


def normalise_rows(rows: Iterable[Dict[str, Any]],
                   period_key: str = "FISCALPERIOD",
                   ticker_key: str = "TICKER_ID",
                   code_key: str = "LTCODE",
                   value_key: str = "VALUE") -> Dict[Tuple[Any, Any, str], Any]:
    out: Dict[Tuple[Any, Any, str], Any] = {}
    for r in rows:
        key = (r.get(ticker_key), r.get(code_key),
               normalise_period(r.get(period_key, "")))
        out[key] = r.get(value_key)
    return out


def restated_periods(rows: Iterable[Dict[str, Any]],
                     period_key: str = "FISCALPERIOD") -> List[str]:
    seen, out = set(), []
    for r in rows:
        lbl = r.get(period_key, "")
        if is_restated(lbl):
            clean = normalise_period(lbl)
            if clean not in seen:
                seen.add(clean)
                out.append(clean)
    return out


def reconcile(quarters: Sequence[Number], reported_annual: Number,
              tol: float = 0.005, label: str = "series",
              periods: Optional[Sequence[str]] = None,
              additive: Optional[bool] = None,
              notes: Optional[List[str]] = None) -> Optional[float]:
    """Check that a COMPLETE fiscal year's quarters sum to its reported annual figure.

    Applies to additive flow lines only (``additive`` defaults to
    ``is_additive_flow(label)``): EPS, margins, multiples, per-share and KPI lines
    return None unchecked. A missing annual figure (part-complete year) or a
    missing quarter returns None with a footnote line in ``notes``: chart the
    gap as n/a. Raises PreflightError only when a complete year does not add up.
    """
    if additive is None:
        additive = is_additive_flow(label)
    if not additive:
        return None

    if reported_annual in (None, 0):
        _gap_note(f"{label}: no reported annual figure (the year is not complete), so "
                  "these quarters are not reconciled to a full year.", notes)
        return None

    holes = [i for i, v in enumerate(quarters) if v is None]
    if holes:
        where = ", ".join(str(periods[i]) if periods and i < len(periods) else f"#{i}"
                          for i in holes)
        _gap_note(f"{label}: {where} not available, shown as n/a; the year could not "
                  "be reconciled.", notes)
        return None

    got = float(sum(quarters))
    gap = abs(got - reported_annual) / abs(reported_annual)
    if gap > tol:
        raise PreflightError(
            f"{label}: quarters sum to {got:,.6g} but the reported year is "
            f"{reported_annual:,.6g} — a {gap:.1%} gap. Do not chart this.")
    return got


def expect_rows(rows: Sequence[Any], expected: int, label: str = "fetch",
                notes: Optional[List[str]] = None) -> int:
    """Warn (never stop) when a fetch returns a different row count; returns the
    shortfall (0 when the count matches). First rule out an R- label or a dropped
    period at source; whatever is still missing is charted as n/a with this note."""
    if len(rows) != expected:
        _gap_note(f"{label}: got {len(rows)} rows, expected {expected}; the missing "
                  "periods are shown as n/a.", notes)
    return expected - len(rows)


__all__ = ["normalise_period", "is_restated", "normalise_rows",
           "restated_periods", "reconcile", "expect_rows", "is_additive_flow",
           "PreflightError", "PreflightWarning"]
