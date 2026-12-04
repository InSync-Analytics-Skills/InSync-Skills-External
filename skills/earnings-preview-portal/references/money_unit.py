"""money_unit.py - the house unit rule: the unit InSync returns most (references/money-units.md).

Shared by compute_portal.py (decides every unit, writes it to computed.json) and render_docx.py
(prints what compute decided), so the two cannot drift.

Money: ONE unit per company per report - the most common magnitude letter (k, M, B, T) among the
money values the report prints; a tie goes to the smaller unit. k and M print whole, B and T at
2 dp. A money row whose values would print as 0 in that unit, or would need more than 9 digits
before the decimal point, keeps its OWN most common letter, shown on the row name.
Per-share / per-unit / count rows: one letter per row (the row's most common letter, '' = none),
2 dp, shown on the row name.

Money values are on compute's internal $M basis; per-share and count values are absolute.
"""
from decimal import Decimal, ROUND_HALF_UP, Context

ORDER = ['', 'k', 'M', 'B', 'T']
DIV_M = {'k': 1e-3, 'M': 1.0, 'B': 1e3, 'T': 1e6}
DIV_ABS = {'': 1.0, 'k': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}
MINUS = '−'
MAX_DIGITS = 9


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float('inf'), float('-inf'))


def letter_abs(v):
    """InSync's letter for an absolute value: >=1e12 T, >=1e9 B, >=1e6 M, >=1e3 k, else none."""
    a = abs(v)
    for d, l in ((1e12, 'T'), (1e9, 'B'), (1e6, 'M'), (1e3, 'k')):
        if a >= d:
            return l
    return ''


def letter_m(v):
    """The same letter for a value on the $M basis."""
    return letter_abs(v * 1e6)


def most_common(letters, default='M'):
    """The most common letter; a tie goes to the smaller one."""
    n = {}
    for l in letters:
        if l in ORDER:
            n[l] = n.get(l, 0) + 1
    if not n:
        return default
    top = max(n.values())
    return next(l for l in ORDER if n.get(l) == top)


def money_letter(l):
    """Money counts k, M, B, T; a value under 1,000 counts as k."""
    return l if l in DIV_M else 'k'


def money_dp(unit):
    return 2 if unit in ('B', 'T') else 0


def _fixed(x, dp):
    s = '{:f}'.format(Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-int(dp)), rounding=ROUND_HALF_UP,
                                                          context=Context(prec=60)))
    return s[1:] if s.startswith('-') else s


def group(s):
    head, dot, tail = s.partition('.')
    out = ''
    while len(head) > 3:
        out = ',' + head[-3:] + out
        head = head[:-3]
    return head + out + dot + tail


def _text(scaled, dp):
    body = group(_fixed(abs(scaled), dp))
    return (MINUS + body) if (scaled < 0 and float(body.replace(',', '')) != 0) else body


def money_text(v, unit):
    """A money table cell: plain number in the unit (k/M whole, B/T 2 dp)."""
    return _text(v / DIV_M[unit], money_dp(unit))


def per_text(v, letter):
    """A per-share / per-unit / count cell: plain number in the row's letter, 2 dp."""
    return _text(v / DIV_ABS.get(letter, 1.0), 2)


def _prints_zero(v, unit):
    return v != 0 and float(_fixed(v / DIV_M[unit], money_dp(unit))) == 0


def _too_wide(v, unit):
    return abs(float(_fixed(v / DIV_M[unit], money_dp(unit)))) >= 10 ** MAX_DIGITS


def row_unit(vals, letters, company):
    """(unit, own) for one money row (or one box): the company unit, unless a value would print
    as 0 or need more than 9 digits before the decimal point - then the row's own most common
    letter (own=True when it differs from the company unit)."""
    nums = [v for v in vals if _num(v)]
    if not any(_prints_zero(v, company) or _too_wide(v, company) for v in nums):
        return company, False
    own = most_common([money_letter(l) for v, l in zip(vals, letters) if _num(v) and v != 0], company)
    return own, own != company


def per_row_letter(letters):
    """The letter of a per-share / per-unit / count row: its most common letter ('' = none)."""
    return most_common(letters, '')


def shown_m(v, unit):
    """A money level as printed, back on the $M basis."""
    d = DIV_M[unit]
    return float(_fixed(v / d, money_dp(unit))) * (-1 if v < 0 else 1) * d


def shown_abs(v, letter):
    """A per-share / count level as printed (2 dp in its letter), back on the absolute basis."""
    d = DIV_ABS.get(letter, 1.0)
    return float(_fixed(v / d, 2)) * (-1 if v < 0 else 1) * d


def ccy_unit(sym, unit):
    """The money unit mark: '₩T', '$M', 'CHF M' (a currency with no symbol: ISO code + space)."""
    s = (sym or '').strip()
    return s + (' ' if s[-1:].isalpha() else '') + unit


def per_label(sym, letter):
    """The per-share / per-unit mark on a row name: '₩ k', '$', 'CHF k'."""
    s = (sym or '').strip()
    return s + ((' ' + letter) if letter else '')


def box_text(v, sym, unit):
    """A standalone money box (valuation card): symbol + number + letter (₩1,248.52T, $155,606M)."""
    body = group(_fixed(abs(v) / DIV_M[unit], money_dp(unit)))
    s = sym + body + unit
    return (MINUS + s) if (v < 0 and float(body.replace(',', '')) != 0) else s
