"""
revision_common.py - shared by prepare_revisions.py, build_revision_xlsx.py and
references/sanity_check.py, so the three can never disagree on these settings or formats.
"""
import datetime
import json
import math
import os
import re
from decimal import Decimal, ROUND_HALF_UP

from jscompat import _bad_const, _pint, js_to_fixed
from toon_reply import _content_blocks, load_reply_text

VERSION = "2.5.16"

STRICT_DEFAULT = True
_env = os.environ.get("REV_STRICT")
STRICT_CHECKS = True if _env == "1" else False if _env == "0" else STRICT_DEFAULT


def load_reply(text):
    """A saved InSync reply as the JSON reply's structure: JSON read exactly as before, else TOON
    (InSync's text format), or a saved list of MCP text blocks. ValueError when it is neither,
    including JSON text cut short, which would otherwise read as one TOON word."""
    t = (text[1:] if text.startswith("\ufeff") else text).strip()
    try:
        obj = json.loads(t, parse_constant=_bad_const, parse_int=_pint)
    except (ValueError, RecursionError) as e:
        if t[:1] == "{" or (t[:1] == "[" and not re.match(r"\[\d+", t)):
            raise ValueError("broken JSON (%s)" % e)
        obj = load_reply_text(t)
        if not isinstance(obj, (dict, list)):
            raise ValueError("not a reply: no keys or rows")
        return obj
    inner = _content_blocks(obj)
    if inner is None:
        return obj
    return load_reply(inner) if isinstance(inner, str) else inner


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


def cut_short(doc):
    """(rows found, meta.row_count) for every result in a saved reply that holds fewer rows than its own meta.row_count."""
    out, st = [], [doc]
    while st:
        x = st.pop()
        if isinstance(x, dict):
            m = x.get("meta")
            want = m.get("row_count") if isinstance(m, dict) else None
            if "data" in x and isinstance(want, int) and not isinstance(want, bool):
                got = _rows_in(x["data"])
                if got < want:
                    out.append((got, want))
            st.extend(v for v in x.values() if isinstance(v, (dict, list)))
        elif isinstance(x, list):
            st.extend(v for v in x if isinstance(v, (dict, list)))
    return out


def cur_sym(t):
    return "$" if (t is None or t == "$" or t == "USD" or t == "US$") else t


def hu_fixed(x, d=0):
    x = float(x)
    if not math.isfinite(x):
        return js_to_fixed(x, d)
    q = Decimal(repr(x)).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)
    return format(abs(q) if q == 0 else q, "f")


class MoneyFmt:

    def __init__(self, sym=None):
        sym = sym or "$"
        self.sym = sym
        code = bool(re.match(r"^[A-Z]", sym))
        self.unitHeader = "$M" if sym == "$" else (sym + " M" if code else sym + "M")
        self.deltaHeader = ("Δ$ since print" if sym == "$" else
                            ("Δ " + sym + " since print" if code else "Δ" + sym + " since print"))

    def unit_header(self, letter="M"):
        """Evidence-table unit label for a magnitude letter (k, M, B or T; house unit rule): "$B", "CNY M", "₩T"."""
        return self.unitHeader[:-1] + (letter if letter in ("k", "M", "B", "T") else "M")

    def _amt(self, a):
        a = abs(a)
        if a >= 999999.995:
            return self.sym + hu_fixed(a / 1e6, 2) + "T"
        if a >= 999.995:
            return self.sym + hu_fixed(a / 1000, 2) + "B"
        return self.sym + hu_fixed(a, 2) + "M"

    def signed(self, v):
        if v is None:
            return "n/a"
        t = self._amt(v)
        return t if t == self.sym + "0.00M" else ("+" if v >= 0 else "−") + t

    def level(self, v):
        if v is None:
            return "n/a"
        t = self._amt(v)
        return ("−" if v < 0 and t != self.sym + "0.00M" else "") + t

    def perShare(self, v):
        if v is None:
            return "n/a"
        from jscompat import js_number
        t = hu_fixed(js_number(v), 2)
        return ("−" + self.sym + t[1:]) if t.startswith("-") else self.sym + t


def money_fmt(sym=None):
    return MoneyFmt(sym)


_US_PLACES = {"US", "USA", "U.S.", "U.S.A.", "UNITED STATES", "UNITED STATES OF AMERICA"}
_MONS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_PX_SYM = {"USD": "$", "US$": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "INR": "₹", "KRW": "₩", "HKD": "HK$"}


def _low(o, key):
    for k, v in o.items():
        if str(k).lower() == key:
            return v
    return None


def _dicts(o):
    stack = [o]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            yield x
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)


def _iso(v):
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(v if v is not None else "").strip())
    return m.group(0) if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31 else None


def _num(v, pct=False):
    if v is None or isinstance(v, bool) or str(v).strip() == "":
        return None
    s = str(v).replace(",", "").strip()
    if pct:
        s = s.replace("%", "").strip()
    try:
        x = float(s)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _tid_is(o, tid):
    t = _low(o, "ticker_id")
    return t is not None and str(t).strip() == str(tid)


def company_is_us(docs, tid):
    """True/False from the saved company lookup's country (else its region); None when unknown."""
    for o in _dicts(docs):
        if not _tid_is(o, tid) or (_low(o, "region") is None and _low(o, "country") is None):
            continue
        for v in (_low(o, "country"), _low(o, "region")):
            s = str(v if v is not None else "").strip().upper()
            if not s:
                continue
            if s in _US_PLACES:
                return True
            if s in ("NORTH AMERICA", "AMERICAS"):
                continue
            return False
    return None


def top_close(docs, tid, prepared, max_age=10):
    """Newest company close from the saved price replies, in its trading currency; None when none is within max_age days of prepared."""
    best = None
    for o in _dicts(docs):
        if _low(o, "adjusted_close") is None and _low(o, "close") is None:
            continue
        d = _iso(_low(o, "date"))
        if not d or not _tid_is(o, tid):
            continue
        v = _num(_low(o, "adjusted_close"))
        if v is None:
            v = _num(_low(o, "close"))
        if v is None or v <= 0:
            continue
        if best is None or d > best[0]:
            best = (d, v, str(_low(o, "currency") or "").strip().upper())
    if best is None:
        return None
    pd = _iso(prepared)
    if pd:
        age = (datetime.date.fromisoformat(pd) - datetime.date.fromisoformat(best[0])).days
        if age > max_age:
            return None
    sym = _PX_SYM.get(best[2], best[2] + " ") if best[2] else "$"
    ip, fp = hu_fixed(best[1], 2).split(".")
    return {"date": best[0], "currency": best[2] or None, "text": "%s%s.%s" % (sym, format(int(ip), ","), fp)}


def top_short_interest(docs, tid, is_us):
    """Days to cover (and % of float for a US company) from the newest settlement_date row; None when unusable."""
    rows = [o for o in _dicts(docs) if _iso(_low(o, "settlement_date"))
            and (_low(o, "ticker_id") is None or _tid_is(o, tid))]
    if not rows:
        return None
    r = max(rows, key=lambda o: _iso(_low(o, "settlement_date")))
    d = _iso(_low(r, "settlement_date"))
    days = _num(_low(r, "days_to_cover"), True)
    if days is None:
        return None
    pct = _num(_low(r, "pct_shares_outstanding"), True)
    body = hu_fixed(days, 1) + " days"
    if pct is not None and is_us is not False:
        body += " / " + hu_fixed(pct, 2) + "% of float"
    y, m, dd = d.split("-")
    return {"settlementDate": d, "text": "%s (as of %s %d, %s)" % (body, _MONS[int(m) - 1], int(dd), y)}


def top_line(docs, tid, prepared):
    """{close, si} for the Last Close / Short Interest line, or None when neither part is usable."""
    us = company_is_us(docs, tid)
    c = top_close(docs, tid, prepared)
    s = top_short_interest(docs, tid, us)
    if not c and not s:
        return None
    return {"close": c["text"] if c else None, "closeDate": c["date"] if c else None,
            "si": s["text"] if s else None, "siDate": s["settlementDate"] if s else None,
            "us": us}


def top_line_text(tl):
    """The line as printed: "Last Close: $351.18 · Short Interest: 2.8 days / 0.98% of float (as of Nov 13, 2026)"."""
    if not isinstance(tl, dict):
        return ""
    parts = []
    if tl.get("close"):
        parts.append("Last Close: " + tl["close"])
    if tl.get("si"):
        parts.append("Short Interest: " + tl["si"])
    return " · ".join(parts)
