#!/usr/bin/env python3
"""kpi_rank.py - the ONE KPI rule shared by every InSync skill (identical copy in each skill).

Used ONLY when InSync has no KPI tags for the company (search_lineitem / search_metrics with
the top_kpi filter came back empty). A company WITH tags keeps each skill's own method.

  1. Sector company (bank, insurer, REIT, asset manager, utility, managed care): that sector's
     KPI list, in the list's order, keeping lines that have data. A slot may name a fallback
     (bank NII and NIM: the FTE line, else the reported one) and fills once. After the list come
     the segment-ranked lines of rule 2 (sector codes and same-concept lines left out), so a
     caller short of KPIs tops up from them.
  2. Any other company: segment and operating lines that have consensus, revenue lines first
     (largest first), then segment profit lines (largest first), then drivers. Duplicates of
     one concept are removed (company-reported line kept, then the line with more data), and so
     is a second line carrying the SAME figure under another name. A line in a currency other
     than the company's reporting currency (named so, like InSync's "(USD)" translations, or with
     values that came back in it) is never a KPI: its own-currency twin (same name without the
     currency word) takes its place when that twin has a consensus, a reported actual and a size
     in line with the foreign figure at a rough exchange rate; otherwise both are left out, with a
     warning. A pair about 1,000x apart is flagged as an InSync data defect (warning only).
  3. The caller takes from the top, skipping only lines missing the data its report needs,
     up to the number of KPIs it has room for.

Library:  rank_kpis(candidates, industry="", subindustry="", currency=None, rows=None)
              -> {"basis", "sector", "kpis", "topped_up", "warnings"}; each kpi carries kpi_src
              "sector" or "segment"; topped_up = segment lines after a sector list; currency = the reporting currency
              (ISO code or symbol, as the skill has it); None skips the currency checks;
              rows = the InSync rows fetched for the candidates (the currency of each line's values
              and whether its twin has an actual)
          reporting_currency(rows) -> ISO code read off InSync revenue rows, for `currency`
          probe_groups(codes, names) -> [plain codes, currency-named codes]: probe each group in
              its own calls (a mixed call comes back converted to USD)
          detect_sector(industry, subindustry) -> sector key or None
          sector_codes(sector) -> the ltcodes to fetch for a sector company (fallbacks included)
          sector_slots(sector) -> the list as slots, each a tuple (preferred, fallbacks...)
CLI:      python kpi_rank.py IN.json [OUT.json]
          IN.json = {"industry": "...", "subindustry": "...", "currency": "...", "rows": [...],
                     "candidates": [ ... ]}

A candidate is a dict. Only "ltcode" and "name" are required:
  ltcode, name, tags          as InSync returned them
  has_consensus  bool         a consensus estimate exists (any period)
  has_data       bool         an actual or estimate exists (sector lists; defaults to has_consensus)
  value          number       size used for ranking: the latest consensus (or actual) level, any
                              consistent unit across candidates
  source         str          InSync SOURCE_DERIVED / source_derived of the actual, if known
  periods        int          how many periods carry data (tie-break for duplicates)
  foreign        bool         the caller already knows the line is in another currency (dropped)
  value_ccy      str          the currency the line's values came back in, if the caller knows it
  has_actual     bool         a reported actual exists (else read off rows, when rows hold actuals)
Unknown keys are kept and returned untouched. Standard library only.
"""
import json
import re
import sys

SECTOR_KPIS = {
    "bank": [("IS_P_202", "IS_P_201"), ("IS_P_204", "IS_P_203"), "IS_P_205", "RT_P_107", "BS_P_287", "IS_P_211", "IS_P_213",
             "BS_P_250", "BS_P_261", "SD_S_177"],
    "insurer": ["IS_P_403", "IS_P_402", "SD_P_103", "SD_P_101", "SD_P_102", "SD_P_104", "SD_P_105",
                "SD_P_108", "SD_P_109", "SD_P_106", "IS_P_406", "IS_P_410", "SD_S_564", "BS_S_528",
                "RT_P_102"],
    "reit": ["CF_P_209", "CF_P_202", "CF_P_203", "CF_P_136", "CF_P_113", "CF_P_114", "IS_P_161",
             "KM_S_327", "KM_S_371", "KM_S_373", "KM_S_328", "KM_S_358", "KM_S_360", "IS_P_179"],
    "asset_manager": ["KM_P_301", "KM_P_303", "KM_S_387", "IS_P_306", "IS_S_114", "IS_S_113",
                      "IS_P_110-M", "KM_S_375"],
    "utility": ["SD_S_144", "IS_P_107", "IS_P_103", "IS_P_141", "IS_P_121", "KM_P_1251", "CF_P_109"],
    "managed_care": ["IS_P_903", "IS_P_449-M", "IS_P_449", "IS_P_108-M", "BS_P_302", "KM_P_1730",
                     "SD_P_1761"],
}

GENERIC_SECTOR_CODES = {"RT_P_102", "IS_P_108-M", "IS_P_110-M", "IS_P_107", "IS_P_103", "IS_P_141",
                        "IS_P_121", "CF_P_109"}


def detect_sector(industry="", subindustry=""):
    """Sector key from InSync's industry / insync_subindustry text, or None."""
    t = (" " + str(industry or "") + " " + str(subindustry or "") + " ").lower()
    if re.search(r"health care facilities|managed care|health insur", t):
        return "managed_care"
    if re.search(r"\breits?\b|real estate investment trust", t) or (
            re.search(r"real estate", t) and not re.search(r"servic|develop|operat|manag|broker", t)):
        return "reit"
    if re.search(r"asset manag|investment manag|wealth manag|custod", t):
        return "asset_manager"
    if re.search(r"\bbanks?\b|\bbanking\b", t):
        return "bank"
    if re.search(r"insur", t) and not re.search(r"broker", t):
        return "insurer"
    if re.search(r"utilit", t):
        return "utility"
    return None


def sector_slots(sector):
    """The sector list as slots: each slot is (preferred code, fallback codes...) and fills once."""
    return [s if isinstance(s, tuple) else (s,) for s in (SECTOR_KPIS.get(sector) or [])]


def sector_codes(sector):
    return [c for s in sector_slots(sector) for c in s]


SPINE = {"IS_P_101", "IS_P_102", "IS_P_103", "IS_P_104", "IS_P_105", "IS_P_106", "IS_P_107",
         "IS_P_108", "IS_P_109", "IS_P_110", "IS_P_111", "IS_P_112", "IS_P_113", "IS_P_114",
         "IS_P_117", "IS_P_118", "IS_P_119", "IS_P_120", "IS_P_121", "IS_P_122", "IS_P_123",
         "IS_P_124", "IS_P_125", "IS_P_126", "IS_P_127", "IS_P_128", "IS_P_200", "CF_P_101",
         "CF_P_108", "CF_P_109", "CF_P_110", "CF_P_201", "BS_P_101", "BS_P_107", "BS_P_108", "BS_P_109",
         "BS_P_113", "BS_P_114", "BS_P_115"}
_REV = re.compile(r"revenue|sales|turnover|\bgmv\b|\bgtv\b", re.I)
_PROFIT = re.compile(r"\bebit|\bebitda|operating (income|profit)|\bprofit\b|\bop\b", re.I)
_RATE = re.compile(r"margin|ratio|%|\brate\b|growth|y/y|q/q", re.I)
_MODEL = re.compile(r"model|sell-side|estimate", re.I)
_ROLLUP_FULL = re.compile(r"(total\s+)?(net\s+)?(revenues?|sales|turnover)(\s+by\s+[\w &/]+)?", re.I)
_ROLLUP_BY = re.compile(r"total\s+(net\s+)?(revenues?|sales|turnover)\b.*\bby\b", re.I)


def _is_rollup(name):
    n = str(name or "").strip()
    if " - " in n:
        return False
    return bool(_ROLLUP_FULL.fullmatch(n) or _ROLLUP_BY.match(n))


_GEO = re.compile(r"geograph|region|international|americas|europe|\bemea\b|asia|\bapac\b|china|japan|"
                  r"korea|india|\bu\.?s\.?\b|united states|north america|latin america|rest of (the )?world", re.I)
_SCALE = re.compile(r"\((mil|mn|mln|m|bn|b|k|th|000s?|thousands?|millions?|billions?)\)", re.I)
_UNIT_BR = re.compile(r"\((?:mil|mn|mln|m|bn|b|k|th|000s?|thousands?|millions?|billions?|units?|#|%|x|usd|\$)\)", re.I)
_STOP = {"units", "unit", "shipment", "shipments", "shipped", "volume", "volumes", "mil", "mln",
         "m", "mn", "k", "th", "thousand", "thousands", "million", "millions", "number", "no",
         "of", "the", "total", "and", "&", "-", "in"}
_SYN = [(r"mobile phones?|handsets?|smart ?phones?", "smartphone"), (r"tablet ?pcs?|tablets?", "tablet"),
        (r"personal computers?|\bpcs?\b|notebooks?|laptops?", "pc")]


def _kind(c):
    n = str(c.get("name") or "")
    if _RATE.search(n) or str(c.get("ltcode", "")).endswith(("-M", "-Y", "-Q")):
        return 3
    if _REV.search(n):
        return 0.5 if _GEO.search(n) else 0
    if _PROFIT.search(n):
        return 1
    return 2


def _concept(c):
    n = str(c.get("name") or "").lower()
    n = _UNIT_BR.sub(" ", n)
    for pat, rep in _SYN:
        n = re.sub(pat, rep, n)
    toks = [t for t in re.split(r"[^a-z0-9%]+", n) if t and t not in _STOP]
    return (_kind(c), frozenset(toks))


def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _company_reported(c):
    s = str(c.get("source") or "")
    return bool(s) and not _MODEL.search(s)


_CCY_TOKENS = ("USD", "US$", "EUR", "GBP", "JPY", "KRW", "CNY", "RMB", "INR", "CHF", "CAD", "AUD",
               "HKD", "SEK", "NOK", "DKK", "BRL", "MXN", "ZAR", "TWD", "SGD")
_CCY_SYM = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "₩": "KRW", "₹": "INR", "RMB": "CNY",
            "CN¥": "CNY", "HK$": "HKD", "NT$": "TWD", "S$": "SGD", "A$": "AUD", "C$": "CAD", "R$": "BRL"}


def _ccy_code(cur):
    """ISO code of the reporting currency the skill passed (code or symbol); None when unknown."""
    s = str(cur or "").strip().upper()
    s = _CCY_SYM.get(s, s)
    return s if s in _CCY_TOKENS else None


def _label_ccy(name):
    up = " " + str(name or "").upper() + " "
    for t in _CCY_TOKENS:
        if re.search(r"[\(\s/]" + re.escape(t) + r"[\s/\)MBK]", up):
            return "CNY" if t == "RMB" else ("USD" if t == "US$" else t)
    return None


_VAL_CCY = re.compile(r"^\s*\(?\s*-?\s*(US\$|HK\$|NT\$|CN¥|S\$|A\$|C\$|R\$|[A-Z]{3}|[$€£₩₹])")


def reporting_currency(rows):
    """The reporting currency read off InSync rows (list of dicts as returned): a currency field,
    else the code or symbol a revenue value string starts with ("CNY30.81B"). Revenue rows
    (IS_P_101 / IS_P_102) first, then any income-statement row, then the currency most rows carry
    (a single-company probe of KPI lines is in the reporting currency apart from its few
    translated lines). None when nothing says."""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    for rev in (True, False):
        for r in rows:
            code = str(r.get("LTCODE") or r.get("metric") or r.get("ltcode") or "")
            if (code not in ("IS_P_101", "IS_P_102")) if rev else not code.startswith("IS_P_"):
                continue
            for k in ("currency", "CURRENCY", "primary_currency"):
                c = _ccy_code(r.get(k))
                if c:
                    return c
            m = _VAL_CCY.match(str(r.get("VALUE", r.get("value")) or ""))
            if m and _ccy_code(m.group(1)):
                return _ccy_code(m.group(1))
    seen = {}
    for r in rows:
        c = next((_ccy_code(r.get(k)) for k in ("currency", "CURRENCY") if _ccy_code(r.get(k))), None)
        if c is None:
            m = _VAL_CCY.match(str(r.get("VALUE", r.get("value")) or ""))
            c = _ccy_code(m.group(1)) if m else None
        if c:
            seen[c] = seen.get(c, 0) + 1
    if seen:
        top = max(seen, key=seen.get)
        if seen[top] * 2 > sum(seen.values()):
            return top
    return None


def probe_groups(codes, names=None):
    """Split the codes to probe into [plain, currency-named] (empty groups left out). InSync converts
    a WHOLE call to USD when it mixes a line named in a currency ("... (USD)") with the company's
    own lines (and stamps meta.conversion); asked on their own, both kinds come back as reported.
    So a currency-named line always goes in its own call - the way the flash fetches it.
    names: ltcode -> line name (codes with no known name count as plain)."""
    names = names or {}
    plain = [c for c in codes if not _label_ccy(names.get(c))]
    named = [c for c in codes if _label_ccy(names.get(c))]
    return [g for g in (plain, named) if g]


def _foreign(c, cur):
    if c.get("foreign") is True:
        return True
    lc = _label_ccy(c.get("name"))
    return bool(cur and lc and lc != cur)


def _same_figure(a, b):
    """Two level lines carrying one and the same figure (a size of 100 or more, so a chance match
    of small counts is not read as a duplicate)."""
    x, y = _num(a.get("value")), _num(b.get("value"))
    if x is None or y is None or abs(x) < 100 or _kind(a) == 3 or _kind(b) == 3:
        return False
    return abs(x - y) <= 1e-9 * max(abs(x), abs(y))


def _segment_rank(cands, warnings):
    pool = [c for c in cands if c.get("ltcode") and c.get("ltcode") not in SPINE and c.get("has_consensus")
            and not _is_rollup(c.get("name"))]
    groups = {}
    order = []
    for c in pool:
        k = _concept(c)
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(c)
    kept = []
    for k in order:
        g = groups[k]
        vals = [(c, _num(c.get("value"))) for c in g if _num(c.get("value"))]
        off = False

        def _stated(c):
            m = _SCALE.search(str(c.get("name") or ""))
            return m.group(1).lower() if m else None

        def _same_basis(x, y):
            sx, sy = _stated(x), _stated(y)
            return not (sx and sy and sx != sy)
        for i in range(len(vals)):
            for j in range(i + 1, len(vals)):
                a, b = abs(vals[i][1]), abs(vals[j][1])
                r = max(a, b) / min(a, b) if min(a, b) else 0
                off = off or (500 <= r <= 2000 and _same_basis(vals[i][0], vals[j][0]))
        best = sorted(g, key=lambda c: (not (off and _SCALE.search(str(c.get("name") or ""))),
                                        not _company_reported(c), -(c.get("periods") or 0)))[0]
        for i in range(len(vals)):
            for j in range(i + 1, len(vals)):
                a, b = abs(vals[i][1]), abs(vals[j][1])
                r = max(a, b) / min(a, b) if min(a, b) else 0
                if 500 <= r <= 2000 and _same_basis(vals[i][0], vals[j][0]):
                    warnings.append("[kpi data] %s (%s) and %s (%s) measure the same thing but differ "
                                    "about 1,000x - an InSync unit defect; kept %s" % (
                                        vals[i][0].get("name"), vals[i][0].get("ltcode"),
                                        vals[j][0].get("name"), vals[j][0].get("ltcode"), best.get("ltcode")))
        if len(g) > 1:
            warnings.append("[kpi duplicate] %s kept; dropped %s (same concept)" % (
                best.get("ltcode"), ", ".join(c.get("ltcode") for c in g if c is not best)))
        twin = next((k for k in kept if _same_figure(k, best)), None)
        if twin is not None:
            keep, drop = sorted((twin, best), key=lambda c: (not _company_reported(c), -(c.get("periods") or 0)))
            warnings.append("[kpi duplicate] %s kept; dropped %s (%s, the same figure under another name)" % (
                keep.get("ltcode"), drop.get("ltcode"), drop.get("name")))
            kept[kept.index(twin)] = keep
            continue
        kept.append(best)
    pos = {id(c): i for i, c in enumerate(kept)}

    def key(c):
        k, v = _kind(c), _num(c.get("value"))
        size = -abs(v) if (v is not None and k in (0, 0.5, 1)) else 0
        return (k, size, pos[id(c)])
    return sorted(kept, key=key)


def _row_facts(rows):
    """Per ltcode, from the InSync rows the skill fetched: the currencies its values came back in,
    and whether an actual / an estimate row exists. An estimate row carries a broker count or an
    update date (v5 BROKERCOUNT/UPDATEDATE, V6 broker_count/update_date); any other row with a value
    is an actual. A row may say so itself with "_kind": "actual" | "estimate"."""
    facts = {}
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        lt = str(r.get("LTCODE") or r.get("ltcode") or r.get("metric") or "").strip()
        val = r.get("VALUE", r.get("value"))
        if not lt or val in (None, ""):
            continue
        f = facts.setdefault(lt, {"ccy": set(), "actual": False, "estimate": False})
        c = next((_ccy_code(r.get(k)) for k in ("currency", "CURRENCY") if _ccy_code(r.get(k))), None)
        if c is None:
            m = _VAL_CCY.match(str(val))
            c = _ccy_code(m.group(1)) if m else None
        if c:
            f["ccy"].add(c)
        kind = r.get("_kind") or ("estimate" if any(r.get(k) not in (None, "") for k in (
            "BROKERCOUNT", "broker_count", "UPDATEDATE", "update_date")) else "actual")
        f["actual" if kind == "actual" else "estimate"] = True
    return facts


FX_PER_USD = {"USD": 1, "EUR": 0.9, "GBP": 0.8, "JPY": 150, "KRW": 1350, "CNY": 7.2, "INR": 85,
              "CHF": 0.9, "CAD": 1.4, "AUD": 1.5, "HKD": 7.8, "SEK": 10.5, "NOK": 10.8, "DKK": 6.9,
              "BRL": 5.5, "MXN": 18, "ZAR": 18, "TWD": 31, "SGD": 1.35}


def _twin_key(name):
    """A line's name with any currency word taken out: "Total ASP (KRW)" and "Total ASP", or
    "Wafer ASP (USD 12-inch equiv.)" and "Wafer ASP (12-inch equiv.)", give the same key."""
    up = " " + str(name or "").upper() + " "
    for t in sorted(_CCY_TOKENS, key=len, reverse=True):
        up = re.sub(r"(?<=[\(\s/])" + re.escape(t) + r"(?=[\s/\)MBK])", " ", up)
    return tuple(re.findall(r"[a-z0-9]+", up.lower()))


def _swap_twins(cands, fx, cur, facts, warnings):
    """A line in another currency (named so, or its values came back in it) is never a KPI. If the
    company's own-currency version of the same line is in the pool, keep that one when it has a
    consensus, a reported actual (when the skill fetched actuals) and a size in line with the
    foreign figure at a rough exchange rate; otherwise leave out both, with a warning."""
    any_actual = any(f["actual"] for f in facts.values())
    for c in fx:
        key = _twin_key(c.get("name"))
        twin = next((t for t in cands if key and _twin_key(t.get("name")) == key), None)
        lab = "%s (%s)" % (c.get("name"), c.get("ltcode"))
        if twin is None:
            warnings.append("[kpi currency] left out %s: not in the reporting currency (%s), and no %s "
                            "version of it came back" % (lab, cur or "flagged by the caller", cur or "local"))
            continue
        tf = facts.get(twin.get("ltcode")) or {}
        why = []
        if twin.get("has_consensus") is False:
            why.append("no consensus")
        ha = twin.get("has_actual")
        if ha is None and any_actual:
            ha = tf.get("actual", False)
        if ha is False:
            why.append("no reported actual")
        tv, uv = _num(twin.get("value")), _num(c.get("value"))
        fc = _ccy_code(c.get("value_ccy")) or next(iter((facts.get(c.get("ltcode")) or {}).get("ccy") or []), None) \
            or _label_ccy(c.get("name"))
        rate = FX_PER_USD.get(cur) / FX_PER_USD.get(fc) if (FX_PER_USD.get(cur) and FX_PER_USD.get(fc)) else None
        if tv and uv and rate:
            r = abs(tv) / abs(uv)
            if not (rate / 3 <= r <= rate * 3):
                why.append("its figure is %.4gx the %s one, expected about %.4gx (likely an InSync unit "
                           "defect)" % (r, fc, rate))
        tl = "%s (%s)" % (twin.get("name"), twin.get("ltcode"))
        if why:
            cands.remove(twin)
            warnings.append("[kpi currency] left out %s and its %s version %s: %s" % (
                lab, cur or "local", tl, "; ".join(why)))
        else:
            warnings.append("[kpi currency] %s replaced by its %s version %s" % (lab, cur or "local", tl))


def rank_kpis(candidates, industry="", subindustry="", currency=None, rows=None):
    """rows (optional): the InSync rows the skill fetched for the candidates (actuals and estimates,
    v5 or V6 shape). They show the currency each line's values came back in, so a line in another
    currency is caught even when its name does not say so, and whether its twin has an actual."""
    warnings = []
    cur = _ccy_code(currency)
    facts = _row_facts(rows)

    def _val_foreign(c):
        vc = _ccy_code(c.get("value_ccy"))
        if vc is None:
            cs = (facts.get(c.get("ltcode")) or {}).get("ccy") or set()
            vc = next(iter(cs)) if len(cs) == 1 else None
        return bool(cur and vc and vc != cur)
    cands, fx = [], []
    for c in (candidates or []):
        if isinstance(c, dict):
            (fx if (_foreign(c, cur) or _val_foreign(c)) else cands).append(c)
    if fx:
        _swap_twins(cands, fx, cur, facts, warnings)
    sector = detect_sector(industry, subindustry)
    if sector:
        by = {}
        for c in cands:
            by.setdefault(c.get("ltcode"), c)
        out = []
        for slot in sector_slots(sector):
            got = [by[lt] for lt in slot if lt in by and by[lt].get("has_data", by[lt].get("has_consensus")) is not False]
            pick = next((c for c in got if c.get("has_consensus")), got[0] if got else None)
            if pick is not None:
                out.append(pick)
        if any(c.get("ltcode") not in GENERIC_SECTOR_CODES for c in out):
            listed = set(sector_codes(sector))
            seen = {_concept(c) for c in out}
            rest = [c for c in _segment_rank([c for c in cands if c.get("ltcode") not in listed], warnings)
                    if _concept(c) not in seen]
            return {"basis": "sector-list", "sector": sector, "topped_up": len(rest),
                    "kpis": [dict(c, kpi_src="sector") for c in out] + [dict(c, kpi_src="segment") for c in rest],
                    "warnings": warnings}
        warnings.append("[kpi] %s sector list matched only generic line(s) with data; fell back to the "
                        "segment ranking" % sector)
    return {"basis": "segment-rank", "sector": sector, "topped_up": 0,
            "kpis": [dict(c, kpi_src="segment") for c in _segment_rank(cands, warnings)], "warnings": warnings}


def main(argv):
    if len(argv) < 2:
        sys.stderr.write(__doc__)
        return 2
    d = json.load(open(argv[1], encoding="utf-8"))
    res = rank_kpis(d.get("candidates"), d.get("industry", ""), d.get("subindustry", ""),
                    d.get("currency"), d.get("rows"))
    s = json.dumps(res, indent=1, ensure_ascii=False)
    if len(argv) > 2:
        open(argv[2], "w", encoding="utf-8").write(s + "\n")
    else:
        sys.stdout.write(s + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
