"""money_unit.py - the house unit rule: the unit InSync returns most (references/house-format.md).

Shared by build_computed.py (printed levels for R1, tile text), render_packet.py and fmt.py
(table cells and headers), check_contract.py, compute.py and validate_packet.py, so the unit a
check assumes is the unit the page prints. Python standard library only.

Money ($M basis in packet_computed.json): ONE unit per report - the most common magnitude letter
(k, M, B, T) among the money values the report's tables print; a tie goes to the smaller unit. k
and M print whole, B and T at 2 dp. A money row whose values would print as 0 in that unit, or
would need more than 9 digits before the decimal point, keeps its OWN most common letter, shown on
the row name. A peer table (several companies) counts across that table alone.

Per-share / per-unit / counts ('$', '$3', 'k' = thousands, '#B' = billions): one letter per row,
the row's most common letter ('' = none), 2 dp, shown on the row name.

raw_mcp.json carries numbers, not InSync's strings, so a value's letter is InSync's own size rule
on the full value: |v| >= 1e12 T, >= 1e9 B, >= 1e6 M, >= 1e3 k, else none.
"""
from decimal import Decimal, ROUND_HALF_UP, Context

ORDER = ['', 'k', 'M', 'B', 'T']
DIV_M = {'k': 1e-3, 'M': 1.0, 'B': 1e3, 'T': 1e6}
DIV_ABS = {'': 1.0, 'k': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}
PER_FACTOR = {'$': 1.0, '$3': 1.0, 'k': 1e3, '#B': 1e9}
MINUS = '−'
MAX_DIGITS = 9


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float('inf')


def letter_abs(v):
    a = abs(v)
    for d, l in ((1e12, 'T'), (1e9, 'B'), (1e6, 'M'), (1e3, 'k')):
        if a >= d:
            return l
    return ''


def letter_m(v):
    """The letter of a money value on the $M basis; under 1,000 counts as k."""
    return letter_abs(v * 1e6) or 'k'


def most_common(letters, default='M'):
    n = {}
    for l in letters:
        if l in ORDER:
            n[l] = n.get(l, 0) + 1
    if not n:
        return default
    top = max(n.values())
    return next(l for l in ORDER if n.get(l) == top)


def money_dp(u):
    return 2 if u in ('B', 'T') else 0


def fixed(x, d):
    s = '{:f}'.format(Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-int(d)), rounding=ROUND_HALF_UP,
                                                         context=Context(prec=60)))
    return s[1:] if s.startswith('-') else s


def group(s):
    head, dot, tail = s.partition('.')
    out = ''
    while len(head) > 3:
        out = ',' + head[-3:] + out
        head = head[:-3]
    return head + out + dot + tail


def _text(scaled, d):
    body = group(fixed(abs(scaled), d))
    return (MINUS + body) if (scaled < 0 and float(body.replace(',', '')) != 0) else body


def money_text(v, u):
    """A money table cell: plain number in the unit (k/M whole, B/T 2 dp)."""
    return _text(v / DIV_M[u], money_dp(u))


def row_unit(vals, company):
    """(unit, own) for one money row or one box: the company unit unless a value would print as 0
    or need more than 9 digits before the decimal point; then the row's own most common letter."""
    nums = [v for v in vals if is_num(v)]
    d = DIV_M[company]
    dp = money_dp(company)
    if not any((v != 0 and float(fixed(v / d, dp)) == 0) or float(fixed(abs(v) / d, dp)) >= 10 ** MAX_DIGITS
               for v in nums):
        return company, False
    own = most_common([letter_m(v) for v in nums if v != 0], company)
    return own, own != company


def per_letter(vals, fmt):
    """The letter of a per-share / per-unit / count row: its most common letter ('' = none)."""
    f = PER_FACTOR.get(fmt, 1.0)
    return most_common([letter_abs(v * f) for v in vals if is_num(v) and v != 0], '')


def per_text(v, fmt, letter):
    """A per-share / per-unit / count cell: plain number at 2 dp in the row's letter."""
    return _text(v * PER_FACTOR.get(fmt, 1.0) / DIV_ABS.get(letter, 1.0), 2)


def shown_money(v, u):
    """A money level as printed, back on the $M basis."""
    return float(fixed(v / DIV_M[u], money_dp(u))) * (-1 if v < 0 else 1) * DIV_M[u]


def shown_per(v, fmt, letter):
    """A per-share / count level as printed (2 dp in its letter), back in the stored unit."""
    f = PER_FACTOR.get(fmt, 1.0)
    d = DIV_ABS.get(letter, 1.0)
    return float(fixed(v * f / d, 2)) * (-1 if v < 0 else 1) * d / f


def mark(ccy_mark, u):
    """A money unit mark: '₩T', '$M', 'IDR M' (ccy_mark already carries the ISO code's space)."""
    return ccy_mark + u


def per_mark(fmt, letter, ccy_mark):
    """The per-share / count mark on a row name: '₩ k', '$', 'IDR k' (currency); 'k', 'B' (count)."""
    if fmt in ('$', '$3'):
        return ccy_mark.strip() + ((' ' + letter) if letter else '')
    return letter


def _vals(o, keys):
    return [o.get(k) for k in keys] if isinstance(o, dict) else []


def company_unit(C):
    """The report's money unit: the most common letter among the money values its tables print
    (the spine rows of the financial summary, segments, segment profit, money KPIs, the kept
    dispersion and revision rows, money guided items). Default M."""
    meta = C.get('meta') or {}
    hist = meta.get('hist') if isinstance(meta.get('hist'), list) else []
    QK = list(hist) + [meta.get('target')]
    GK = QK + [meta.get('next_q'), meta.get('fy_prev'), meta.get('fy0'), meta.get('fy1')]
    vals = []
    spine = {s.get('code') for s in (C.get('spine') or []) if isinstance(s, dict)}
    for r in C.get('model') or []:
        if isinstance(r, dict) and r.get('fmt') == '$M' and (not spine or r.get('code') in spine):
            vals += _vals(r.get('cells'), GK)
    for grp in ('segments', 'seg_ebit'):
        for r in C.get(grp) or []:
            if isinstance(r, dict):
                vals += _vals(r.get('cells'), QK)
    for r in C.get('kpis') or []:
        if isinstance(r, dict) and r.get('fmt') == '$M':
            vals += _vals(r.get('cells'), QK)
    keep = C.get('disp_keep')
    for r in C.get('dispersion') or []:
        if isinstance(r, dict) and r.get('fmt') == '$M' and (not isinstance(keep, list) or r.get('code') in keep):
            vals += _vals(r, ('mean', 'min', 'max'))
    keep = C.get('rev_keep')
    rk = [c.get('key') for c in (C.get('rev_cols') or []) if isinstance(c, dict)]
    for r in C.get('revisions') or []:
        if isinstance(r, dict) and r.get('fmt') == '$M' and (not isinstance(keep, list) or r.get('ltcode') in keep):
            vals += _vals(r, rk)
    for r in C.get('guide_vs_cons') or []:
        if isinstance(r, dict) and r.get('unit') == '$M':
            vals += _vals(r, ('lo', 'hi', 'cons'))
    return most_common([letter_m(v) for v in vals if is_num(v) and v != 0], 'M')
