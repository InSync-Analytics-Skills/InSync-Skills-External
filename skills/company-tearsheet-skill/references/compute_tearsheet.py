#!/usr/bin/env python3
"""
compute_tearsheet.py — deterministic math layer for company-tearsheet-skill.
SKILL VERSION: 8.1.25 (must match SKILL.md frontmatter and README.md).

The LLM's ONLY data job is to list the saved MCP replies (JSON or TOON, exactly as
returned) in raw_data.json "replies" (SKILL.md 12.1); _from_replies reads them.
This script computes and formats EVERY derived number: YoY growth, gross
margin and bps deltas, vs-estimate deltas, market cap, PEG, 5Y valuation
averages, and 52W positioning. The LLM must not perform or override any
arithmetic — it merges this script's output with prose sections only.

Usage:
    python compute_tearsheet.py raw_data.json computed.json

raw_data.json schema. "replies" {block: [saved reply files]} fills the blocks below (see
REPLY_BLOCKS); the row shapes are what _from_replies produces:
{
  "meta": {
    "ticker": "ACME", "company_name": "Acme Corp",
    "latest_fiscal_quarter": "1Q26", "prior_year_quarter": "1Q25",
    "prepared_date": "July 15, 2026",
    "next_earnings": {"date": "Aug 5, 2026", "period": "2Q FY2026"},
    "next_quarter": "2Q26", "fy1": "2026", "fy2": "2027"
  },
  "market": { "price": 100.00, "price_date": "2026-07-14",
              "week52_low": 80.00, "week52_high": 120.00,
              "fds_millions": 500.0, "dividend_annual": null,
              "market_cap": 50000.0, "market_cap_currency": "USD" },   # InSync Market_Cap ($M), optional
  "actuals": [ ...get_actuals rows (both quarters)... ],
  "estimates_quarter": [ ...get_estimates rows, latest quarter... ],
  "estimates_next_quarter": [ ...get_estimates HISTORY rows, next quarter (EPS)... ],
  "estimates_annual": [ ...get_estimates HISTORY rows for FY1+FY2 (and an open FY0);
                        the latest row for a reported FY0... ],
  8.1.2: forward blocks may hold several history rows per code and period; _pick_forward
  keeps one (forward_consensus.py) and removes, with a warning, any item lacking
  BROKERCOUNT / UPDATEDATE.
  "valuation": [ ...get_valuation rows (metric, value, DATE)... ],
  ---- or (older raw files) ----
  "valuation_series": { "P/E_Adj_Ratio": {"2026-09-04": 25.1234, "2026-08-31": 24.9876},
                        "EV/Sales":      {"2026-09-04": 4.5678} }
  Both shapes are accepted and merge. ONLY metric, value and DATE are ever read from a
  valuation row, so TICKER, TICKER_ID and PERIOD do not need pasting in either shape.
  "kpis": [ {"ltcode": "SD_S_161", "name": "Product A Revenue"},
             {"ltcode": "KM_P_1205", "name": "Total Production (MBoe/d)",
              "unit_divisor": 1000} ]
  For non-currency volume/count KPIs (production, subscribers, units) add
  "unit_divisor": the divisor converting the MCP absolute value into the unit
  named in "name" (e.g. raw 2.35e6 boe/d with divisor 1000 -> 2,350 MBoe/d).
  Values are then formatted as plain numbers, never with $.
  For percent KPIs where a LOWER value beats the estimate (MLR, efficiency ratio,
  combined ratio, churn), add "lower_is_better": true — Beat/Miss inverts accordingly.
  NO top_kpi tags ("kpi_universe": []): "kpi_candidates" (the widening search reply, plus
  {"ltcode"} per sector code) instead of "kpis"; _no_tag_kpis ranks them with kpi_rank.py.

  "peers": OPTIONAL — raw peer rows; the script formats the entire comp table:
  [ {"name": "Example Energy (EXE)", "is_target": true},         <- auto-fills from valuation/actuals
    {"name": "Peer One (PONE)", "pe": 14.0, "ev_ebitda": 7.0, "ev_sales": 1.5,
     "rev_growth": "2.00%"},
    {"name": "Peer Two (PTWO)", "pe_approx": "~10x", "ev_ebitda_approx": "~6x", "rev_growth": "1.00%"} ]
  "peer_conversion": OPTIONAL - the peer growth reply's meta.conversion, read from the reply;
  "peer_fetch": "per_company" only for the one-company-per-call fallback. Both feed the note
  under the PEER COMPS table (peer-table currency rule); nothing is converted here.
  pe/ev_ebitda are raw MCP floats (null -> em dash); *_approx are model-knowledge
  strings that MUST start with "~" and are passed through verbatim.
}
"""
import json
import re
import sys
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from statistics import mean

FIN_CODES = ["IS_P_101", "IS_P_106", "IS_P_110", "IS_P_114", "IS_P_128", "IS_P_127"]

FIN_FALLBACK = {
    "IS_P_110": ["IS_P_109"],
    "IS_P_109": ["IS_P_110"],
    "IS_S_643": ["IS_P_128", "IS_P_127"],
    "IS_P_128": ["IS_P_127"],
    "IS_P_114": ["IS_P_113", "IS_P_123"],
    "IS_P_113": ["IS_P_114", "IS_P_123"],
    "IS_P_106": ["IS_P_105"],
    "IS_P_105": ["IS_P_106"],
    "IS_P_124": ["IS_P_123"],
    "IS_P_123": ["IS_P_124"],
    "IS_P_172": ["IS_P_114", "IS_P_113"],
}
FIN_FALLBACK_NAMES = {
    "IS_P_110": "EBIT (Adj)", "IS_P_113": "EBITDA", "IS_S_643": "EPS (Adj, ex-SBC)",
    "IS_P_123": "Net Income",
    "IS_P_106": "Gross Profit (Adj)", "IS_P_124": "Net Income (Adj)",
    "IS_P_114": "EBITDA (Adj)",
}
ADJ_TWIN = {"IS_P_105": "IS_P_106", "IS_P_109": "IS_P_110",
            "IS_P_113": "IS_P_114", "IS_P_123": "IS_P_124", "IS_P_127": "IS_P_128"}
MIN_FIN_ROWS = 5
DIV_YIELD_MAX_LAG_DAYS = 100
FIN_NAMES = {
    "IS_P_101": "Revenue", "IS_P_105": "Gross Profit", "IS_P_109": "EBIT",
    "IS_P_114": "EBITDA (Adj)", "IS_P_128": "EPS (Adj)", "IS_P_127": "EPS (GAAP)",
    "IS_P_123": "Net Income",
    "IS_P_106": "Gross Profit (Adj)", "IS_P_110": "EBIT (Adj)",
    "IS_P_124": "Net Income (Adj)",
}


_CUR_RE = re.compile(
    r'^\s*(R\$|A\$|C\$|HK\$|NT\$|[$\u20ac\u00a3\u00a5\u20b9\u20a9\u20bd\u20ba]|'
    r'GBPence|GBp|ZARc|USDc|EURc|'
    r'EUR|GBP|CHF|DKK|SEK|NOK|CAD|JPY|BRL|MXN|CLP|COP|ARS|PEN|ZAR|INR|IDR|'
    r'KRW|TWD|HKD|CNY|RMB|SGD|AUD|NZD|PLN|TRY|ILS|AED|SAR|THB|PHP|MYR)\s*', re.I)


def currency_of(v):
    if v is None:
        return ""
    m = _CUR_RE.match(str(v).strip().lstrip("-"))
    return m.group(1) if m else ""


def parse_value(v):
    if v is None:
        return None, None
    s = str(v).strip()
    s = _CUR_RE.sub("", s, count=1)
    if s.startswith("-"):
        s = "-" + _CUR_RE.sub("", s[1:], count=1)
    m = re.match(r"^\s*(-?[\d,]+\.?\d*)\s*([TBMKk%x]?)$", s)
    if not m:
        return None, None
    num = float(m.group(1).replace(",", ""))
    unit = m.group(2)
    if unit == "x":
        return num, "x"
    if unit == "T":
        return num * 1000000.0, "M"
    if unit == "B":
        return num * 1000.0, "M"
    if unit == "M":
        return num, "M"
    if unit in ("K", "k"):
        return num / 1000.0, "M"
    if unit == "%":
        return num, "%"
    return num, "raw"


def cur_sym(v):
    tok = currency_of(v)
    if not tok:
        return "$"
    if tok in ("GBPence", "GBp", "ZARc", "USDc", "EURc"):
        return tok + " "
    up = tok.upper()
    if up == "BRL":
        return "R$"
    for code, sym in (("EUR", "€"), ("GBP", "£"), ("JPY", "¥"), ("CNY", "¥"), ("INR", "₹")):
        if up == code:
            return sym
    if len(tok) == 3 and tok.isalpha():
        return tok.upper() + " "
    return tok



def _xr(v, d):
    q = Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)
    return str(q if q else abs(q))


def r1_levels(cur, pri, div=1.0, guard=0.0, dp=2):
    if cur is None or pri is None or pri <= 0 or abs(pri) < guard:
        return cur, pri
    d = div if callable(div) else (lambda v: div)
    return tuple(_xrf(v / d(v), dp) * d(v) for v in (cur, pri))


def _munit(mn):
    a = abs(mn or 0)
    return (1e6, "T") if a >= 1e6 else (1e3, "B") if a >= 1e3 else (1.0, "M")


def _mdiv(mn):
    return _munit(mn)[0]


def _sep(t):
    i, _, frac = t.partition(".")
    neg = i.startswith("-")
    i = f"{int(i.lstrip('-')):,}"
    return ("-" if neg else "") + i + ("." + frac if frac else "")


def _xrs(v, d, sep=False):
    t = _sep(_xr(v, d)) if sep else _xr(v, d)
    return t if t.startswith("-") else "+" + t


def _xrf(v, d):
    return float(_xr(v, d))


def parse_abs(v):
    if v is None:
        return None
    _s = _CUR_RE.sub("", str(v).strip(), count=1)
    m = re.match(r"^\s*(-?[\d,]+\.?\d*)\s*([TBMKk%]?)$", _s)
    if not m or m.group(2) == "%":
        return None
    return float(m.group(1).replace(",", "")) * {"T": 1e12, "B": 1e9, "M": 1e6, "K": 1e3, "k": 1e3, "": 1.0}[m.group(2)]


KPI_DP = 2

def _skill_version():
    import os, re as _re
    try:
        with open(os.path.abspath(__file__), encoding="utf-8") as fh:
            head = fh.read(600)
        m = _re.search(r"SKILL VERSION:\s*([0-9][0-9.]*)", head)
        return m.group(1) if m else "unknown"
    except OSError:
        return "unknown"


SKILL_VERSION = _skill_version()



def kpi_scale(x):
    a = abs(x or 0)
    for lim, u in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if a >= lim:
            return lim, u
    return 1.0, ""


def fmt_kpi(x, scale, currency=False, signed=False, dp=KPI_DP):
    div, u = scale
    sym = currency if isinstance(currency, str) else ("$" if currency else "")
    v = (x or 0) / div
    t = _sep(_xr(abs(v), dp))
    sign = "-" if (v < 0 and t.strip("0.,")) else ("+" if signed else "")
    return f"{sign}{sym}{t}{u}"


UNIT_ORDER = ("", "k", "M", "B", "T")
UNIT_DIV = {"": 1.0, "k": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
UNIT_DP = {"": 2, "k": 0, "M": 0, "B": 2, "T": 2}
MAX_INT_DIGITS = 9
_LETTER_RE = re.compile(r"^\s*-?\s*[\d,]+\.?\d*\s*([TBMKk]?)\s*$")


def size_letter(x):
    """The letter InSync gives a full amount: >=1e12 T, >=1e9 B, >=1e6 M, >=1e3 k, else none."""
    a = abs(x or 0)
    for u in ("T", "B", "M", "k"):
        if a >= UNIT_DIV[u]:
            return u
    return ""


def value_letter(row):
    """The magnitude letter of an InSync row as returned: the V6 LETTER field, else the letter in
    the v5 VALUE string ("KRW-322.2970B" -> "B"; "$0.27" -> ""). None when the value is not an
    amount (%, x, unreadable)."""
    if not isinstance(row, dict):
        return None
    if isinstance(row.get("LETTER"), str):
        return row["LETTER"]
    s = str(row.get("VALUE") if row.get("VALUE") is not None else "").strip()
    s = _CUR_RE.sub("", s, count=1)
    if s.startswith("-"):
        s = "-" + _CUR_RE.sub("", s[1:], count=1)
    m = _LETTER_RE.match(s)
    if not m:
        return None
    return {"K": "k"}.get(m.group(1), m.group(1))


def common_letter(letters):
    """The most common letter; a tie goes to the smaller unit. None when there are none."""
    ls = [l for l in letters if l in UNIT_DIV]
    if not ls:
        return None
    best = max(ls.count(l) for l in set(ls))
    return min((l for l in set(ls) if ls.count(l) == best), key=UNIT_ORDER.index)


def unit_num(x, letter, dp=None):
    """x (a full amount) as a plain number in letter's unit: "175.29", "-322", "1,265"."""
    d = UNIT_DP[letter] if dp is None else dp
    return _sep(_xr((x or 0) / UNIT_DIV[letter], d))


def unit_fits(xs, letter, dp=None):
    """False when a non-zero figure would print as 0 or need more than 9 digits before the point."""
    d = UNIT_DP[letter] if dp is None else dp
    for x in xs:
        if not x:
            continue
        q = Decimal(_xr(abs(x) / UNIT_DIV[letter], d))
        if q == 0 or len(str(int(q))) > MAX_INT_DIGITS:
            return False
    return True


def unit_mark(sym):
    """The currency mark for a unit label: the symbol when one is known ("KRW " -> "₩"), else
    the ISO code plus a space ("IDR "); "" for no currency."""
    s = str(sym or "").strip()
    if not s:
        return ""
    s = _ISO_SYM.get(s.upper(), s) if len(s) == 3 and s.isalpha() else s
    return s + " " if (len(s) == 3 and s.isalpha() and s.isupper()) else s


def money_label(mark, letter):
    """Money unit as printed in a header or on a row name: "₩T", "$M", "IDR M"."""
    return "%s%s" % (mark, letter)


def own_label(mark, letter):
    """A per-share / per-unit / count row's unit on its name: " (₩ k)", " ($)", " (B)"."""
    parts = [p for p in (mark.strip(), letter) if p]
    return " (%s)" % " ".join(parts) if parts else ""


def fmt_growth_str(g, signed=True):
    if g is None:
        return "—"
    try:
        return fmt_pct(float(str(g).rstrip("%")), signed=signed)
    except ValueError:
        return "—"


def fmt_x(v, dp=2):
    if v is None or not isinstance(v, (int, float)):
        return None
    return f"{_xr(v, dp)}x"


def fmt_pct(p, signed=True, dp=1):
    if p is None:
        return None
    t = _xr(p, dp)
    return f"{'+' if (signed and not t.startswith('-')) else ''}{t}%"


def pct_dp(*vals):
    return 2 if max((abs(v) for v in vals if v is not None), default=0) < 5 else 1


NOT_MEANINGFUL = "n/m"
UNAVAILABLE = "unavail"
UNAVAILABLE_KEYS = ("pe", "ev_ebitda", "ev_sales", "pb", "rev_growth")


def _fx_rate(r):
    """The rate as InSync stamped it, only grouped for reading: 1,356.57 / 32.1234 / 0.03084012."""
    if abs(r) >= 100:
        return "{:,.2f}".format(r)
    s = ("{:,.4f}" if abs(r) >= 1 else "{:.8f}").format(r).rstrip("0")
    head, _, tail = s.partition(".")
    return head + "." + (tail + "00")[:max(2, len(tail))]


def peer_fx_notes(conversion, fetch):
    """PEER-TABLE CURRENCY RULE. The lines printed under the PEER COMPS table, built from
    InSync's own `meta.conversion` on the one calendarized peer call (raw_data.json
    `peer_conversion`, read from the saved reply): one line per converted currency, none when nothing
    was converted. Both stamp shapes are read and the rate prints as stamped, never inverted:
    {currency, date, rate} (USD = local / rate) prints "KRW at 1,356.57"; {from, to, date, rate}
    (to = from x rate) prints "TWD to USD at 0.03084012". `peer_fetch: "per_company"` (the rule-7
    fallback, one company per call) keeps each company in its own currency, and says so."""
    import datetime as _d
    out, seen = [], set()
    for c in (conversion if isinstance(conversion, list) else []):
        if not isinstance(c, dict):
            continue
        frm = str(c.get("from") or c.get("currency") or "").strip().upper()
        to = str(c.get("to") or "USD").strip().upper()
        try:
            rate = float(c.get("rate"))
        except (TypeError, ValueError):
            continue
        if not frm or frm == to or (frm, to) in seen:
            continue
        seen.add((frm, to))
        when = ""
        try:
            d_ = _d.date.fromisoformat(str(c.get("date") or "")[:10])
            when = ", %d %s" % (d_.day, d_.strftime("%b %Y"))
        except ValueError:
            pass
        pair = ("%s to %s" % (frm, to)) if c.get("from") else frm
        out.append("Peer figures in %s as converted by InSync (%s at %s%s)" % (to, pair, _fx_rate(rate), when))
    if str(fetch or "") == "per_company":
        out.append("Peer figures fetched one company per call, so each stays in its own currency "
                   "with its own symbol")
    return out
_ISO_SYM = {"USD": "$", "AUD": "A$", "CAD": "C$", "HKD": "HK$", "SGD": "S$", "NZD": "NZ$",
            "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥", "INR": "₹", "KRW": "₩", "TWD": "NT$"}
KF_ONLY_CODES = ("RT_P_406",)


def yoy(cur, pri):
    if cur is None or pri is None or pri <= 0:
        return None
    return (cur - pri) / pri * 100.0


def growth_reason(cur, pri):
    if cur is None or pri is None or pri > 0:
        return None
    if pri == 0:
        return "the prior period is zero, so there is no base to grow from"
    if cur is None:
        return None
    if cur > 0:
        return ("the prior period was a LOSS and the current one a profit, so there is no "
                "percentage change between them")
    if cur > pri:
        return ("both periods are losses and the loss NARROWED (%s to %s), which is an "
                "improvement, not growth" % (fmt_signed(pri), fmt_signed(cur)))
    if cur < pri:
        return ("both periods are losses and the loss WIDENED (%s to %s)"
                % (fmt_signed(pri), fmt_signed(cur)))
    return "both periods are the same loss"


def fmt_signed(v):
    return _xrs(v, 2, sep=True) if abs(v) < 100 else _xrs(v, 1, sep=True)


_RESTATE_RE = re.compile(r"^R\d*-")


def norm_period(p):
    s = str(p or "").strip().upper()
    return _RESTATE_RE.sub("", s)


def rows_by_code(rows, period=None):
    out = {}
    want = norm_period(period) if period else None
    for r in rows or []:
        if want and norm_period(r.get("FISCALPERIOD")) != want:
            continue
        out[r["LTCODE"]] = r
    return out


MAG_DIV = {"Tn": 1e12, "Bn": 1e9, "B": 1e9, "Mn": 1e6, "M": 1e6, "6": 1e6,
           "K": 1e3, "k": 1e3, "1": 1.0, "Units": 1.0, "x": 1.0}


MASTER_STATUS = {"missing": False, "ticker_absent": False}


def load_master(ticker):
    import os
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "company_master.json")
    try:
        master = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        MASTER_STATUS["missing"] = True
        return {}
    if ticker and ticker not in master:
        MASTER_STATUS["ticker_absent"] = True
    return master.get(ticker, {}) if ticker else {}


PROFILE_STATUS = {"industry": None, "matched": False, "known": []}


def lower_is_better_set(profile):
    p = profile or {}
    return set(p.get("lower_is_better_rows") or []) | set(p.get("lower_is_better_codes") or [])


def load_profile(industry, subindustry=None):
    import os
    PROFILE_STATUS["industry"] = industry
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "sector_profiles.json")
    try:
        profiles = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    PROFILE_STATUS["known"] = [k for k in profiles if not k.startswith("_")]
    prof = profiles.get(industry, {}) if industry else {}
    _alt = (profiles.get("_by_subindustry") or {}).get(subindustry) if subindustry else None
    if _alt and _alt in profiles:
        prof = profiles[_alt]
    PROFILE_STATUS["matched"] = bool(prof)
    return prof


COMPACT_BLOCKS = ("actuals", "estimates_quarter", "estimates_next_quarter", "estimates_annual")


def _expand_compact(raw):
    for k in COMPACT_BLOCKS:
        b = raw.get(k)
        if not isinstance(b, dict):
            continue
        cols, rows = b.get("cols"), b.get("rows")
        if not isinstance(cols, list) or not cols or not isinstance(rows, list):
            sys.exit("ERROR: raw_data.json %s: the compact form needs a non-empty \"cols\" list "
                     "and a \"rows\" list (SKILL.md 12.1)." % k)
        bad = [i for i, r in enumerate(rows) if not isinstance(r, list) or len(r) != len(cols)]
        if bad:
            sys.exit("ERROR: raw_data.json %s: row(s) %s do not have %d values, one per column in "
                     "\"cols\". List the saved reply under replies instead (SKILL.md 12.1)."
                     % (k, bad[:5], len(cols)))
        if "row_count" in b and b["row_count"] != len(rows):
            sys.exit("ERROR: raw_data.json %s: row_count says %s but %d row(s) are present. List "
                     "the saved reply under replies instead (SKILL.md 12.1)." % (k, b["row_count"], len(rows)))
        raw[k] = [{c: v for c, v in zip(cols, r) if v is not None} for r in rows]
    return raw


def _period_year(p):
    s = norm_period(p)
    m = re.fullmatch(r"(\d{4})", s)
    if m:
        return int(m.group(1)), True
    m = re.fullmatch(r"([1-4])Q(\d{2})", s)
    if m:
        return 2000 + int(m.group(2)), m.group(1) == "4"
    m = re.fullmatch(r"([12])H(\d{2})", s)
    if m:
        return 2000 + int(m.group(2)), m.group(1) == "2"
    return None, False


def _pick_forward(raw, meta, warnings):
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    from forward_consensus import pick_forward_consensus, drop_notes
    lq_year, lq_end = _period_year(meta.get("latest_fiscal_quarter"))
    fy1 = str(meta.get("fy1") or "")

    def reported_year(p):
        s = norm_period(p)
        if not re.fullmatch(r"\d{4}", s):
            return False
        y = int(s)
        if lq_year is None:
            return fy1.isdigit() and y < int(fy1)
        return y < lq_year or (y == lq_year and lq_end)

    for block in ("estimates_next_quarter", "estimates_annual"):
        rows = raw.get(block)
        if not isinstance(rows, list) or not rows:
            continue
        fwd_rows = [r for r in rows if not (block == "estimates_annual" and isinstance(r, dict)
                                            and reported_year(r.get("FISCALPERIOD")))]
        if not fwd_rows:
            continue
        picked, dropped = pick_forward_consensus(fwd_rows)
        chosen = {id(p["row"]) for p in picked.values()}
        fwd_ids = {id(r) for r in fwd_rows}
        raw[block] = [r for r in rows if id(r) not in fwd_ids or id(r) in chosen]
        warnings.extend(drop_notes(dropped))
        for (lt, per), p in picked.items():
            newer = [r for r in fwd_rows if isinstance(r, dict)
                     and str(r.get("LTCODE") or "") == lt
                     and str(r.get("FISCALPERIOD") or r.get("CALENDARIZED_FISCALPERIOD") or "") == per
                     and str(r.get("UPDATEDATE") or "")[:10] > p["asof"]]
            if newer:
                warnings.append(
                    "[forward consensus] %s %s: %d newer row(s) skipped as a partial panel; used "
                    "%s (%d brokers, deepest panel in the window %d)."
                    % (lt, per, len(newer), p["asof"], p["brokers"], p["full_panel"]))


KPI_SLOTS = 6
_KPI_DERIVED = re.compile(r"-(Y|Q|M|M1|R)$")


def _no_tag_kpis(raw, meta, cur, est_q, fin_codes, warnings):
    """No top_kpi tags (kpi_universe empty): the shared kpi_rank.py rule orders the candidates
    in raw["kpi_candidates"]; this takes from the top, skipping only a line with no latest-quarter
    actual or no latest-quarter estimate (the vs Est cell) or one already a Key Financials row,
    up to KPI_SLOTS. Returns (kpis, basis)."""
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    from kpi_rank import rank_kpis, detect_sector, sector_codes, reporting_currency
    ind, sub = meta.get("industry") or "", meta.get("subindustry") or ""
    sec = set(sector_codes(detect_sector(ind, sub)))
    seen_p = defaultdict(set)
    has_est = set()
    for blk in ("actuals", "estimates_quarter", "estimates_next_quarter", "estimates_annual"):
        for r in raw.get(blk) or []:
            if not isinstance(r, dict) or parse_value(r.get("VALUE"))[0] is None:
                continue
            seen_p[r.get("LTCODE")].add(norm_period(r.get("FISCALPERIOD")))
            if blk != "actuals":
                has_est.add(r.get("LTCODE"))
    cands, seen = [], set()
    for u in raw.get("kpi_candidates") or []:
        code = u.get("metric") or u.get("ltcode")
        if not code or code in seen:
            continue
        if _KPI_DERIVED.search(code) and code not in sec:
            continue
        seen.add(code)
        name = (u.get("line_item") or u.get("name") or cur.get(code, {}).get("LINEITEM")
                or est_q.get(code, {}).get("LINEITEM"))
        if not name:
            warnings.append(f"KPI RULE: candidate {code} has no line-item name — skipped")
            continue
        v = parse_value(est_q.get(code, {}).get("VALUE"))[0]
        if v is None:
            v = parse_value(cur.get(code, {}).get("VALUE"))[0]
        c = {k_: u[k_] for k_ in ("unit_divisor", "lower_is_better") if k_ in u}
        c.update({"ltcode": code, "name": name, "tags": u.get("tags", ""),
                  "has_consensus": code in has_est, "value": v,
                  "source": cur.get(code, {}).get("SOURCE_DERIVED"),
                  "periods": len(seen_p.get(code, ()))})
        cands.append(c)
    res = rank_kpis(cands, ind, sub, reporting_currency(
        [r for blk in ("actuals", "estimates_quarter") for r in (raw.get(blk) or []) if isinstance(r, dict)]),
        rows=[dict(r, _kind="actual" if blk == "actuals" else "estimate")
              for blk in ("actuals", "estimates_quarter", "estimates_next_quarter", "estimates_annual")
              for r in (raw.get(blk) or []) if isinstance(r, dict)])
    for w in res["warnings"]:
        warnings.append("KPI RULE: " + w)
    out = []
    for c in res["kpis"]:
        code = c["ltcode"]
        if code in fin_codes:
            continue
        if parse_value(cur.get(code, {}).get("VALUE"))[0] is None                 or parse_value(est_q.get(code, {}).get("VALUE"))[0] is None:
            continue
        k = {"ltcode": code, "name": c["name"], "tier": "S"}
        k.update({k_: c[k_] for k_ in ("unit_divisor", "lower_is_better") if k_ in c})
        out.append(k)
        if len(out) == KPI_SLOTS:
            break
    warnings.append("KPI RULE: no top_kpi tags — the %d KPI row(s) were chosen by kpi_rank.py "
                    "(%s, %d candidate(s)); say so in the delivery message."
                    % (len(out), res["basis"], len(cands)))
    return out, res["basis"]



_US_PLACES = {"US", "USA", "U.S.", "UNITED STATES", "UNITED STATES OF AMERICA"}


def _si_rows(node, out):
    """Every row (dict with a settlement date) anywhere in the saved reply(s)."""
    if isinstance(node, list):
        for x in node:
            _si_rows(x, out)
    elif isinstance(node, dict):
        low = {str(k).lower(): v for k, v in node.items()}
        if "settlement_date" in low:
            out.append(low)
            return
        cols, rows = low.get("cols"), low.get("rows")
        if isinstance(cols, list) and isinstance(rows, list):
            for r in rows:
                if isinstance(r, list) and len(r) == len(cols):
                    _si_rows(dict(zip(cols, r)), out)
        for k, v in low.items():
            if k not in ("cols", "rows", "meta", "notes", "note") and isinstance(v, (list, dict)):
                _si_rows(v, out)


def _si_num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except ValueError:
        return None


def _si_fmt(v, dp):
    return str(Decimal(str(v)).quantize(Decimal(1).scaleb(-dp), rounding=ROUND_HALF_UP))


def company_is_us(meta):
    """True / False from the company lookup's country (else region); None when not saved."""
    for k in ("country", "region"):
        v = meta.get(k)
        if v not in (None, ""):
            return str(v).strip().upper() in _US_PLACES
    return None


_SI_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _si_date(v):
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(v or "").strip())
    if not m or not 1 <= int(m.group(2)) <= 12:
        return None
    return "%s %d, %s" % (_SI_MONTHS[int(m.group(2)) - 1], int(m.group(3)), m.group(1))


def short_interest(raw, meta, warnings):
    """Record for computed.json; 'text' is the Short Interest part of the top line."""
    us = company_is_us(meta)
    rows = []
    _si_rows(raw.get("short_interest"), rows)
    rows = [r for r in rows if r.get("settlement_date")]
    rows.sort(key=lambda r: str(r.get("settlement_date"))[:10], reverse=True)
    if "short_interest" not in raw:
        warnings.append("SHORT INTEREST n/a: raw_data.json has no short_interest reply (SKILL.md "
                        "6.7: add get_short_interest to the market-data call and list its reply "
                        "under replies.short_interest). The top line "
                        "prints the Last Close alone.")
    if us is None:
        warnings.append("SHORT INTEREST REGION UNKNOWN: meta.region / meta.country was not "
                        "in the company lookup, so the % of float prints as returned "
                        "(it is wrong for an ADR). List the search_tickerid reply under "
                        "replies.company.")
    latest = rows[0] if rows else None
    dtc = _si_num(latest.get("days_to_cover")) if latest else None
    asof = _si_date(latest.get("settlement_date")) if latest else None
    if dtc is None or not asof:
        return {"available": False, "text": None}
    pct = _si_num(latest.get("pct_shares_outstanding"))
    show_pct = pct is not None and us is not False
    txt = (f"{_si_fmt(dtc, 1)} days" + (f" / {_si_fmt(pct, 2)}% of float" if show_pct else "")
           + f" (as of {asof})")
    return {"available": True, "text": txt,
            "as_of": str(latest.get("settlement_date"))[:10],
            "days_to_cover": _si_fmt(dtc, 1),
            "pct_float": _si_fmt(pct, 2) + "%" if show_pct else None,
            "prose": "Short interest: " + txt}


def top_line(close, si_rec):
    """The masthead line: Last Close (the PRICE box string) and Short Interest when there is data."""
    si = si_rec.get("text")
    parts = ([f"Last Close: {close}"] if close else []) + ([f"Short Interest: {si}"] if si else [])
    return {"last_close": close or None, "short_interest": si or None,
            "text": " · ".join(parts) or None}


REPLY_BLOCKS = {"company": "search_tickerid", "actuals": "get_actuals",
                "estimates_quarter": "get_estimates", "estimates_next_quarter": "get_estimates",
                "estimates_annual": "get_estimates", "valuation": "get_valuation",
                "market_cap": "get_valuation", "price": "get_market_data",
                "short_interest": "get_short_interest", "kpi_universe": "search_lineitem",
                "kpi_candidates": "search_lineitem", "peer_valuation": "get_valuation",
                "peer_growth": "get_actuals"}

_RERUN = ("Re-run that call and save its reply again exactly as returned (SKILL.md 12.1); never "
          "repair, retype or convert a reply by hand.")

_PEER_VAL_KEYS = (("P/E_Adj_Ratio", "pe"), ("P/E_Ratio", "pe"), ("EV/EBITDA_Adj", "ev_ebitda"),
                  ("EV/EBITDA", "ev_ebitda"), ("EV/Sales", "ev_sales"), ("P/B_Ratio", "pb"))


def _rf(r, *names):
    """A field of a reply row by any of its names, any case."""
    low = {str(k).lower(): v for k, v in r.items()}
    for n in names:
        v = low.get(n.lower())
        if v is not None:
            return v
    return None


def _tree_rows(x):
    if not (isinstance(x, list) and any(isinstance(r, dict) and "document_tree" in r for r in x)):
        return None
    st, n = list(x), 0
    while st:
        v = st.pop()
        if isinstance(v, list):
            st.extend(v)
        elif isinstance(v, dict):
            if "file_name" in v or "file_path" in v:
                n += 1
            else:
                st.extend(v.values())
    return n


def _rows_in(data):
    t = _tree_rows(data)
    if t is not None:
        return t
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        return sum(_rows_in(v) for v in data.values())
    return 0


def _data_rows(data):
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        out = []
        for v in data.values():
            out += _data_rows(v)
        return out
    return []


def _walk_dicts(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _walk_dicts(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk_dicts(v)


def _rmeta(env):
    m = env.get("meta") if isinstance(env, dict) else None
    return m if isinstance(m, dict) else {}


def _load_saved_reply(spec, block, base, load_reply_text):
    """One saved reply named in raw_data.json `replies`: (where, envelope). A file may hold one
    reply or a multi-tool reply; `member` names the tool key when more than one could fit."""
    import os
    member = None
    if isinstance(spec, dict):
        spec, member = spec.get("file"), spec.get("member")
    if not isinstance(spec, str) or not spec.strip():
        sys.exit("ERROR: raw_data.json replies.%s: each entry is the path of a saved reply file, "
                 "or {\"file\": <path>, \"member\": <tool key>} (SKILL.md 12.1)." % block)
    path = spec if os.path.isabs(spec) else os.path.join(base, spec)
    try:
        with open(path, encoding="utf-8-sig") as fh:
            d = load_reply_text(fh.read())
    except OSError as e:
        sys.exit("ERROR: raw_data.json replies.%s: cannot read %s (%s)." % (block, path, e))
    except ValueError as e:
        sys.exit("ERROR: %s (replies.%s) is neither JSON nor TOON (%s): the saved reply was cut "
                 "short or altered. %s" % (path, block, e, _RERUN))
    if (isinstance(d, dict) and "status" not in d and d
            and all(isinstance(v, dict) for v in d.values())):
        members = list(d.items())
    else:
        members = [("", d)]
    if member:
        pick = [(k, e) for k, e in members if k == member]
    elif len(members) == 1:
        pick = members
    else:
        tool = REPLY_BLOCKS[block]
        pick = [(k, e) for k, e in members if re.fullmatch(re.escape(tool) + r"(_\d+)?", k)]
    if len(pick) != 1:
        sys.exit("ERROR: %s (replies.%s) holds %s; name the one this block needs as "
                 "{\"file\": \"%s\", \"member\": \"<key>\"}."
                 % (path, block, "no member %r" % member if member else
                    "replies from %s" % ", ".join(k for k, _e in members), spec))
    key, env = pick[0]
    where = path + (" [%s]" % key if key else "")
    if not isinstance(env, dict):
        sys.exit("ERROR: %s (replies.%s) is not an InSync reply (no status/data/meta). %s"
                 % (where, block, _RERUN))
    want = _rmeta(env).get("row_count")
    if isinstance(want, int) and not isinstance(want, bool):
        got = _rows_in(env.get("data"))
        if got < want:
            sys.exit("ERROR: %s (replies.%s) has %d of the %d row(s) its meta.row_count says, so "
                     "it was cut short. %s" % (where, block, got, want, _RERUN))
    return where, env


def _period_key(r):
    d = str(_rf(r, "QUARTERENDDATE", "CALENDARIZED_QUARTERENDDATE", "PERIODENDDATE") or "")[:10]
    p = norm_period(_rf(r, "CALENDARIZED_FISCALPERIOD", "FISCALPERIOD") or "")
    m = re.search(r"([1-4])Q(\d{2})", p)
    if m:
        pk = (2000 + int(m.group(2)), int(m.group(1)))
    else:
        m = re.search(r"(\d{4})", p)
        pk = (int(m.group(1)), 5) if m else (0, 0)
    return d, pk


def _num_or_raw(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v).strip().replace(",", "").rstrip("xX"))
    except (TypeError, ValueError):
        return v


def _peer_ids(p):
    ids = set()
    for k in ("ticker_id", "ticker"):
        if p.get(k) not in (None, ""):
            ids.add(str(p[k]).strip().upper())
    m = re.search(r"\(([^()]+)\)\s*$", str(p.get("name") or ""))
    if m:
        ids.add(m.group(1).strip().upper())
    return ids


def _from_replies(raw, raw_path):
    """Read the saved InSync replies that raw_data.json `replies` names (JSON or TOON, exactly as
    returned) into the blocks compute reads. A value typed into raw_data.json wins over the
    reply; reply rows are added to rows already in a block."""
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    from toon_reply import load_reply_text
    notes = []
    raw["_reply_notes"] = notes
    if isinstance(raw.get("short_interest"), str):
        try:
            raw["short_interest"] = load_reply_text(raw["short_interest"])
        except ValueError as e:
            raw.pop("short_interest", None)
            notes.append("SHORT INTEREST n/a: raw_data.json short_interest is neither JSON nor "
                         "TOON (%s); Short Interest not printed." % e)
    reps = raw.get("replies")
    if reps is None:
        return raw
    if not isinstance(reps, dict):
        sys.exit("ERROR: raw_data.json replies must be an object {block: [saved reply files]} "
                 "(SKILL.md 12.1).")
    unknown = sorted(k for k in reps if k not in REPLY_BLOCKS)
    if unknown:
        sys.exit("ERROR: raw_data.json replies: unknown block(s) %s; the blocks are %s."
                 % (", ".join(unknown), ", ".join(REPLY_BLOCKS)))
    base = os.path.dirname(os.path.abspath(raw_path))
    loaded = {}
    for block, specs in reps.items():
        if isinstance(specs, (str, dict)):
            specs = [specs]
        if block == "short_interest":
            try:
                envs = [_load_saved_reply(s, block, base, load_reply_text) for s in (specs or [])]
            except SystemExit as e:
                notes.append("SHORT INTEREST n/a: %s Short Interest not printed."
                             % str(e.code or "").replace("ERROR: ", "", 1))
                continue
        else:
            envs = [_load_saved_reply(s, block, base, load_reply_text) for s in (specs or [])]
        if (any(_rmeta(e).get("has_more") is True for _w, e in envs)
                and not any(_rmeta(e).get("has_more") is False for _w, e in envs)):
            sys.exit("ERROR: raw_data.json replies.%s: every page listed says has_more: true, so "
                     "the later page(s) are missing. Fetch the next page (offset + limit) until "
                     "has_more is false and list every page." % block)
        for where, env in envs:
            st = env.get("status")
            if st not in (None, "success") and block != "short_interest":
                notes.append("REPLY STATUS: %s (replies.%s) has status %r; only the rows it "
                             "carries were used." % (where, block, st))
        loaded[block] = [e for _w, e in envs]

    meta = raw.setdefault("meta", {})
    mkt = raw.setdefault("market", {})

    for env in loaded.get("company", []):
        cands = [d for d in _walk_dicts(env.get("data")) if "match_type" in d or "insync_subindustry" in d]
        if not cands:
            continue
        row = next((d for d in cands if d.get("match_type") == "exact_ticker"), cands[0])
        holders = [row] + [x for x in (env.get("data"), env) if isinstance(x, dict)]
        for mk, rk in (("ticker", "ticker"), ("ticker_id", "ticker_id"),
                       ("company_name", "company_name"),
                       ("latest_fiscal_quarter", "latest_fiscal_quarter"),
                       ("industry", "industry"), ("subindustry", "insync_subindustry"),
                       ("match_type", "match_type"), ("score", "score"),
                       ("ambiguous", "ambiguous"), ("region", "region"), ("country", "country")):
            if meta.get(mk) is not None:
                continue
            v = next((h[rk] for h in holders if h.get(rk) is not None), None)
            if v is not None:
                meta[mk] = v
        break

    for block in ("actuals", "estimates_quarter", "estimates_next_quarter", "estimates_annual"):
        if block not in loaded:
            continue
        rows = list(raw.get(block) or [])
        for env in loaded[block]:
            for r in _data_rows(env.get("data")):
                r = {k: v for k, v in r.items() if v is not None}
                if block == "actuals":
                    twin = next((x for x in rows if x.get("LTCODE") == r.get("LTCODE")
                                 and norm_period(x.get("FISCALPERIOD")) == norm_period(r.get("FISCALPERIOD"))
                                 and str(x.get("VALUE")) == str(r.get("VALUE"))), None)
                    if twin is not None:
                        for k, v in r.items():
                            twin.setdefault(k, v)
                        continue
                rows.append(r)
        raw[block] = rows

    if "valuation" in loaded:
        vals = list(raw.get("valuation") or [])
        for env in loaded["valuation"]:
            vals += _data_rows(env.get("data"))
        raw["valuation"] = vals

    if mkt.get("market_cap") is None:
        best = None
        for env in loaded.get("market_cap", []) + loaded.get("valuation", []):
            for r in _data_rows(env.get("data")):
                if _rf(r, "metric") not in ("Market_Cap", "Market Cap") or _rf(r, "value") is None:
                    continue
                dt = str(_rf(r, "DATE") or "")[:10]
                if best is None or dt > best[0]:
                    best = (dt, _rf(r, "value"), _rf(r, "currency"))
        if best is not None:
            v = best[1]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                num = float(v)
            else:
                num, unit = parse_value(v)
                if unit not in ("M", "raw"):
                    num = None
            if num is not None:
                mkt["market_cap"] = num
                ccy = best[2] or (currency_of(v) if isinstance(v, str) else "")
                if ccy and not mkt.get("market_cap_currency"):
                    mkt["market_cap_currency"] = ccy
            else:
                notes.append("MARKET CAP REPLY NOT READ: the Market_Cap value %r is not a number." % (v,))

    if mkt.get("price") is None:
        best = None
        for env in loaded.get("price", []):
            for r in _data_rows(env.get("data")):
                d = str(_rf(r, "date") or "")[:10]
                if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
                    continue
                v = _rf(r, "adjusted_close")
                if v is None:
                    v = _rf(r, "close")
                v = _num_or_raw(v) if v is not None else None
                if not isinstance(v, float):
                    continue
                if best is None or d > best[0]:
                    best = (d, v, _rf(r, "currency"))
        if best is not None:
            mkt["price"], mkt["price_date"] = best[1], best[0]
            if best[2] and not meta.get("price_currency"):
                meta["price_currency"] = str(best[2]).strip()

    if "short_interest" in loaded and "short_interest" not in raw:
        raw["short_interest"] = loaded["short_interest"]

    def _items(envs):
        out, seen = [], set()
        for env in envs:
            for d in _walk_dicts(env.get("data")):
                code = _rf(d, "ltcode")
                name = _rf(d, "name", "line_item", "lineitem")
                if (not isinstance(code, str) or not code or not name or code in seen
                        or _rf(d, "FISCALPERIOD", "QUARTERENDDATE") is not None):
                    continue
                seen.add(code)
                out.append({"ltcode": code, "name": str(name), "tags": _rf(d, "tags") or ""})
        return out

    if "kpi_universe" in loaded:
        have = {u.get("ltcode") for u in raw.get("kpi_universe") or [] if isinstance(u, dict)}
        raw["kpi_universe"] = list(raw.get("kpi_universe") or []) + [
            u for u in _items(loaded["kpi_universe"]) if u["ltcode"] not in have]
    if "kpi_candidates" in loaded:
        typed = [u for u in raw.get("kpi_candidates") or [] if isinstance(u, dict)]
        extra = {}
        for u in typed:
            extra.setdefault(u.get("metric") or u.get("ltcode"), {}).update(
                {k: u[k] for k in ("unit_divisor", "lower_is_better") if k in u})
        got = _items(loaded["kpi_candidates"])
        for u in got:
            u.update(extra.get(u["ltcode"], {}))
        codes = {u["ltcode"] for u in got}
        raw["kpi_candidates"] = got + [u for u in typed if (u.get("metric") or u.get("ltcode")) not in codes]

    if "fds_millions" not in mkt and ("actuals" in loaded):
        r = rows_by_code(raw.get("actuals"), meta.get("latest_fiscal_quarter")).get("IS_P_125")
        num, unit = parse_value((r or {}).get("VALUE"))
        if num is not None and unit == "M":
            mkt["fds_millions"] = num

    peers = [p for p in raw.get("peers") or [] if isinstance(p, dict) and not p.get("is_target")]
    if peers and "peer_valuation" in loaded:
        newest = {}
        for env in loaded["peer_valuation"]:
            for r in _data_rows(env.get("data")):
                met, v = _rf(r, "metric"), _rf(r, "value")
                if v is None:
                    continue
                dt = str(_rf(r, "DATE") or "")[:10]
                for tid in (_rf(r, "TICKER_ID"), _rf(r, "TICKER")):
                    if tid is None:
                        continue
                    k = (str(tid).strip().upper(), met)
                    if k not in newest or dt > newest[k][0]:
                        newest[k] = (dt, v)
        for p in peers:
            ids = _peer_ids(p)
            for met, key in _PEER_VAL_KEYS:
                if key in p or (p.get("unavailable") or {}).get(key):
                    continue
                hit = [newest[(i, met)] for i in ids if (i, met) in newest]
                if hit:
                    p[key] = _num_or_raw(max(hit)[1])
    if "peer_growth" in loaded:
        growth = {}
        for env in loaded["peer_growth"]:
            per = {}
            for r in _data_rows(env.get("data")):
                for tid in (_rf(r, "TICKER_ID"), _rf(r, "TICKER")):
                    if tid is None:
                        continue
                    k = str(tid).strip().upper()
                    if k not in per or _period_key(r) > _period_key(per[k]):
                        per[k] = r
            for k, r in per.items():
                g = _rf(r, "YOY_GROWTH")
                if g is not None and k not in growth:
                    growth[k] = g
            conv = _rmeta(env).get("conversion")
            if conv and "peer_conversion" not in raw:
                raw["peer_conversion"] = conv
        for p in peers:
            if "rev_growth" in p or (p.get("unavailable") or {}).get("rev_growth"):
                continue
            hit = [growth[i] for i in _peer_ids(p) if i in growth]
            if hit:
                p["rev_growth"] = hit[0]
    return raw


def main(raw_path, out_path):
    raw = _from_replies(_expand_compact(json.load(open(raw_path, encoding="utf-8"))), raw_path)
    meta, mkt = raw["meta"], raw["market"]
    _num_fields = ("price", "week52_low", "week52_high", "fds_millions", "dividend_annual",
                   "shares_outstanding", "shares_diluted", "dividend_yield", "market_cap")
    _bad_types = [(k, mkt[k]) for k in _num_fields
                  if k in mkt and mkt[k] is not None
                  and not isinstance(mkt[k], (int, float))]
    if _bad_types:
        sys.exit("ERROR: raw_data.json market.%s must be a NUMBER, not %s (%r). Write it "
                 "without quotes, or leave it out where a reply supplies it (SKILL.md 12.1); "
                 "every figure derived from it would be wrong."
                 % (_bad_types[0][0], type(_bad_types[0][1]).__name__, _bad_types[0][1]))
    if mkt.get("price") is None:
        sys.exit("ERROR: raw_data.json market is missing market.price. The price is required "
                 "— SKILL.md 6.7 fetches it in one get_market_data call "
                 "(start_date '1d', limit 1). List its reply under replies.price and re-run "
                 "Step 1.")
    _no_range = [k for k in ("week52_low", "week52_high") if mkt.get(k) is None]
    profile = load_profile(meta.get("industry"), meta.get("subindustry"))
    master = load_master(meta.get("ticker"))
    if master.get("fins"):
        fins6 = master["fins"][:6]
        fin_codes = [f["ltcode"] for f in fins6]
        fin_names = {f["ltcode"]: f["name"] for f in fins6}
    elif profile.get("financial_rows"):
        fin_codes = [c for c, _ in profile["financial_rows"]]
        fin_names = dict(profile["financial_rows"])
    else:
        fin_codes, fin_names = FIN_CODES, FIN_NAMES
    lq, pq = meta["latest_fiscal_quarter"], meta["prior_year_quarter"]
    cur = rows_by_code(raw.get("actuals"), lq)
    pri = rows_by_code(raw.get("actuals"), pq)
    est_q = rows_by_code(raw.get("estimates_quarter"), lq)
    warnings = []
    warnings.extend(raw.pop("_reply_notes", []))
    if _no_range:
        warnings.append("52W RANGE NOT SHOWN: market is missing %s, so the 52W position prints n/a "
                        "and the price-in-range QC check is skipped. Re-fetch the 1y price summary "
                        "to show it." % ", ".join("market." + k for k in _no_range))
    _pick_forward(raw, meta, warnings)

    def growth_cell(cur_v, pri_v, who, div=1.0, guard=0.0, dp=2, quiet=False):
        _why = growth_reason(cur_v, pri_v)
        if _why is not None:
            if quiet:
                return NOT_MEANINGFUL
            warnings.append(
                "%s: Y/Y prints %s because %s. Through 7.2.20 this divided by the ABSOLUTE "
                "prior value and printed a percentage, so a narrowing loss read as growth "
                "(and the renderer painted it green). Quote the direction in prose, never a "
                "rate." % (who, NOT_MEANINGFUL, _why))
            return NOT_MEANINGFUL
        return fmt_pct(yoy(*r1_levels(cur_v, pri_v, div, guard, dp))) or "—"

    def signed_num(x, letter, dp=None):
        t = unit_num(abs(x), letter, dp)
        return ("-" if (x < 0 and t.strip("0.,")) else "+") + t

    def delta_cell(ca, ea, letter, inv, dp=None):
        """vs Est as the signed delta in the row's unit; an inverted row reads Beat / Miss."""
        if ea is None:
            return "—"
        _d = signed_num(ca - ea, letter, dp)
        d_ = UNIT_DP[letter] if dp is None else dp
        return (f"{'Beat' if _xrf((ca - ea) / UNIT_DIV[letter], d_) <= 0 else 'Miss'} ({_d})"
                if inv else _d)

    def kpi_money_cells(ca, pa, ea, sym, name, inv, crow, erow):
        """A money KPI row: its Latest Q / vs Est cells are filled in the company unit once
        every money row is known (money_pending); Y/Y comes from the full values."""
        return {"fill": lambda L: {"value": unit_num(ca, L), "vs_est": delta_cell(ca, ea, L, inv)},
                "yoy": growth_cell(ca, pa, name, guard=float("inf")),
                "prose": fmt_kpi(ca, kpi_scale(ca), sym), "mark": unit_mark(sym),
                "count": [value_letter(crow)], "levels": [ca, ea],
                "letters": [value_letter(crow), value_letter(erow) if ea is not None else None]}

    def own_unit_cells(ca, pa, ea, sym, name, inv, crow, erow):
        """A per-share / per-unit / count KPI row: its own most common letter (InSync's, from
        the row's actual and estimate), named on the row, 2 dp; Y/Y from the full values."""
        L = common_letter([value_letter(crow), value_letter(erow) if ea is not None else None])
        if L is None:
            L = size_letter(ca)
        return {"value": unit_num(ca, L, 2), "vs_est": delta_cell(ca, ea, L, inv, 2),
                "yoy": growth_cell(ca, pa, name, guard=float("inf")),
                "unit": own_label(unit_mark(sym) if sym else "", L), "plain": True}

    def is_money_row(ca, ea):
        """A currency KPI whose largest figure is 1M or more is a money amount; below that
        (ARPU $9.87, revenue per user CNY1.0234k) it is a per-unit row with its own letter."""
        return ca is not None and max(abs(ca), abs(ea or 0)) >= 1e6

    money_pending = []


    _detected = ""
    for _r in (raw.get("actuals") or []):
        _t = currency_of(_r.get("VALUE"))
        if _t:
            _detected = _t
            break
    _declared = meta.get("currency_symbol")
    if _declared and _detected and _declared.upper() != _detected.upper():
        warnings.append(
            f"meta.currency_symbol is '{_declared}' but the actuals carry '{_detected}'; "
            f"the declared symbol was used. Confirm which is the reporting currency.")
    if not _declared and _detected:
        meta["currency_symbol"] = _detected
        if _detected != "$":
            warnings.append(
                f"reporting currency detected as '{_detected}' from the MCP value strings; "
                f"every money figure on this sheet is in {_detected}, NOT dollars. Prices and "
                f"multiples come from the LISTING currency and may differ, so check the "
                f"valuation block before quoting a multiple.")

    _freq = 'H' if re.match(r"^\d[Hh]\d{2}$", str(lq)) else ('A' if re.match(r"^\d{4}$", str(lq)) else 'Q')
    if _freq != 'Q':
        warnings.append(
            f"NON-QUARTERLY filer ({lq}): this is a "
            + ("HALF-YEARLY" if _freq == 'H' else "ANNUAL-ONLY")
            + " reporter. Row labels and forward slots follow the period tokens you supplied, "
            + "which is correct. Verify prior_year_quarter is the SAME period one year back ("
            + ("1H26 -> 1H25, not 2H25" if _freq == 'H' else "2025 -> 2024")
            + "), and note in the delivery message that KPI and peer coverage is usually thinner "
            + "for non-quarterly reporters.")
    if str(lq) == str(pq):
        warnings.append(f"latest_fiscal_quarter and prior_year_quarter are the SAME period ({lq}) "
                        "— every Y/Y cell will be 0% or blank. Fix meta before delivering.")

    _ind = meta.get("industry")
    if not _ind:
        warnings.append("meta.industry is MISSING — no sector profile applied; the default "
                        "income-statement template is in use. Capture the `industry` field "
                        "from search_tickerid (NOT `insync_subindustry`) and re-run.")
    elif not PROFILE_STATUS["matched"] and _ind in ("Banking", "Insurance", "Health Care",
                                                    "Financial Services", "Real Estate"):
        warnings.append(f"meta.industry '{_ind}' did not match any sector profile — check "
                        "it is the MCP `industry` value, not `insync_subindustry`.")
    elif not PROFILE_STATUS["matched"]:
        warnings.append(f"no sector profile for industry '{_ind}' — default income-statement "
                        "template in use (expected for most operating sectors).")


    _resolved, _seen = [], set()
    for _code in fin_codes:
        _pick = _code
        if parse_value(cur.get(_code, {}).get("VALUE"))[0] is None:
            for _fb in FIN_FALLBACK.get(_code, []):
                if _fb in _seen or _fb in fin_codes:
                    continue
                if parse_value(cur.get(_fb, {}).get("VALUE"))[0] is not None:
                    warnings.append(f"financial row {_code} has no {lq} actual — substituted {_fb}")
                    _pick = _fb
                    break
        if _pick in _seen:
            continue
        _seen.add(_pick)
        _resolved.append(_pick)
        if _pick not in fin_names:
            fin_names[_pick] = FIN_FALLBACK_NAMES.get(_pick) or FIN_NAMES.get(_pick, _pick)
    fin_codes = _resolved

    for _code in fin_codes:
        _twin = ADJ_TWIN.get(_code)
        if not _twin or _twin in fin_codes:
            continue
        if parse_value(cur.get(_twin, {}).get("VALUE"))[0] is not None:
            warnings.append(
                f"BASIS: {fin_names.get(_code, _code)} ({_code}) is the REPORTED line, but the "
                f"adjusted twin {_twin} is populated for this issuer. Under the adjusted-first "
                f"policy the row should be {_twin} — correct the sector profile in "
                f"assets/sector_profiles.json.")
        else:
            warnings.append(
                f"BASIS: {fin_names.get(_code, _code)} ({_code}) is on a REPORTED basis because "
                f"the adjusted twin {_twin} is empty for this issuer. Expected under "
                f"adjusted-first; say so if the row is quoted in prose.")

    _undeclared_polarity = []
    key_financials, vals = [], {}
    for code in fin_codes:
        c, cu_ = parse_value(cur.get(code, {}).get("VALUE"))
        p, _ = parse_value(pri.get(code, {}).get("VALUE"))
        vals[code] = (c, p)
        if c is None:
            _rv = cur.get(code, {}).get("VALUE")
            if _rv not in (None, ""):
                warnings.append(f"financial row {code}: the {lq} value {_rv!r} could not be read — row omitted")
            else:
                warnings.append(f"missing actual for {code} {lq} — row omitted (renderer shows dash)")
            continue
        label = fin_names[code] + (f" ({lq})" if code == "IS_P_101" else "")
        _cost_row = code in lower_is_better_set(profile)
        if not _cost_row:
            _undeclared_polarity.append((code, fin_names[code]))
        if cu_ == "x":
            _r = {"metric": label, "value": f"{_xr(c, 2)}x",
                  "yoy": (f"{_xrs(_xrf(c, 2) - _xrf(p, 2), 2)}x" if p is not None else "—")}
            _r["lower_is_better" if _cost_row else "ungraded"] = True
            key_financials.append(_r)
            continue
        if cu_ == "%":
            bps_ = int(_xr((c - p) * 100, 0)) if p is not None else None
            _r = {"metric": label, "value": f"{_xr(c, pct_dp(c))}%",
                  "yoy": (f"{'+' if bps_ >= 0 else ''}{bps_}bps" if bps_ is not None else "—")}
            if _cost_row:
                _r["lower_is_better"] = True
            key_financials.append(_r)
            continue
        is_eps = "EPS" in fin_names[code] or "/Share" in fin_names[code] or "BVPS" in fin_names[code]
        _raw_c = cur.get(code, {}).get("VALUE")
        _sym = cur_sym(_raw_c)
        _full = (lambda v: v * 1e6) if (cu_ == "M" or not (is_eps or not currency_of(_raw_c))) \
            else (lambda v: v)
        _cf, _pf = _full(c), (_full(p) if p is not None else None)
        _row = {"metric": label, "value": None,
                "yoy": growth_cell(_cf, _pf, fin_names[code], guard=float("inf")),
                **({"lower_is_better": True} if _cost_row else {})}
        key_financials.append(_row)
        _L = value_letter(cur.get(code))
        if is_eps or not currency_of(_raw_c):
            _L = _L if _L is not None else size_letter(_cf)
            _row["metric"] = label + own_label(unit_mark(_sym) if currency_of(_raw_c) else "", _L)
            _row["value"], _row["plain"] = unit_num(_cf, _L, 2), True
        else:
            _row["prose"] = fmt_kpi(_cf, kpi_scale(_cf), _sym)
            money_pending.append({
                "row": _row, "table": "kf", "mark": unit_mark(_sym), "levels": [_cf],
                "count": [_L or "M"], "letters": [_L or "M"],
                "fill": (lambda L, _cf=_cf: {"value": unit_num(_cf, L)})})
    _fin_floor = profile.get("min_fin_rows", MIN_FIN_ROWS)
    if len(key_financials) < _fin_floor:
        warnings.append(f"THIN FINANCIALS: only {len(key_financials)} of the prescribed rows "
                        f"populated (floor {_fin_floor}). The MCP has no data for the "
                        "remaining codes on this issuer — add or correct a sector profile in "
                        "assets/sector_profiles.json rather than shipping a half-empty table.")
    (rev_c, rev_p) = vals.get("IS_P_101", (None, None))
    _gm_code = "IS_P_106" if vals.get("IS_P_106", (None, None))[0] is not None else "IS_P_105"
    (gp_c, gp_p) = vals.get(_gm_code, (None, None))
    _gm_label = "Gross Margin (Adj)" if _gm_code == "IS_P_106" else "Gross Margin"
    if rev_c and gp_c and gp_c < 0 and not profile.get("suppress_gross_margin"):
        warnings.append("GROSS MARGIN n/a: gross profit (%s) is negative this quarter, so GP / revenue "
                        "is not a margin. The row prints n/a; say so in prose if it matters."
                        % _gm_code)
        key_financials.append({"metric": _gm_label, "value": "n/a", "yoy": "—"})
    elif rev_c and gp_c and not profile.get("suppress_gross_margin"):
        gm_c = gp_c / rev_c * 100.0
        gm_p = (gp_p / rev_p * 100.0) if (rev_p and gp_p) else None
        bps = int(_xr((gm_c - gm_p) * 100, 0)) if gm_p is not None else None
        key_financials.append({
            "metric": _gm_label, "value": f"{_xr(gm_c, 1)}%",
            "yoy": (f"{'+' if bps >= 0 else ''}{bps}bps" if bps is not None else "—"),
        })

    kpi_basis = "top_kpi-tag" if raw.get("kpi_universe") else None
    if not raw.get("kpi_universe"):
        if raw.get("kpi_candidates"):
            if raw.get("kpis"):
                warnings.append("KPI RULE: no top_kpi tags, so the hand-written `kpis` list was "
                                "replaced by the kpi_rank.py choice from `kpi_candidates`")
            raw["kpis"], kpi_basis = _no_tag_kpis(raw, meta, cur, est_q, fin_codes, warnings)
        elif raw.get("kpis"):
            warnings.append("KPI RULE NOT APPLIED: kpi_universe is empty and no `kpi_candidates` "
                            "were given, so the KPI rows were hand-picked. List the widening "
                            "search reply under replies.kpi_candidates (SKILL.md 6.3) and re-run "
                            "Step 1.")
    master_kpis = {k_["ltcode"]: k_ for k_ in master.get("kpis", [])}
    universe = {u["ltcode"]: u for u in raw.get("kpi_universe", [])}
    if universe:
        _have = {k_["ltcode"] for k_ in raw.get("kpis", [])}
        _added = []
        for c, u in universe.items():
            if len(raw.get("kpis") or []) >= KPI_SLOTS:
                break
            _tags = str(u.get("tags", ""))
            if (c in _have or c in fin_codes or _KPI_DERIVED.search(c) or "top_kpi" not in _tags
                    or parse_value(cur.get(c, {}).get("VALUE"))[0] is None):
                continue
            raw.setdefault("kpis", []).append({"ltcode": c, "name": u.get("name") or c,
                                               "tier": "T1"})
            _added.append(u.get("name") or c)
        if _added:
            warnings.append("KPI ROWS ADDED: the payload's `kpis` list left out tagged top_kpi "
                            "line(s) with data, so compute added: " + ", ".join(_added))
    fetched_codes = {k_["ltcode"] for k_ in raw.get("kpis", [])}
    if universe:
        _on_sheet = fetched_codes | set(fin_codes)
        missing_uni = [u["name"] for c, u in universe.items() if c not in _on_sheet]
        if missing_uni:
            warnings.append("MCP top_kpi universe entries on neither the KPI block nor the "
                            f"financial rows: {', '.join(missing_uni[:4])}")
        backstop = [k_ for k_ in master.get("kpis", [])
                    if k_["tier"] == "T1" and k_["ltcode"] not in universe]
        if backstop:
            warnings.append("master completeness backstop supplied top KPIs missing from MCP top_kpi: "
                            + ", ".join(k_["name"] for k_ in backstop[:4]))
    else:
        missing_top = [k_["name"] for k_ in master.get("kpis", [])
                       if k_["tier"] == "T1" and k_["ltcode"] not in fetched_codes]
        if missing_top:
            warnings.append(f"company master top KPIs not fetched this run: {', '.join(missing_top[:4])}")
    if universe and profile:
        _prof_codes = set(profile.get("kpi_code_whitelist") or [])
        for _r in (profile.get("financial_rows") or []):
            _prof_codes.add(_r[0] if isinstance(_r, (list, tuple)) else str(_r))
        _ignored = [(c, u.get("name", c)) for c, u in universe.items()
                    if "top_kpi" in str(u.get("tags", "")) and c not in _prof_codes]
        if _ignored:
            warnings.append(
                "SECTOR PROFILE MAY BE THIN: the MCP tags %s as headline metric(s) for this "
                "company, and the '%s' profile names %s in neither `financial_rows` nor "
                "`kpi_code_whitelist`. The KPI block may still show them, but the financial "
                "rows and the valuation basis are chosen from the profile, so check "
                "assets/sector_profiles.json before delivering. This is the check that was "
                "missing when a REIT's sheet led with P/E."
                % (", ".join(f"{n} ({c})" for c, n in _ignored[:4]),
                   meta.get("industry"), "them" if len(_ignored) > 1 else "it"))

    operational_kpis = []
    for k in raw.get("kpis", []):
        code = k["ltcode"]
        if code in KF_ONLY_CODES and code in fin_codes:
            warnings.append(f"KPI {code} ({k.get('name', code)}) is already a Key Financials "
                            f"row — not repeated in the KPI table")
            continue
        mk = master_kpis.get(code)
        uni = universe.get(code)
        if universe:
            k = dict(k)
            if uni:
                k["name"] = uni.get("name") or k.get("name")
                tags = uni.get("tags", "")
                k["tier"] = "T1" if ("top_kpi" in tags or "driver_kpi" in tags) else "S"
            else:
                if mk:
                    k["name"] = mk["name"]
                k["tier"] = "S"
            if mk:
                unit_ = (mk.get("unit") or "").strip()
                mag_ = str(mk.get("mag")).strip() if mk.get("mag") is not None else None
                if unit_ in ("N", "C", "R", "MWh"):
                    k["unit_divisor"] = MAG_DIV.get(mag_, 1.0)
                    k["_master_units"] = True
                if unit_ in ("P", "Pct", "%"):
                    k.pop("unit_divisor", None)
        elif mk:
            k = dict(k)
            k["name"] = mk["name"]
            k["tier"] = mk["tier"]
            unit_ = (mk.get("unit") or "").strip()
            mag_ = str(mk.get("mag")).strip() if mk.get("mag") is not None else None
            if unit_ in ("N", "C", "R", "MWh"):
                k["unit_divisor"] = MAG_DIV.get(mag_, 1.0)
                k["_master_units"] = True
            if unit_ in ("P", "Pct", "%"):
                k.pop("unit_divisor", None)
        if not (code in lower_is_better_set(profile) or k.get("lower_is_better")):
            _undeclared_polarity.append((code, k.get("name", "")))
        if code in lower_is_better_set(profile) and not k.get("lower_is_better"):
            k = dict(k)
            k["lower_is_better"] = True
            warnings.append(f"KPI {code} ({k.get('name', code)}): lower_is_better applied from "
                            f"the {meta.get('industry')} sector profile — the payload omitted it")
        c, cu = parse_value(cur.get(code, {}).get("VALUE"))
        p, _ = parse_value(pri.get(code, {}).get("VALUE"))
        e, _ = parse_value(est_q.get(code, {}).get("VALUE"))
        if c is None:
            _rv = cur.get(code, {}).get("VALUE")
            if _rv not in (None, ""):
                warnings.append(f"KPI {code}: the {lq} value {_rv!r} could not be read — excluded")
            else:
                warnings.append(f"KPI {code} has no {lq} actual — excluded")
            continue
        div = k.get("unit_divisor")
        _mc = None
        _crow, _erow = cur.get(code), est_q.get(code)
        if cu == "x":
            value = f"{_xr(c, 2)}x"
            if e is None:
                vs = "—"
            elif k.get("lower_is_better"):
                vs = f"{'Beat' if _xrf(c, 2) <= _xrf(e, 2) else 'Miss'} ({_xr(e, 2)}xE)"
            else:
                vs = f"{_xr(e, 2)}xE"
            growth = f"{_xrs(_xrf(c, 2) - _xrf(p, 2), 2)}x" if p is not None else "—"
        elif div:
            ca, pa, ea = (parse_abs(cur.get(code, {}).get("VALUE")),
                          parse_abs(pri.get(code, {}).get("VALUE")),
                          parse_abs(est_q.get(code, {}).get("VALUE")))
            _inv = bool(k.get("lower_is_better"))
            if k.get("_master_units"):
                rawv = str(cur.get(code, {}).get("VALUE", ""))
                curflag = cur_sym(rawv) if currency_of(rawv) else False
                _mc = (kpi_money_cells if (curflag and is_money_row(ca, ea)) else own_unit_cells)(
                    ca, pa, ea, curflag, k["name"], _inv, _crow, _erow)
            else:
                d = ca / div
                _r1 = (div, 0.0)
                value = _sep(_xr(d, KPI_DP))
                if ea is None:
                    vs = "—"
                else:
                    _d = fmt_kpi(ca - ea, (div, ""), False, signed=True)
                    vs = f"{'Beat' if _xrf((ca - ea) / div, 2) <= 0 else 'Miss'} ({_d})" if _inv else _d
            if _mc is None:
                growth = growth_cell(ca, pa, k["name"], *_r1)
        elif cu == "%":
            _pd = pct_dp(c, e)
            value = f"{_xr(c, _pd)}%"
            if e is None:
                vs = "—"
            else:
                _cp, _ep = _xrf(c, _pd), _xrf(e, _pd)
                better = (_cp <= _ep) if k.get("lower_is_better") else (_cp >= _ep)
                vs = f"{'In-line' if _cp == _ep else 'Beat' if better else 'Miss'} ({_xr(e, _pd)}%E)"
            growth = f"{'+' if c - p >= 0 else ''}{int(_xr((c - p) * 100, 0))}bps" if p is not None else "—"
        elif universe and code in universe:
            ca, pa, ea = (parse_abs(cur.get(code, {}).get("VALUE")),
                          parse_abs(pri.get(code, {}).get("VALUE")),
                          parse_abs(est_q.get(code, {}).get("VALUE")))
            rawv = str(cur.get(code, {}).get("VALUE", ""))
            curflag = cur_sym(rawv) if currency_of(rawv) else False
            _mc = (kpi_money_cells if (curflag and is_money_row(ca, ea)) else own_unit_cells)(
                ca, pa, ea, curflag, k["name"], bool(k.get("lower_is_better")), _crow, _erow)
        else:
            _ca, _pa, _ea = (parse_abs(cur.get(code, {}).get("VALUE")),
                             parse_abs(pri.get(code, {}).get("VALUE")),
                             parse_abs(est_q.get(code, {}).get("VALUE")))
            _rawv = str(cur.get(code, {}).get("VALUE", ""))
            _curflag = cur_sym(_rawv) if currency_of(_rawv) else False
            _mc = (kpi_money_cells if (_curflag and is_money_row(_ca, _ea)) else own_unit_cells)(
                _ca, _pa, _ea, _curflag, k["name"], bool(k.get("lower_is_better")), _crow, _erow)
        if _mc is not None:
            _cells = _mc["fill"]("M") if "fill" in _mc else _mc
            value, vs, growth = _cells["value"], _cells["vs_est"], _mc["yoy"]
        if str(vs).strip() in ("—", "-", "", "n/a"):
            warnings.append(
                "KPI %s (%s) has a %s actual but NO estimate, so its vs-Est cell is a dash. "
                "SKILL.md 9.2 asks for both — when you pick KPIs, prefer a code that carries "
                "a consensus figure, and replace this one from the priority order if a "
                "qualifying candidate is left. The row is kept because its value and Y/Y are "
                "real." % (code, k.get("name", code), lq))
        row_ = {"name": k["name"], "value": value, "vs_est": vs, "yoy": growth}
        if _mc is not None and "fill" in _mc:
            row_["prose"] = _mc["prose"]
            money_pending.append(dict(_mc, row=row_, table="kpi"))
        elif _mc is not None:
            row_["unit"], row_["plain"] = _mc["unit"], True
        if cu == "x" and not k.get("lower_is_better"):
            row_["ungraded"] = True
        if k.get("lower_is_better"):
            row_["lower_is_better"] = True
        if k.get("tier"):
            row_["tier"] = k["tier"]
        _val_s = str(row_.get("value", ""))
        _name_s = str(row_.get("name", ""))
        if (_mc is None and _val_s and _val_s[:1] not in "$\u20ac\u00a3\u00a5"
                and not _val_s.endswith(("K", "M", "B", "T", "bps", "%", "x"))
                and _val_s not in ("\u2014", "-", "n/a", NOT_MEANINGFUL)
                and not re.search(r"[(/]|\b(?:bps|pts?|days?|units?|000s|mn|bn)\b",
                                  _name_s, re.I)):
            warnings.append(
                "KPI %s (%s) renders as the bare figure %r: no currency symbol, no magnitude "
                "suffix, and no unit in the label, so the reader cannot tell what scale it "
                "is on (SKILL.md 14.4). This is the one thing the script cannot infer - an "
                "unsuffixed MCP value is read as UNITS here and as MILLIONS in a Key "
                "Financials row. Fix it at the source: name the unit in the KPI label, or "
                "add a `unit_divisor` (SKILL.md 9.3)."
                % (code, _name_s, _val_s))
        operational_kpis.append(row_)

    _cu = common_letter([l for e_ in money_pending for l in e_["count"]])
    _cmark = next((e_["mark"] for e_ in money_pending), unit_mark(meta.get("currency_symbol")))
    for e_ in money_pending:
        r_ = e_["row"]
        if _cu is not None and e_["mark"] == _cmark and unit_fits(e_["levels"], _cu):
            r_.update(e_["fill"](_cu))
            r_["in_unit"] = True
        else:
            _own = common_letter(e_["letters"]) or size_letter(max(abs(x or 0) for x in e_["levels"]))
            r_.update(e_["fill"](_own))
            _lab = " (%s)" % money_label(e_["mark"], _own)
            if e_["table"] == "kf":
                r_["metric"] += _lab
            else:
                r_["unit"] = _lab
        r_["plain"] = True
    money_unit = ({"mark": _cmark, "letter": _cu, "label": money_label(_cmark, _cu)}
                  if _cu is not None else None)

    fy1, fy2 = meta.get("fy1"), meta.get("fy2")
    ann = raw.get("estimates_annual") or []
    def ann_row(code, period):
        for r in ann:
            if r["LTCODE"] == code and r["FISCALPERIOD"] == period:
                return r
        return None
    def eps_row(period):
        return ann_row("IS_P_128", period) or ann_row("IS_S_643", period) or ann_row("IS_P_127", period)
    _ps_cv = next((cv for cv in (profile.get("computed_valuation") or []) if cv.get("per_share_code")), None)
    _ps_code = _ps_cv["per_share_code"] if _ps_cv else None
    _ps_lbl = (str(_ps_cv.get("label", "")).split("/")[-1] + "/sh") if _ps_cv else None
    _fy0p = str(int(fy1) - 1) if str(fy1).isdigit() else None
    fwd = {}
    _fwd_base = {}
    for code, period, key in [("IS_P_101", fy1, "fy1_rev"), ("EPS", fy1, "fy1_eps"),
                              ("IS_P_101", fy2, "fy2_rev"), ("EPS", fy2, "fy2_eps")]:
        if code == "EPS":
            r = ann_row(_ps_code, period) if _ps_code else eps_row(period)
        else:
            r = ann_row(code, period)
        if r:
            v, _ = parse_value(r.get("VALUE"))
            g = r.get("YOY_GROWTH")
            g = float(str(g).rstrip("%")) if g is not None else None
            fwd[key] = {"value": v, "growth": g}
            if g is not None:
                _fwd_base[key] = "A" if key == "fy1_eps" else "E"
    for _k in ("fy1_eps", "fy1_rev", "fy2_eps", "fy2_rev"):
        _e = fwd.get(_k)
        if not _e or _e.get("value") is None:
            continue
        _code = "IS_P_128" if _k.endswith("eps") else "IS_P_101"
        _fy0 = str(int(fy1) - 1) if str(fy1).isdigit() else None
        _base_kind = "E"
        if _k.endswith("eps") and _ps_code:
            _act = next((x for x in (raw.get("actuals") or []) if x.get("LTCODE") == _ps_code
                         and str(x.get("FISCALPERIOD", "")).replace("R-", "") == _fy0), None) if _fy0 else None
            _prior = _act or (ann_row(_ps_code, _fy0) if _fy0 else None)
            _base_kind = "A" if _act else "E"
        else:
            _prior = (eps_row(_fy0) if _k.endswith("eps") else ann_row(_code, _fy0)) if _fy0 else None
        _pv, _ = parse_value(_prior.get("VALUE")) if _prior else (None, None)
        if _k.startswith("fy2"):
            _pv, _base_kind, _fy0 = (fwd.get("fy1" + _k[3:]) or {}).get("value"), "E", str(fy1)
        if isinstance(_pv, (int, float)) and _pv > 0 and (_k.startswith("fy2") or _e.get("growth") is None):
            if _e.get("growth") is None:
                warnings.append(f"{_k} YOY_GROWTH absent from MCP — derived from FY{_fy0[-2:]} "
                                f"{'actual' if _base_kind == 'A' else 'estimate'}")
            _e["growth"] = yoy(*(r1_levels(_e["value"], _pv, guard=1.0) if _k.endswith("eps")
                                 else r1_levels(_e["value"], _pv, _mdiv, 1e3)))
            _fwd_base[_k] = _base_kind
        elif _e.get("growth") is not None or _k.startswith("fy2"):
            continue
        elif isinstance(_pv, (int, float)) and _pv <= 0:
            _dir = ("a LOSS turning into a PROFIT" if _e["value"] > 0 else
                    "a loss on both sides" if _e["value"] < 0 else "a swing to breakeven")
            warnings.append(
                "%s: FY%s consensus is %s and FY%s is %s — %s. The MCP gave no YOY_GROWTH and "
                "one CANNOT be derived: a growth rate needs a positive base, so dividing by "
                "%s would invert the sign and report a rise as a fall. The box prints a dash. "
                "Describe the direction in words and quote the two figures, never a rate."
                % (_k, _fy0[-2:], fmt_signed(_pv), str(fy1)[-2:], fmt_signed(_e["value"]),
                   _dir, fmt_signed(_pv)))

    nq = raw.get("estimates_next_quarter") or []
    if _ps_code:
        nq_eps = next((r for r in nq if r["LTCODE"] == _ps_code), None)
        if nq_eps is None:
            warnings.append(f"next-quarter {_ps_lbl}: no {_ps_code} consensus for "
                            f"{meta.get('next_quarter', 'the next quarter')} was supplied, so the slot "
                            f"is omitted (EPS is never substituted on this sector). Fetch it (SKILL.md 6.5).")
    else:
        nq_eps = next((r for c in ("IS_P_128", "IS_S_643", "IS_P_127")
                       for r in nq if r["LTCODE"] == c), None)

    _VAL_BOUNDS = {"P/E_Ratio": (1.0, 300.0), "P/E_Adj_Ratio": (1.0, 300.0),
                   "P/FFO": (1.0, 200.0), "EV/EBITDA": (0.5, 200.0),
                   "EV/EBITDA_Adj": (0.5, 200.0), "EV/Sales": (0.05, 100.0),
                   "P/B_Ratio": (0.05, 100.0)}
    groups = defaultdict(list)
    _val_rows = list(raw.get("valuation") or [])
    _series = raw.get("valuation_series") or {}
    if isinstance(_series, dict):
        for _met, _pts in _series.items():
            if isinstance(_pts, dict):
                _val_rows += [{"metric": _met, "DATE": _d, "value": _v}
                              for _d, _v in _pts.items()]
            elif isinstance(_pts, list):
                _val_rows += [{"metric": _met, "DATE": _p[0], "value": _p[1]}
                              for _p in _pts if isinstance(_p, (list, tuple)) and len(_p) == 2]
    for r in _val_rows:
        met = r.get("metric") or r.get("METRIC")
        if met in ("Market_Cap", "Market Cap"):
            continue
        v = r.get("value") if r.get("value") is not None else r.get("VALUE")
        dt = r.get("DATE") or r.get("date")
        if v is not None:
            try:
                _fv = float(str(v).strip().replace(",", "").rstrip("xX"))
            except (TypeError, ValueError):
                warnings.append(
                    "valuation row for %s carries %r, which is not a number — that point is "
                    "SKIPPED. The MCP returns this for a metric it cannot compute on a given "
                    "date; if many points read this way the average will be thin and the "
                    "history guard below will say so."
                    % (met or "an unnamed metric", v))
                continue
            if dt is None or str(dt).strip() == "":
                warnings.append(
                    "valuation row for %s (value %r) has no DATE — that point is SKIPPED. The "
                    "date orders the series and selects the current multiple, so an undated "
                    "point cannot be placed. Re-run get_valuation and list the saved reply "
                    "under replies.valuation." % (met or "an unnamed metric", v))
                continue
            _lo, _hi = _VAL_BOUNDS.get(met, (None, None))
            if _lo is not None and not (_lo <= abs(_fv) <= _hi):
                warnings.append(
                    f"VALUATION UNIT CHECK: {met} = {_fv:,.4g}x is outside the plausible range "
                    f"{_lo}x-{_hi}x and has been SUPPRESSED. This is a currency mismatch, not a "
                    f"market fact: get_valuation divides a listing-currency price by "
                    f"reporting-currency earnings. Verify the basis before quoting a multiple.")
                continue
            groups[met].append((dt, _fv))
    val_stats = {}
    for met, pts in groups.items():
        pts.sort()
        val_stats[met] = {"current": pts[-1][1], "avg5y": mean(v for _, v in pts), "n": len(pts),
                          "current_date": str(pts[-1][0])[:10]}
        _span_days = 0
        if len(pts) > 1:
            try:
                import datetime as _dt
                _d0 = _dt.date.fromisoformat(str(pts[0][0])[:10])
                _d1 = _dt.date.fromisoformat(str(pts[-1][0])[:10])
                _span_days = (_d1 - _d0).days
            except (ValueError, TypeError):
                _span_days = 0
        val_stats[met]["span_days"] = _span_days
        _expected = max(4, round(_span_days / 30.44)) if _span_days else len(pts)
        _multiyear = _span_days >= 900
        _partial_floor = 48 if _multiyear else 16
        _suppress_floor = 8
        val_stats[met]["thin"] = len(pts) < _suppress_floor
        _cur = pts[-1][1]
        _signs = {(1 if v > 0 else -1 if v < 0 else 0) for _, v in pts}
        val_stats[met]["not_meaningful"] = isinstance(_cur, (int, float)) and _cur <= 0
        val_stats[met]["sign_mixed"] = len(_signs - {0}) > 1
        if val_stats[met]["not_meaningful"]:
            warnings.append(
                f"{met} is {_cur:,.4g}x, which is not a multiple: the denominator is "
                f"negative. The sheet prints n/a with the reason rather than a number, and "
                f"quotes no premium or discount against it.")
        if val_stats[met]["sign_mixed"]:
            warnings.append(
                f"valuation history for {met} CROSSES ZERO ({len(pts)} points) — the average "
                f"is an artifact of where the denominator changed sign, not an average "
                f"multiple, and has been SUPPRESSED.")
        if _multiyear and _expected and len(pts) < 0.6 * _expected:
            warnings.append(f"SPARSE valuation history for {met}: {len(pts)} points across "
                            f"~{_expected} months — the average is taken over whichever "
                            "months reported, not a continuous series. Verify before quoting "
                            "the premium/(discount).")
        if len(pts) < _partial_floor:
            warnings.append(f"valuation history for {met} has only {len(pts)} points — the sheet labels the average with the window it actually covers, not 5Y")
        if len(pts) < _suppress_floor:
            warnings.append(f"valuation history for {met} has only {len(pts)} points — "
                            f"history average SUPPRESSED on the sheet (below {_suppress_floor}-point floor)")

    def avg_window(met):
        d = (val_stats.get(met) or {}).get("span_days") or 0
        if d <= 0:
            return "Avg"
        yrs = d / 365.25
        if yrs >= 1.5:
            return "%dY Avg" % round(yrs)
        months = max(1, round(d / 30.44))
        return "%dM Avg" % months

    def pick(adj_name, gaap_name):
        if adj_name in val_stats:
            return adj_name, "Adj"
        if gaap_name in val_stats:
            return gaap_name, "GAAP"
        return None, None

    pe_key, pe_basis = pick("P/E_Adj_Ratio", "P/E_Ratio")
    ev_key, ev_basis = pick("EV/EBITDA_Adj", "EV/EBITDA")

    def vs(met, key, dp=2):
        if met not in val_stats:
            return None
        if key == "avg5y" and (val_stats[met].get("thin")
                               or val_stats[met].get("sign_mixed")
                               or val_stats[met].get("not_meaningful")):
            return None
        if key == "current" and val_stats[met].get("not_meaningful"):
            return None
        _v = val_stats[met][key]
        return _v if dp is None else _xrf(_v, dp)

    def not_meaningful(met):
        return bool(met and (val_stats.get(met) or {}).get("not_meaningful"))

    def mult_slot(label, cur, avg, met, window_key=None):
        if not_meaningful(met):
            _raw = (val_stats.get(met) or {}).get("current")
            return {"label": label, "current": "n/a",
                    "context": f"negative {met.replace('_Ratio', '').replace('_Adj', ' (Adj)')}"
                               f" ({_raw:,.4g}x) — not a multiple"}
        return {"label": label, "current": fmt_x(cur) if cur else "—",
                "context": f"{avg_window(window_key or met)} {fmt_x(avg)} ({prem(cur, avg)})"
                           if avg else "—"}

    def prem(cur_v, base_v):
        if cur_v is None or base_v in (None, 0):
            return None
        return fmt_pct((cur_v / base_v - 1) * 100.0)

    pe, pe_avg = (vs(pe_key, "current"), vs(pe_key, "avg5y")) if pe_key else (None, None)
    ev_eb, ev_eb_avg = (vs(ev_key, "current"), vs(ev_key, "avg5y")) if ev_key else (None, None)
    ev_s, ev_s_avg = vs("EV/Sales", "current"), vs("EV/Sales", "avg5y")
    pb, pb_avg = vs("P/B_Ratio", "current"), vs("P/B_Ratio", "avg5y")
    dy_raw = vs("Dividend_Yield", "current", None)
    _dy_stale_days = None
    if dy_raw is not None:
        _dy_date = (val_stats.get("Dividend_Yield") or {}).get("current_date")
        _px_date = str(mkt.get("price_date") or "")[:10]
        try:
            import datetime as _dtm
            _dy_stale_days = (_dtm.date.fromisoformat(_px_date)
                              - _dtm.date.fromisoformat(_dy_date)).days
        except (ValueError, TypeError):
            _dy_stale_days = None
        if _dy_stale_days is not None and _dy_stale_days > DIV_YIELD_MAX_LAG_DAYS:
            warnings.append(
                "STALE DIVIDEND YIELD: the newest Dividend_Yield point is %s, %d days before "
                "the %s price this sheet is priced at, so it is not a current yield and the "
                "slot is DROPPED (SKILL.md 13: omitted, not estimated). This is the signature "
                "of an issuer that does not pay a dividend, or stopped: the series ends and "
                "its last value keeps looking current. If the company does pay, supply "
                "market.dividend_annual and the slot is computed from that instead."
                % (_dy_date, _dy_stale_days, _px_date))
            dy_raw = None
    div_yield_pct = (dy_raw * 100 if dy_raw is not None and dy_raw < 1 else dy_raw)

    mv = (master.get("val_multiples") or {})
    master_pe_adj = None
    if master.get("fins") is not None and mv.get("primary"):
        master_pe_adj = "Adj" if "Adj" in str(mv.get("primary", "")) else "GAAP"
    prim = str(mv.get("primary", ""))
    is_pe_primary = ("P/E" in prim or "P / NTM E" in prim) and not any(x in prim for x in ("BV", "Book", "EBITDA", "EBIT", "Revenue", "Sales"))
    if master_pe_adj and pe_basis and is_pe_primary and master_pe_adj != pe_basis:
        warnings.append(f"BASIS MISMATCH: master prescribes {master_pe_adj} P/E but the fetched series is {pe_basis} — refetch the other variant")

    def _cur_sym(v):
        s = str(v or "").strip()
        return _ISO_SYM.get(s, _ISO_SYM.get(s.upper(), s)) if s not in ("GBp", "GBX", "GBx") else "GBp"
    _rep_sym = meta.get("currency_symbol", "$")
    if meta.get("price_currency"):
        _px_sym = _cur_sym(meta.get("price_currency"))
    else:
        _px_sym = "$"
        if _cur_sym(_rep_sym) != "$":
            warnings.append(
                f"PRICE CURRENCY MISSING: the financials are in {_rep_sym} but meta.price_currency "
                f"is not set, so the price prints with the default \"$\". List the get_market_data "
                f"price reply under replies.price and re-run; the price is "
                f"never stamped with the reporting currency's symbol.")
    _dual = _px_sym != _cur_sym(_rep_sym)
    if meta.get("price_currency") and _dual:
        warnings.append(
            f"DUAL CURRENCY: financials are in {_rep_sym} and the listing is in {_px_sym}. The "
            f"price prints in {_px_sym}, the financials in {_rep_sym}, and market cap and the "
            f"multiples as InSync returns them; nothing is converted.")
    def ps_ctx(key):
        _e = fwd.get(key) or {}
        if not isinstance(_e.get("value"), (int, float)):
            warnings.append(f"{_ps_lbl} {key[:3].upper()} consensus ({_ps_code}) not supplied — the "
                            f"box shows a dash; EPS is never substituted on this sector (SKILL.md 6.5)")
            return "—"
        _v = eps_ctx(key, "")
        if _e.get("growth") is None:
            return _v
        if key == "fy1_eps":
            _b = f"FY{str(_fy0p)[-2:]}A" if _fwd_base.get(key) == "A" else f"FY{str(_fy0p)[-2:]} est."
        else:
            _b = f"FY{str(fy1)[-2:]}E"
        return f"{_v} vs {_b}"

    def eps_ctx(key, suffix=" Est"):
        _e = fwd.get(key) or {}
        _v = _e.get("value")
        if not isinstance(_v, (int, float)):
            if _e:
                warnings.append(
                    "%s: the consensus row exists but its VALUE is not a number (%r), so the "
                    "figure renders as a dash. Re-run get_estimates for that period; do not "
                    "hand-fill it." % (key, _v))
            return "—"
        return fmt_kpi(_v, (1.0, ""), meta.get('currency_symbol', '$')) + suffix

    price, fds = mkt.get("price"), mkt.get("fds_millions")
    _mcap_calc = False
    if isinstance(mkt.get("market_cap"), (int, float)) and mkt["market_cap"] > 0:
        mcap_b = mkt["market_cap"] / 1000.0
        _mcap_sym = _cur_sym(mkt.get("market_cap_currency")) or _rep_sym
    elif not _dual:
        mcap_b = price * fds / 1000.0 if (price and fds) else None
        _mcap_sym = _px_sym
        _mcap_calc = bool(mcap_b)
        if _mcap_calc:
            warnings.append("MARKET CAP CALCULATED: InSync returned no Market_Cap, so the box shows "
                            "price x diluted shares and is labelled (calc.). Fetch Market_Cap to print "
                            "InSync's own figure.")
    else:
        mcap_b, _mcap_sym = None, _rep_sym
        warnings.append(
            f"MARKET CAP NOT SHOWN: the price ({_px_sym}) and the financials ({_rep_sym}) differ in "
            f"currency, so price x shares is not a market cap. The box prints —. Fix: "
            f"Fetch Market_Cap from get_valuation, "
            f"list its reply under replies.market_cap and re-run.")
    if mcap_b is None and not _dual:
        warnings.append("MARKET CAP NOT SHOWN: InSync returned no Market_Cap and price x diluted "
                        "shares cannot be worked out (no diluted share count), so the box prints —.")
    eps_g1 = fwd.get("fy1_eps", {}).get("growth")

    PEG_MIN, PEG_MAX = 0.1, 10.0
    peg, peg_note = None, None
    if pe and eps_g1 is not None and not _ps_code:
        if eps_g1 <= 0:
            peg_note = ("negative FY%s EPS growth (%s) — PEG is not a ratio"
                        % (fy1[-2:], fmt_pct(eps_g1))) if eps_g1 < 0 else \
                       ("FY%s EPS growth is zero — no denominator" % fy1[-2:])
            warnings.append(
                "PEG SUPPRESSED: FY%s consensus EPS growth is %s, so P/E divided by it is "
                "not a PEG — it is a negative number (or a division by zero) with no "
                "interpretation. The slot prints n/a with the reason. Do NOT quote a PEG for "
                "this issuer; quote the P/E and describe the earnings direction in words."
                % (fy1[-2:], fmt_pct(eps_g1)))
        else:
            _peg_raw = pe / (_xrf(eps_g1, 1) or eps_g1)
            _peg_shown = _xrf(_peg_raw, 2)
            if _peg_shown < PEG_MIN or _peg_raw > PEG_MAX:
                _why = ("above" if _peg_raw > PEG_MAX else "below")
                peg_note = ("PEG %s from FY%s EPS growth of %s — not a usable denominator"
                            % ((_xr(_peg_raw, 2) + "x" if _peg_raw >= 0.005 else "under 0.01x"),
                               fy1[-2:], fmt_pct(eps_g1, signed=False)))
                warnings.append(
                    "PEG SUPPRESSED: P/E %.1fx over FY%s EPS growth of %s gives %.4gx, %s the "
                    "%.1f-%.0fx bound. At either end the ratio is set by the size of the "
                    "denominator rather than by the valuation: near zero growth it explodes, "
                    "and at very high growth it collapses to a figure that prints as 0.0x. "
                    "Both are usually a base effect in the growth rate. The slot prints n/a "
                    "with the reason — this is a data condition and NOT a QC failure, so the "
                    "run continues. Quote the P/E and the growth rate separately instead."
                    % (pe, fy1[-2:], fmt_pct(eps_g1, signed=False), _peg_raw, _why,
                       PEG_MIN, PEG_MAX))
            else:
                peg = _peg_raw
    _px, _hi = r1_levels(price, mkt.get("week52_high"), guard=1.0)
    pos_high = (_px / _hi - 1) * 100 if (price and mkt.get("week52_high")) else None
    eps_g2 = fwd.get("fy2_eps", {}).get("growth")
    _mcap_box = {"label": "MARKET CAP (CALC.)" if _mcap_calc else "MARKET CAP", "value": "—",
                 "context": f"{fmt_kpi((fds or 0) * 1e6, kpi_scale((fds or 0) * 1e6))} shares"}
    if mcap_b:
        _mc_sym = unit_mark(_mcap_sym)
        _mc_abs = mcap_b * 1e9
        _bu = (money_unit["letter"] if (money_unit and money_unit["mark"] == _mc_sym
                                        and unit_fits([_mc_abs], money_unit["letter"]))
               else size_letter(_mc_abs))
        _mcap_box["value"] = fmt_kpi(_mc_abs, (UNIT_DIV[_bu], _bu), _mc_sym, dp=UNIT_DP[_bu])
        _mcap_box["prose"] = fmt_kpi(_mc_abs, kpi_scale(_mc_abs), _mc_sym)
    _si_rec = short_interest(raw, meta, warnings)
    _px_val = f"{_px_sym}{_sep(_xr(price, 2))}"
    market_snapshot = [
        {"label": "PRICE", "value": _px_val,
         "context": f"as of {mkt.get('price_date', 'n/a')}"},
        _mcap_box,
        {"label": "52W POSITION", "value": fmt_pct(pos_high) if pos_high is not None else ("n/a" if _no_range else "—"),
         "context": (f"H {_px_sym}{_sep(_xr(mkt['week52_high'], 2))} / L {_px_sym}{_sep(_xr(mkt['week52_low'], 2))}"
                     if not _no_range else "52W range n/a")},
        {"label": "NEXT EARNINGS", "value": meta["next_earnings"]["date"],
         "context": meta["next_earnings"]["period"]},
        {"label": f"FY{fy1[-2:]}E {_ps_lbl or 'EPS'} Gr", "value": fmt_pct(eps_g1) if eps_g1 is not None else "—",
         "context": ps_ctx("fy1_eps") if _ps_code else eps_ctx("fy1_eps")},
        {"label": f"FY{fy2[-2:]}E {_ps_lbl or 'EPS'} Gr", "value": fmt_pct(eps_g2) if eps_g2 is not None else "—",
         "context": ps_ctx("fy2_eps") if _ps_code else eps_ctx("fy2_eps")},
    ]

    valuation_metrics = [
        mult_slot(f"NTM P/E ({pe_basis})" if pe_basis else "NTM P/E", pe, pe_avg, pe_key),
        mult_slot(f"NTM EV/EBITDA ({ev_basis})" if ev_basis else "NTM EV/EBITDA",
                  ev_eb, ev_eb_avg, ev_key),
        mult_slot("NTM EV/Sales", ev_s, ev_s_avg, "EV/Sales"),
        {"label": "PEG (NTM)",
         "current": "n/a" if peg_note else (fmt_x(peg) if peg else "—"),
         "context": peg_note or (f"FY{fy1[-2:]}E EPS Gr: {fmt_pct(eps_g1, signed=False)}"
                                 if eps_g1 else "—")},
    ]
    for _cv in (profile.get("computed_valuation") or []):
        _code, _lbl = _cv.get("per_share_code"), _cv.get("label", "computed")
        _r = ann_row(_code, fy1) if _code else None
        _ps = parse_value(_r.get("VALUE"))[0] if _r else None
        if _ps and price and _ps > 0:
            valuation_metrics.insert(0, {
                "label": f"{_lbl} (FY{str(fy1)[-2:]}E)",
                "current": fmt_x(price / _ps),
                "context": f"FY{str(fy1)[-2:]}E {_lbl.split('/')[-1]}/sh "
                           f"{meta.get('currency_symbol', '$')}{_sep(_xr(_ps, 2))} consensus"})
        else:
            warnings.append(
                f"{_lbl} SUPPRESSED: the '{meta.get('industry')}' profile asks for it, but "
                f"{'the FY' + str(fy1) + ' consensus for ' + str(_code) + ' was not supplied' if not _ps else 'the per-share figure is not positive'}. "
                f"It is the headline multiple for this sector — fetch {_code} in the "
                f"estimates_annual call and re-run, or the sheet leads on a lesser metric.")

    _nq_dupes_fy1 = (meta.get("next_quarter") is not None
                     and str(meta.get("next_quarter")) == str(meta.get("fy1")))
    if nq_eps and _nq_dupes_fy1:
        warnings.append(
            f"annual filer: forward EPS slot suppressed — its label ({meta.get('fy1')}) would "
            f"duplicate the FY{str(fy1)[-2:]}E EPS box in the market snapshot while showing a "
            f"different consensus series (estimates_next_quarter vs estimates_annual)")
    elif nq_eps:
        v, _ = parse_value(nq_eps.get("VALUE"))
        g = nq_eps.get("YOY_GROWTH")
        if isinstance(v, (int, float)):
            valuation_metrics.append({"label": f"{meta.get('next_quarter','NQ')}E {_ps_lbl or 'EPS'}",
                                      "current": fmt_kpi(v, (1.0, ""), meta.get('currency_symbol', '$')),
                                      "context": f"{fmt_growth_str(g, signed=False)} YoY" if g else "—"})
        else:
            warnings.append(
                "next-quarter EPS: the consensus row exists but its VALUE is not a number "
                "(%r), so the slot is omitted rather than printed empty. Re-run get_estimates "
                "for %s." % (nq_eps.get("VALUE"), meta.get("next_quarter", "the next period")))
    _optional = []
    if pb is not None:
        _optional.append({"label": "P/B (NTM)", "current": fmt_x(pb),
                          "context": f"{avg_window('P/B_Ratio')} {fmt_x(pb_avg)} "
                                     f"({prem(pb, pb_avg)})"
                          if pb_avg else "—"})
    if div_yield_pct is not None:
        _optional.append({"label": "Div Yield", "current": f"{_xr(div_yield_pct, pct_dp(div_yield_pct))}%",
                          "context": "from MCP Dividend_Yield series"})
    elif (div := mkt.get("dividend_annual")) and price:
        _optional.append({"label": "Div Yield", "current": f"{_xr(div / price * 100, pct_dp(div / price * 100))}%",
                                  "context": "computed from annualized dividend"})
    elif div_yield_pct is None and not mkt.get("dividend_annual") and _dy_stale_days is None:
        warnings.append("no dividend yield source supplied — slot omitted (do NOT estimate it)")

    rev_est, _ = parse_value(est_q.get("IS_P_101", {}).get("VALUE"))
    _eps_printed = [c_ for c_ in fin_codes if c_ in ("IS_S_643", "IS_P_128", "IS_P_127")
                    and (vals.get(c_) or (None, None))[0] is not None]
    _eps_code = next((c_ for c_ in _eps_printed if c_ != "IS_P_127"), None) \
        or (_eps_printed[0] if _eps_printed else None)
    eps_act = vals[_eps_code][0] if _eps_code else None
    eps_est = parse_value(est_q.get(_eps_code, {}).get("VALUE"))[0] if _eps_code else None
    signals = {
        "pct_below_52w_high": _xrf((_hi - _px) / _hi * 100, 1) if (_hi and _px is not None) else None,
        "pct_above_52w_low": (_xrf(yoy(*r1_levels(price, mkt.get("week52_low"), guard=1.0)), 1)
                              if yoy(*r1_levels(price, mkt.get("week52_low"), guard=1.0)) is not None
                              else None),
        "revenue_beat_musd": _xrf(rev_c - rev_est, 2) if (rev_c and rev_est) else None,
        "revenue_beat_pct": _xrf(yoy(rev_c, rev_est), 1) if (rev_c and rev_est and rev_est > 0) else None,
        "eps_actual_vs_est": [eps_act, eps_est] if eps_est is not None else [eps_act, None],
    }

    comparable_companies = []
    PEER_MULT_MIN, PEER_MULT_MAX = 0.0, 200.0

    PEER_MULT_FLOOR = {"pe": 1.0, "ev": 0.5, "es": 0.05, "pb": 0.05}
    _FLOOR_BY_LABEL = {"P/E": "pe", "EV/EBITDA": "ev", "EV/Sales": "es", "P/B": "pb"}

    def in_bound(x, met=None):
        lo = PEER_MULT_FLOOR.get(met, PEER_MULT_MIN)
        if isinstance(x, (int, float)) and lo < x < PEER_MULT_MAX:
            return x
        return None

    def sane_mult(x, who, what):
        _met = _FLOOR_BY_LABEL.get(what)
        if isinstance(x, (int, float)) and in_bound(x, _met) is None:
            _lo = PEER_MULT_FLOOR.get(_met, PEER_MULT_MIN)
            if x <= 0:
                _why = ("A negative multiple means the denominator is negative (a loss), not "
                        "that the stock is cheap.")
            elif x < _lo:
                _why = ("A small POSITIVE multiple below the floor is usually a CURRENCY "
                        "SCALE error — GBpence quoted against GBP earnings is a factor of "
                        "100. Check the peer's listing currency before re-supplying it.")
            else:
                _why = ("A multiple this large is usually a near-zero denominator rather "
                        "than a valuation.")
            warnings.append(f"peer {who}: {what} {_xr(x, 1)}x outside the {_lo:g}-"
                            f"{PEER_MULT_MAX:.0f}x sanity bound for {what} — discarded from "
                            f"the table, the rank and the peer median. {_why}")
            return None
        return x

    def fmt_mult(x):
        return f"{_xr(x, 2)}x" if isinstance(x, (int, float)) and x is not None else "—"

    GROWTH_MAX = 1000.0

    def sane_growth(v, who):
        if isinstance(v, (int, float)) and abs(v) > GROWTH_MAX:
            warnings.append(
                f"{who}: revenue growth of {_xrs(v, 1, sep=True)}% is beyond the {GROWTH_MAX:,.0f}% "
                f"plausibility bound — this is a base effect, not a growth rate (a near-zero "
                f"prior-year figure). The cell prints n/m and the row takes no growth rank, "
                f"so it cannot win a comparison it does not support.")
            return None
        return v
    _SUPPRESS_BASIS = {"P/E": "pe", "P/E_Ratio": "pe", "P/E_Adj_Ratio": "pe",
                       "EV/EBITDA": "ev", "EV/EBITDA_Adj": "ev", "EV/Sales": "es",
                       "P/B": "pb", "P/B_Ratio": "pb"}
    _suppressed = profile.get("suppress_valuation", [])
    _sup_bases = {_SUPPRESS_BASIS[m] for m in _suppressed if m in _SUPPRESS_BASIS}
    _unmapped_sup = [m for m in _suppressed if m not in _SUPPRESS_BASIS and m != "PEG"]
    if _unmapped_sup:
        warnings.append(
            f"sector profile suppresses {', '.join(_unmapped_sup)}, which is dropped from the "
            "valuation slots but is NOT a peer-table basis this build knows how to remove. "
            "Add it to _SUPPRESS_BASIS in compute_tearsheet.py or the comp table and the "
            "valuation strip will disagree.")

    def keep(basis, v):
        return None if basis in _sup_bases else v

    _PEER_MULT_KEYS = (("pe", "P/E"), ("ev_ebitda", "EV/EBITDA"),
                       ("ev_sales", "EV/Sales"), ("pb", "P/B"))

    def _coerce_peer_mult(v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None, None
        if isinstance(v, bool):
            return None, "a boolean is not a multiple"
        if isinstance(v, (int, float)):
            return v, None
        if isinstance(v, str):
            s = v.strip().replace(",", "")
            if s[-1:] in ("x", "X"):
                s = s[:-1].strip()
            try:
                return float(s), None
            except ValueError:
                if v.strip().startswith("~"):
                    return None, ("a '~' approximation belongs in the *_approx key (§7.8), "
                                  "not in this one")
                return None, "not a number"
        return None, "%s is not a multiple" % type(v).__name__

    _peers_in = []
    for _p in raw.get("peers") or []:
        if _p.get("is_target"):
            _peers_in.append(_p)
            continue
        _p = dict(_p)
        for _k, _what in _PEER_MULT_KEYS:
            if _k not in _p:
                continue
            _num, _why = _coerce_peer_mult(_p[_k])
            if _why is not None:
                warnings.append(
                    "peer %s: %s is %r — %s. Dropped from the cell, the rank and the peer "
                    "median, so the median is taken over one fewer company. Supply it as a "
                    "raw number (§7.8) or omit the key."
                    % (_p.get("name", "?"), _what, _p[_k], _why))
                _p[_k] = None
            elif _num is not None and not isinstance(_p[_k], (int, float)):
                warnings.append(
                    "peer %s: %s arrived as the string %r and was read as %g. §7.8 asks for "
                    "raw numbers — the script does all rounding. Through 7.2.19 a quoted "
                    "multiple was discarded from the cell, the rank AND the peer median with "
                    "no warning, which moved the headline figure."
                    % (_p.get("name", "?"), _what, _p[_k], _num))
                _p[_k] = _num
            else:
                _p[_k] = _num
        _unav = _p.get("unavailable")
        _p["_unavail"] = set()
        if isinstance(_unav, dict):
            for _k, _why in _unav.items():
                if _k not in UNAVAILABLE_KEYS:
                    warnings.append("peer %s: unavailable key %r is not one of %s - ignored"
                                    % (_p.get("name", "?"), _k, ", ".join(UNAVAILABLE_KEYS)))
                    continue
                _p[_k] = None
                _p["_unavail"].add(_k)
            if _p["_unavail"]:
                warnings.append(
                    "UNAVAILABLE: peer %s - %s refused by InSync (%s). Printed as '%s', left out "
                    "of the rank and the peer median. Say so in the delivery message."
                    % (_p.get("name", "?"), ", ".join(sorted(_p["_unavail"])),
                       ", ".join(sorted({str(_unav[k]) for k in _p["_unavail"]})), UNAVAILABLE))
        _es_, _eb_ = _p.get("ev_sales"), _p.get("ev_ebitda")
        if (isinstance(_es_, (int, float)) and isinstance(_eb_, (int, float))
                and _es_ > 0 and _eb_ > 0 and _es_ / _eb_ > 1):
            warnings.append(
                "IMPOSSIBLE MULTIPLE: peer %s EV/EBITDA %sx is below its EV/Sales %sx, which "
                "would make EBITDA larger than revenue. EV/EBITDA dropped from the cell, the "
                "rank and the peer median."
                % (_p.get("name", "?"), _xr(_eb_, 2), _xr(_es_, 2)))
            _p["ev_ebitda"] = None
        _peers_in.append(_p)

    _tgt_growth_raw = yoy(*r1_levels(rev_c, rev_p, 1.0, 1e3, 0 if abs(rev_c or 0) >= 1 else 2))
    _tgt_growth_ok = sane_growth(_tgt_growth_raw, "target revenue growth")
    _tgt_growth_cell = (
        NOT_MEANINGFUL if (growth_reason(rev_c, rev_p) is not None
                           or (_tgt_growth_raw is not None and _tgt_growth_ok is None))
        else (fmt_pct(_tgt_growth_raw) or "—"))
    for p_ in _peers_in:
        if p_.get("is_target"):
            row = {"name": p_["name"], "pe": fmt_mult(keep("pe", in_bound(pe, "pe"))),
                   "ev_ebitda": fmt_mult(keep("ev", in_bound(ev_eb, "ev"))),
                   "ev_sales": fmt_mult(keep("es", in_bound(ev_s, "es"))),
                   "pb": fmt_mult(keep("pb", in_bound(pb, "pb"))),
                   "rev_growth": _tgt_growth_cell, "is_target": True}
        else:
            _pe_raw = sane_mult(p_.get("pe"), p_["name"], "P/E") if "pe" not in _sup_bases else None
            _ev_raw = sane_mult(p_.get("ev_ebitda"), p_["name"], "EV/EBITDA") if "ev" not in _sup_bases else None
            _es_raw = sane_mult(p_.get("ev_sales"), p_["name"], "EV/Sales") if "es" not in _sup_bases else None
            _pb_raw = sane_mult(p_.get("pb"), p_["name"], "P/B") if "pb" not in _sup_bases else None
            pe_v = keep("pe", p_.get("pe_approx")) if p_.get("pe_approx") else fmt_mult(_pe_raw)
            ev_v = keep("ev", p_.get("ev_ebitda_approx")) if p_.get("ev_ebitda_approx") else fmt_mult(_ev_raw)
            es_v = keep("es", p_.get("ev_sales_approx")) if p_.get("ev_sales_approx") else fmt_mult(_es_raw)
            pb_v = keep("pb", p_.get("pb_approx")) if p_.get("pb_approx") else fmt_mult(_pb_raw)
            pe_v, ev_v, es_v, pb_v = (v if v else "—" for v in (pe_v, ev_v, es_v, pb_v))
            for ap in ("pe_approx", "ev_ebitda_approx", "ev_sales_approx", "pb_approx"):
                if p_.get(ap) and not str(p_[ap]).startswith("~"):
                    warnings.append(f"peer {p_['name']}: {ap} must start with '~' - flagged")
            try:
                _g_raw = (float(str(p_.get("rev_growth")).rstrip("%"))
                          if p_.get("rev_growth") is not None else None)
            except ValueError:
                _g_raw = None
            _g_cell = ("n/m" if (_g_raw is not None and sane_growth(_g_raw, "peer " + p_["name"]) is None)
                       else fmt_growth_str(p_.get("rev_growth")))
            row = {"name": p_["name"], "pe": pe_v, "ev_ebitda": ev_v, "ev_sales": es_v,
                   "pb": pb_v, "rev_growth": _g_cell, "is_target": False}
            for _k in p_.get("_unavail") or ():
                row[_k] = UNAVAILABLE
        comparable_companies.append(row)
    if comparable_companies and sum(1 for r in comparable_companies if r["is_target"]) != 1:
        warnings.append("peers: exactly one row must have is_target true")
    _PEER_EMPTY = ("—", "-", "–", "", None, "n/a", "n/m", UNAVAILABLE)
    peer_no_data = bool(raw.get("peers")) and not any(
        r.get(k) not in _PEER_EMPTY for r in comparable_companies if not r["is_target"]
        for k in ("pe", "ev_ebitda", "ev_sales", "pb", "rev_growth"))
    if peer_no_data:
        warnings.append("PEER DATA: no peer returned any figure, so the PEER COMPS table prints "
                        "one line, 'No comparable peer data in InSync'. Say so in the delivery message.")
    peer_fx_note = peer_fx_notes(raw.get("peer_conversion"), raw.get("peer_fetch"))

    peer_median_note = None
    if comparable_companies:
        raws = []
        for p_ in _peers_in:
            if p_.get("is_target"):
                g = _tgt_growth_ok
                raws.append({"name": p_["name"], "is_target": True,
                             "pe": keep("pe", in_bound(pe, "pe")),
                             "ev": keep("ev", in_bound(ev_eb, "ev")),
                             "es": keep("es", in_bound(ev_s, "es")),
                             "pb": keep("pb", in_bound(pb, "pb")), "g": g})
            else:
                try:
                    g = float(str(p_.get("rev_growth")).rstrip("%")) if p_.get("rev_growth") is not None else None
                except ValueError:
                    g = None
                if isinstance(g, (int, float)) and abs(g) > GROWTH_MAX:
                    g = None
                raws.append({"name": p_["name"], "is_target": False,
                             "pe": keep("pe", in_bound(p_.get("pe"), "pe")),
                             "ev": keep("ev", in_bound(p_.get("ev_ebitda"), "ev")),
                             "es": keep("es", in_bound(p_.get("ev_sales"), "es")),
                             "pb": keep("pb", in_bound(p_.get("pb"), "pb")),
                             "g": g})
        if [r["name"] for r in raws] != [r["name"] for r in comparable_companies]:
            warnings.append(
                "PEER PASS MISALIGNED: the ranking pass and the table pass produced different "
                "company orders, so rank letters would be attached to the wrong rows. This is "
                "a compute_tearsheet.py bug, not a data problem — do not deliver this sheet.")
        def ranks(key, reverse):
            vals_ = sorted([r[key] for r in raws if r[key] is not None], reverse=reverse)
            return {v: i + 1 for i, v in enumerate(vals_)}, len(vals_)
        g_rank, g_n = ranks("g", True)
        pe_rank, pe_n = ranks("pe", False)
        ev_rank, ev_n = ranks("ev", False)
        es_rank, es_n = ranks("es", False)
        pb_rank, pb_n = ranks("pb", False)
        _bases = [("G", g_rank, g_n, "g"), ("P", pe_rank, pe_n, "pe"),
                  ("E", ev_rank, ev_n, "ev"), ("S", es_rank, es_n, "es"),
                  ("B", pb_rank, pb_n, "pb")]
        for row, r_ in zip(comparable_companies, raws):
            parts = []
            for _ltr, _map, _n, _key in _bases:
                if _n < 2:
                    continue
                parts.append(f"{_ltr}{_map[r_[_key]]}" if r_[_key] is not None else f"{_ltr}–")
            row["rank"] = "·".join(parts)

        def median_of(vals):
            s = sorted(vals)
            return s[len(s) // 2] if len(s) % 2 else sum(s[len(s)//2-1:len(s)//2+1]) / 2
        for _key, _own, _name in (("pe", pe, "P/E"), ("ev", ev_eb, "EV/EBITDA"),
                                  ("es", ev_s, "EV/Sales"), ("pb", pb, "P/B")):
            if _key in _sup_bases:
                continue
            _peers = [r[_key] for r in raws
                      if not r.get("is_target") and r[_key] is not None]
            _own_ok = in_bound(_own, _key)
            if len(_peers) >= 2 and _own_ok:
                _med = median_of(_peers)
                peer_median_note = {
                    "label": f"vs Peer Median ({_name})",
                    "current": prem(_own_ok, _xrf(_med, 2)) or "—",
                    "context": f"{_name} prem/(disc) to median {fmt_x(_med)} "
                               f"of {len(_peers)} peers"}
                break
        else:
            warnings.append(
                "PEER MEDIAN SUPPRESSED: on none of P/E, EV/EBITDA, EV/Sales or P/B do at "
                "least two peers AND the target all carry a value inside the "
                f"{PEER_MULT_MIN:.0f}-{PEER_MULT_MAX:.0f}x bound. The comp table still shows "
                "revenue growth, which is the comparison that remains meaningful. Do NOT "
                "quote a relative valuation for this issuer from this sheet.")
    for _pref in profile.get("prefer_valuation", []):
        if _pref not in val_stats:
            warnings.append(f"sector profile expects {_pref} for {meta.get('industry')} but the "
                            f"series was not fetched — re-issue get_valuation with {_pref} in "
                            "`metrics`; it is the primary multiple for this sector.")
    if _suppressed:
        def _is_suppressed(label):
            for m in _suppressed:
                if (label.startswith(f"NTM {m}")
                        or label == m
                        or label.startswith(f"{m} (")):
                    return True
            return False
        _before = len(valuation_metrics)
        valuation_metrics = [v for v in valuation_metrics if not _is_suppressed(v["label"])]
        warnings.append(
            f"sector profile suppressed valuation metrics: {', '.join(_suppressed)} "
            f"({_before - len(valuation_metrics)} slot(s) removed; not analytically "
            f"appropriate for {meta.get('industry')})")
    _blank = ("", "-", "–", "—", None, "n/a")
    _empty_slots = [v for v in valuation_metrics
                    if str(v.get("current") or "").strip() in _blank
                    and str(v.get("context") or "").strip() in _blank]
    if _empty_slots:
        valuation_metrics = [v for v in valuation_metrics if v not in _empty_slots]
        warnings.append(
            "%d valuation slot(s) carried no value AND no context and were dropped from the "
            "strip (%s). They are genuinely unavailable for this issuer — nothing was "
            "estimated — but an empty row must not take space a real comparison needs."
            % (len(_empty_slots), ", ".join(v["label"] for v in _empty_slots)))
    if peer_median_note:
        _optional.append(peer_median_note)
    _dropped_for_room = []
    for _slot in _optional:
        if len(valuation_metrics) < 6:
            valuation_metrics.append(_slot)
        else:
            _dropped_for_room.append(_slot["label"])
    if _dropped_for_room:
        warnings.append(
            "valuation strip full at 6 slots — %s did not fit and %s dropped. The fill order "
            "is declared in compute_tearsheet.py (P/B, Div Yield, then the peer median); if "
            "one of these matters more for this issuer than a slot that did fit, say so in "
            "the delivery message."
            % (", ".join(_dropped_for_room),
               "was" if len(_dropped_for_room) == 1 else "were"))

    qc = []
    def check(name, ok):
        qc.append({"check": name, "pass": bool(ok)})
        if not ok:
            warnings.append(f"QC FAIL: {name}")

    _dupes, _seen = [], {}
    for _r in raw.get("actuals") or []:
        _k = (_r.get("LTCODE"), norm_period(_r.get("FISCALPERIOD")))
        _v = str(_r.get("VALUE"))
        if _k in _seen and _seen[_k] != _v:
            _dupes.append((_k[0], _k[1], _seen[_k], _v))
        _seen[_k] = _v
    check("no conflicting duplicate actuals rows", not _dupes)
    for _c, _p, _a, _b in _dupes[:6]:
        warnings.append(
            f"CONFLICTING DUPLICATE: actuals carries {_c} for {_p} twice with different "
            f"values ({_a!r} then {_b!r}). The LAST one is what the sheet uses, so the figure "
            f"may be wrong. Do NOT guess: re-run get_actuals for that code and period and "
            f"list one reply. A restated period (R- prefix) normalises to the same key as the "
            f"original, so keep only the row you mean to report.")
    _NEVER_NEGATIVE = ("IS_P_101",)
    _negs = []
    for _code in _NEVER_NEGATIVE:
        _v = parse_value((cur.get(_code) or {}).get("VALUE"))[0]
        if isinstance(_v, (int, float)) and _v < 0:
            _negs.append((_code, (cur.get(_code) or {}).get("VALUE")))
    check("no negative value in a line that cannot be negative", not _negs)
    for _code, _rawv in _negs:
        warnings.append(
            f"NEGATIVE {_code}: the MCP returned {_rawv!r} for a line that cannot be "
            f"negative. The sheet prints it as given and every derived figure (Y/Y, margins, "
            f"the column unit) is computed from it, so they are all wrong. Re-run get_actuals "
            f"for this code; do not hand-correct the sign.")
    if not _no_range:
        check("price within 52W range",
              mkt["week52_low"] * 0.99 <= price <= mkt["week52_high"] * 1.01 if price else False)
    check("market cap positive where shown (InSync Market_Cap, else price x FDS)",
          mcap_b is None or mcap_b > 0)
    check("no out-of-bound PEG reached the payload",
          peg is None or (_xrf(peg, 2) >= PEG_MIN and peg <= PEG_MAX))
    check("gross profit not above revenue (GP/Rev at most 100%)",
          (not (rev_c and gp_c)) or gp_c < 0 or gp_c / rev_c <= 1)
    check("no discarded peer multiple reached a rank or the peer median",
          all(all(r[_b] is None
                  or (isinstance(r[_b], (int, float)) and not isinstance(r[_b], bool)
                      and PEER_MULT_MIN < r[_b] < PEER_MULT_MAX)
                  for _b in ("pe", "ev", "es", "pb"))
              for r in (raws if comparable_companies else [])))
    if not _no_range:
        check("52W low < high", mkt["week52_low"] < mkt["week52_high"])
    check("FY2 vs FY1 estimate periods distinct", fy1 != fy2)
    mcp_yoy = None
    for r_ in raw.get("actuals", []):
        if r_.get("LTCODE") == "IS_P_101" and norm_period(r_.get("FISCALPERIOD")) == norm_period(lq) and r_.get("YOY_GROWTH"):
            try:
                mcp_yoy = float(str(r_["YOY_GROWTH"]).rstrip("%"))
            except ValueError:
                pass
    _own_yoy = yoy(rev_c, rev_p)
    check("revenue YoY matches MCP YOY_GROWTH (±0.5pp)",
          mcp_yoy is None or _own_yoy is None or abs(_own_yoy - mcp_yoy) < 0.5)
    if mcp_yoy is not None and _own_yoy is None:
        warnings.append(
            "QC NOT COMPARABLE: the MCP supplied a revenue YOY_GROWTH of %+.1f%% but this run "
            "could not compute its own rate to check it against — the prior-year revenue row "
            "is missing, zero or negative (prior=%r, latest=%r). Check meta.prior_year_quarter "
            "and the actuals rows; the MCP tags restated periods 'R-2Q25' (SKILL.md 6.4). The "
            "sheet still builds, and the Y/Y cell says n/m or a dash rather than a number."
            % (mcp_yoy, rev_p, rev_c))
    if mcp_yoy is None:
        warnings.append(
            "QC NOT RUN: the revenue Y/Y cross-check needs YOY_GROWTH on the latest-quarter "
            "IS_P_101 actuals row and none was supplied, so the computed growth rate was "
            "compared against nothing. the narrow get_actuals call returns the field - list its reply "
            "under replies.actuals (SKILL.md 6.4) and this becomes a real check on the sheet's headline growth "
            "figure. It is counted as a pass above only because there was nothing to compare.")
    _ebitda_margin_testable = (ev_s is not None and ev_eb is not None
                               and ev_s > 0 and ev_eb > 0)
    check("implied EBITDA margin (EV/Sales ÷ EV/EBITDA) within 0-100%",
          (not _ebitda_margin_testable) or (0 < ev_s / ev_eb < 1))

    _leaks = []
    if _sup_bases:
        _label_of = {"pe": "P/E", "ev": "EV/EBITDA", "es": "EV/Sales", "pb": "P/B"}
        _field_of = {"pe": "pe", "ev": "ev_ebitda", "es": "ev_sales", "pb": "pb"}
        for _b in sorted(_sup_bases):
            if peer_median_note and f"({_label_of[_b]})" in peer_median_note["label"]:
                _leaks.append(f"{_label_of[_b]} is the peer-median basis")
            if any(r.get(_field_of[_b]) not in (None, "", "—")
                   for r in comparable_companies):
                _leaks.append(f"{_label_of[_b]} has a value in the peer table")
    check("no sector-suppressed metric reaches the peer table, a rank or the peer median"
          + (f" (leaked: {'; '.join(_leaks)})" if _leaks else ""),
          not _leaks)

    def _loose_date(s):
        import datetime as _d
        t = str(s or "").strip().replace(",", " ")
        t = " ".join(t.split())
        for fmt in ("%Y-%m-%d", "%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y"):
            try:
                return _d.datetime.strptime(t, fmt).date()
            except ValueError:
                pass
        return None

    _ne = (meta.get("next_earnings") or {}).get("date")
    _ne_d, _prep_d = _loose_date(_ne), _loose_date(meta.get("prepared_date"))
    if _ne_d and _prep_d and _ne_d < _prep_d:
        _late = (_prep_d - _ne_d).days
        warnings.append(
            f"INGESTION LAG: the NEXT earnings date on this sheet ({_ne}) is {_late} day(s) "
            f"BEFORE the prepared date ({meta.get('prepared_date')}), so that call has already "
            f"happened. The company has most likely reported a period newer than "
            f"{meta.get('latest_fiscal_quarter')}, which is what this whole sheet is built on. "
            f"Every figure here can be internally consistent and still be the WRONG QUARTER. "
            f"Re-run search_tickerid and get_call_date before delivering; if the resolved "
            f"period really is the newest one, the calendar is stale and worth reporting.")
    elif _ne and not _ne_d:
        warnings.append(
            f"next_earnings.date {_ne!r} could not be parsed, so the ingestion-lag check did "
            f"not run. Write it as 'Oct 14, 2026' or '2026-10-14'.")

    all_est_rows = (raw.get("estimates_annual") or []) + (raw.get("estimates_quarter") or []) + (raw.get("estimates_next_quarter") or [])
    est_dates = [r.get("UPDATEDATE") for r in all_est_rows if r.get("UPDATEDATE")]
    broker_counts = [r.get("BROKERCOUNT") for r in all_est_rows if isinstance(r.get("BROKERCOUNT"), int)]
    min_brokers = min(broker_counts) if broker_counts else None
    if min_brokers is not None and min_brokers < 3:
        warnings.append(f"THIN CONSENSUS: minimum broker count across estimates is {min_brokers} — internal only; never print broker counts or coverage depth")
    val_dates = sorted(pts[-1][0] for pts in groups.values()) if groups else []
    qend = next((r.get("QUARTERENDDATE") for r in raw.get("actuals", []) if r.get("QUARTERENDDATE")), None)
    provenance = (f"Data as of: price {mkt.get('price_date', 'n/a')} | actuals {lq}"
                  + (f" (qtr end {qend})" if qend else "")
                  + " (company reports via InSync MCP)"
                  + (f" | consensus updated {max(est_dates)}" if est_dates
                     else " | consensus date not reported" if broker_counts
                     else " | quarter consensus unavailable")
                  + (f" | valuation as of {val_dates[-1]}" if val_dates else "")
                  + (f" | multiples basis: P/E {pe_basis or 'n/a'}, EV/EBITDA {ev_basis or 'n/a'}")
                  + (f" | short interest as of {_si_rec['as_of']} (FINRA)" if _si_rec.get("as_of") else "")
                  + " | Source: InSync MCP")

    _mt = meta.get("match_type")
    if _mt:
        _score, _amb = meta.get("score"), meta.get("ambiguous")
        provenance += (f" | identity: {_mt}"
                       + (f" (score {_score})" if _score is not None else "")
                       + (" AMBIGUOUS" if _amb else ""))
        _idmiss = [k for k, v in (("score", _score), ("ambiguous", _amb)) if v is None]
        if _idmiss:
            warnings.append(
                f"IDENTITY INCOMPLETE: meta.match_type was captured but {' and '.join(_idmiss)} "
                f"{'was' if len(_idmiss) == 1 else 'were'} not (SKILL.md 6.1). Capture all three "
                f"from search_tickerid so the footer and this check can say how sure the match is.")
        if _mt not in ("exact_ticker", "exact_company"):
            warnings.append(
                f"IDENTITY NOT EXACT: search_tickerid returned match_type '{_mt}'"
                + (f" at score {_score}" if _score is not None else "")
                + ". A similarity match can return a DIFFERENT issuer at status: success — "
                  "scores above 99 have done so. Confirm the company, ticker and period in "
                  "the masthead are the ones you asked for before delivering, and say in the "
                  "response how the company was resolved.")
        if _amb:
            warnings.append(
                "IDENTITY AMBIGUOUS: search_tickerid reported more than one candidate for "
                "this query. Re-resolve with an exact ticker rather than a name.")

    out = {
        "computed_by": f"company-tearsheet-skill v{SKILL_VERSION} / compute_tearsheet.py — all figures deterministic; LLM merges prose only",
        "money_unit": money_unit,
        "key_financials": key_financials,
        "operational_kpis": operational_kpis,
        "kpi_universe": raw.get("kpi_universe", []),
        "kpi_basis": kpi_basis,
        "market_snapshot": market_snapshot,
        "short_interest": _si_rec,
        "top_line": top_line(_px_val, _si_rec),
        "valuation_metrics": valuation_metrics,
        "comparable_companies": comparable_companies,
        **({"peer_fx_note": peer_fx_note} if peer_fx_note else {}),
        **({"peer_no_data": True} if peer_no_data else {}),
        "provenance": provenance,
        "master_context": ({"val_preference": master.get("val_multiples"),
                            "master_peers": master.get("peers"),
                            "classification": master.get("classification")} if master else None),
        "forward_estimates": fwd,
        "signals": signals,
        "min_fin_rows": profile.get("min_fin_rows", MIN_FIN_ROWS),
        "qc": {"passed": sum(1 for c in qc if c["pass"]),
               "failed": sum(1 for c in qc if not c["pass"]),
               "failed_checks": [c["check"] for c in qc if not c["pass"]]},
        "warnings": warnings,
    }
    json.dump(out, open(out_path, "w", encoding="utf-8"), indent=2)

    import os, datetime
    manifest = {
        "skill": "company-tearsheet-skill",
        "engine": f"company-tearsheet-skill v{SKILL_VERSION} / compute_tearsheet.py",
        "run_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "input": os.path.abspath(raw_path),
        "output": os.path.abspath(out_path),
        "ticker": meta.get("ticker"),
        "periods": {"latest": lq, "prior_year": pq, "fy1": fy1, "fy2": fy2},
        "codes_in_actuals": sorted(set(cur) | set(pri)),
        "kpis_requested": [k["ltcode"] for k in raw.get("kpis", [])],
        "rows": {"key_financials": len(key_financials), "operational_kpis": len(operational_kpis),
                 "valuation_metrics": len(valuation_metrics)},
        "omissions_and_warnings": warnings,
        "qc": {"checks": qc, "passed": sum(1 for c in qc if c["pass"]), "failed": sum(1 for c in qc if not c["pass"])},
    }
    mpath = os.path.join(os.path.dirname(os.path.abspath(out_path)) or ".", "run_manifest.json")
    json.dump(manifest, open(mpath, "w", encoding="utf-8"), indent=2)

    _qc_failed = [c["check"] for c in qc if not c["pass"]]
    _head = ("OK" if not _qc_failed
             else "QC FAILED — DO NOT DELIVER")
    print(f"{_head} — computed {len(key_financials)} financial rows, "
          f"{len(operational_kpis)} KPIs, {len(valuation_metrics)} valuation slots; "
          f"{len(warnings)} warning(s)")
    print(f"Manifest: {mpath}")
    for w in warnings:
        print(f"  WARN: {w}")

    if _undeclared_polarity:
        _seen, _uniq = set(), []
        for _c, _n in _undeclared_polarity:
            if _c not in _seen:
                _seen.add(_c)
                _uniq.append(f"{_c} ({_n})" if _n else _c)
        _graded = len(operational_kpis) + len(key_financials)
        print(f"  POLARITY NOT DECLARED — {len(_uniq)} of {_graded} graded row(s) were graded "
              f"higher-is-better by DEFAULT, not by declaration: {', '.join(_uniq)}")
        print("    Any cost or efficiency metric in that list is being graded BACKWARDS. "
              "Declare it under the sector's lower_is_better_codes in "
              "assets/sector_profiles.json — never by widening a name regex.")

    if _qc_failed:
        print()
        print("QC FAILURE — %d check(s) failed, so Step 1 did NOT succeed:" % len(_qc_failed))
        for c in _qc_failed:
            print("   FAILED: %s" % c)
        print("A failed QC check means a figure the sheet would print is wrong or cannot be "
              "trusted, and this script cannot know which input is the right one. Read the "
              "QC FAIL warnings above, fix raw_data.json, and re-run Step 1. Do NOT run "
              "Step 2 on this computed.json — merge_payload.py will refuse it — and do not "
              "deliver anything built from it.")
        return 1
    return 0


SELFTEST_SECTIONS = ["key_financials", "operational_kpis", "market_snapshot",
                     "valuation_metrics", "forward_estimates", "signals",
                     "comparable_companies", "warnings", "min_fin_rows", "provenance"]


def selftest(regen=False):
    import os, tempfile
    here = os.path.dirname(os.path.abspath(__file__))
    fixture = os.path.join(here, "tests", "fixture_raw.json")
    expected_path = os.path.join(here, "tests", "expected_computed.json")
    if not (os.path.exists(fixture) and os.path.exists(expected_path)):
        print("SELF-TEST SKIPPED: references/tests/fixture_raw.json or references/tests/expected_computed.json missing")
        sys.exit(2)

    def run_one(raw_path):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "computed.json")
            main(raw_path, out)
            return json.load(open(out, encoding="utf-8")), json.load(open(os.path.join(td, "run_manifest.json"), encoding="utf-8"))

    PARSE_CASES = [
        ("1.5T", (1500000.0, "M")),
        ("2T", (2000000.0, "M")),
        ("3.4B", (3400.0, "M")),
        ("125.5M", (125.5, "M")),
        ("-4.2B", (-4200.0, "M")),
        ("$1.5T", (1500000.0, "M")),
        ("-$4.2B", (-4200.0, "M")),
        ("1,250.5M", (1250.5, "M")),
        ("12.4%", (12.4, "%")),
        ("-3.1%", (-3.1, "%")),
        ("500K", (0.5, "M")),
        ("500k", (0.5, "M")),
        ("$1,500,000.0K", (1500.0, "M")),
        ("42", (42.0, "raw")),
        ("4.72", (4.72, "raw")),
        ("not a number", (None, None)),
        ("", (None, None)),
    ]
    pfails = ["parse_value(%r) = %r, expected %r" % (s, parse_value(s), want)
              for s, want in PARSE_CASES if parse_value(s) != want]
    if pfails:
        print("SELF-TEST FAILED: the value parser is wrong:")
        for m in pfails:
            print("   " + m)
        sys.exit(1)

    PERIOD_CASES = [
        ("2Q26",    "2Q26"),
        ("1H26",    "1H26"),
        ("2H26",    "2H26"),
        ("2026",    "2026"),
        ("R-2Q25",  "2Q25"),
        ("R1-2025", "2025"),
        ("R2-3Q25", "3Q25"),
        ("R-1H26",  "1H26"),
        (" r-2q25 ", "2Q25"),
    ]
    nfails = ["norm_period(%r) = %r, expected %r" % (s, norm_period(s), want)
              for s, want in PERIOD_CASES if norm_period(s) != want]
    if nfails:
        print("SELF-TEST FAILED: the period normaliser is wrong "
              "(every Y/Y cell for a restated period depends on it):")
        for m in nfails:
            print("   " + m)
        sys.exit(1)

    _idt = []
    _base = json.load(open(fixture, encoding="utf-8"))
    for _inject, _want_in, _want_warn in [
        (None,                                              None,                  False),
        ({"match_type": "exact_ticker", "score": 100},       "identity: exact_ticker (score 100)", False),
        ({"match_type": "exact_company", "score": 100},      "identity: exact_company (score 100)", False),
        ({"match_type": "fuzzy", "score": 99.14},            "identity: fuzzy (score 99.14)",       True),
        ({"match_type": "fuzzy", "score": 98.5, "ambiguous": True},
                                                             "identity: fuzzy (score 98.5) AMBIGUOUS", True),
    ]:
        _raw = json.loads(json.dumps(_base))
        if _inject:
            _raw.setdefault("meta", {}).update(_inject)
        with tempfile.TemporaryDirectory() as _td:
            _rp = os.path.join(_td, "raw.json")
            json.dump(_raw, open(_rp, "w", encoding="utf-8", newline="\n"))
            _got = run_one(_rp)[0]
        _prov = _got.get("provenance", "")
        _warned = any(w.startswith("IDENTITY NOT EXACT") for w in _got.get("warnings", []))
        if _want_in is None:
            if "identity:" in _prov:
                _idt.append("no match_type supplied, yet provenance carries an identity clause "
                            "— the stamp is not conditional and every frozen file will churn")
            if _got.get("warnings") != run_one(fixture)[0].get("warnings"):
                _idt.append("the absent-match_type path changed `warnings`; it must not, "
                            "because warnings is a frozen section")
        else:
            if _want_in not in _prov:
                _idt.append("expected %r in the provenance line, got: %s" % (_want_in, _prov))
            if _warned != _want_warn:
                _idt.append("match_type %r: IDENTITY NOT EXACT warning was %s, expected %s"
                            % (_inject.get("match_type"), _warned, _want_warn))
    if _idt:
        print("SELF-TEST FAILED: the identity stamp is wrong (no fixture covers this path, "
              "so these assertions are its only coverage):")
        for m in _idt:
            print("   " + m)
        sys.exit(1)

    problems = []

    got, _mf = run_one(fixture)
    exp = json.load(open(expected_path, encoding="utf-8"))
    fails = [s for s in SELFTEST_SECTIONS if got.get(s) != exp.get(s)]
    if regen and fails:
        exp.update({s: got.get(s) for s in SELFTEST_SECTIONS})
        json.dump(exp, open(expected_path, "w", encoding="utf-8", newline="\n"), indent=2)
        print(f"REGEN: tests/expected_computed.json ({', '.join(fails)})")
    elif fails:
        problems.append("tests/fixture_raw.json: sections differ from frozen "
                        "expectations: %s" % ", ".join(fails))

    reg_dir = os.path.join(here, "tests", "regression")
    exp_dir = os.path.join(reg_dir, "expected")
    ran, regenerated = 0, []
    if os.path.isdir(reg_dir):
        if regen:
            os.makedirs(exp_dir, exist_ok=True)
        for fn in sorted(os.listdir(reg_dir)):
            if not fn.endswith(".json"):
                continue
            got2, mf = run_one(os.path.join(reg_dir, fn))
            snapshot = {s: got2.get(s) for s in SELFTEST_SECTIONS}
            ep = os.path.join(exp_dir, fn)
            if regen:
                before = json.load(open(ep, encoding="utf-8")) if os.path.exists(ep) else None
                if before != snapshot:
                    regenerated.append(fn)
                json.dump(snapshot, open(ep, "w", encoding="utf-8", newline="\n"), indent=2)
            elif not os.path.exists(ep):
                problems.append(f"{fn}: no frozen output at tests/regression/expected/{fn}. "
                                f"Run --regen, read the diff, commit it.")
            else:
                frozen = json.load(open(ep, encoding="utf-8"))
                missing = sorted(set(frozen) - set(SELFTEST_SECTIONS))
                extra = sorted(set(SELFTEST_SECTIONS) - set(frozen))
                if missing or extra:
                    problems.append(
                        "%s: freezes sections this run does not compare (%s) or omits sections "
                        "it should (%s). SELFTEST_SECTIONS was changed; run --regen and read "
                        "the diff." % (fn, ", ".join(missing) or "-", ", ".join(extra) or "-"))
                diff = [s for s in SELFTEST_SECTIONS
                        if snapshot.get(s) != frozen.get(s)]
                if diff:
                    problems.append(f"{fn}: differs from its frozen output in "
                                    f"{', '.join(diff)}. If the change is intended, run "
                                    f"--regen and read the diff.")
            if mf["qc"]["failed"] > 0:
                bad = [c["check"] for c in mf["qc"]["checks"] if not c["pass"]]
                problems.append(f"{fn}: QC failures: {', '.join(bad)}")
            ran += 1
        if not regen:
            _orphans = sorted(fn for fn in os.listdir(exp_dir)
                              if fn.endswith(".json")
                              and not os.path.exists(os.path.join(reg_dir, fn))) \
                       if os.path.isdir(exp_dir) else []
            if _orphans:
                problems.append(
                    "%d frozen file(s) under tests/regression/expected/ have no fixture: %s. "
                    "A fixture was deleted or renamed, so that path is no longer tested. "
                    "Restore the fixture, or delete the frozen file deliberately if the "
                    "coverage is genuinely being dropped."
                    % (len(_orphans), ", ".join(_orphans)))
    if regen:
        print(f"REGEN COMPLETE: {ran} fixtures frozen; "
              f"{len(regenerated)} changed{': ' + ', '.join(regenerated) if regenerated else ''}")
        print("Read the diff before committing. A frozen file regenerated without being read "
              "is not a test.")
        return

    if problems:
        print("SELF-TEST FAILED — %d problem(s) across %d regression fixture(s) + the LLY "
              "fixture:" % (len(problems), ran))
        for p_ in problems:
            print("   " + p_)
        sys.exit(1)
    print(f"SELF-TEST PASSED: frozen LLY fixture exact; {ran} regression fixtures match their "
          f"frozen output section-by-section, zero QC failures")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        selftest()
    elif len(sys.argv) == 2 and sys.argv[1] == "--regen":
        selftest(regen=True)
    elif len(sys.argv) == 3:
        sys.exit(main(sys.argv[1], sys.argv[2]) or 0)
    else:
        print(__doc__)
        sys.exit(1)
