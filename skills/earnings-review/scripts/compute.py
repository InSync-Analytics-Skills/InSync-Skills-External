"""Earnings Review - compute.py
Reads data.json (parsed numbers, no arithmetic) + review_config.json and writes computed.json: every surprise, growth rate,
midpoint, revision and reaction statistic, and a flat TOKEN namespace of pre-formatted strings that prose.json references.
2.0 rules: periods are matched by LABEL (prior year / prior period), never by list position; relative changes divide by |base|
and print 'n.m.' when the sign crosses zero; verdicts use the declared polarity only (no default); one display scale and
one precision per row; printed changes are computed from the figures as printed (house rule R1); the currency printed is
the one the data were reported in.
Usage: python compute.py <workdir>"""
import json, sys, os, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from erlib import parse_growth_words, guide_qualifier, QUAL_WORD, ccy_symbol, envelope, guarded, short_interest_parts, is_us_region, top_line
import periods as PER
from version import VERSION
from decimal import Decimal, ROUND_HALF_UP
def q(x, dp): return Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-dp), rounding=ROUND_HALF_UP)

def main():
    W = sys.argv[1] if len(sys.argv) > 1 else "."
    d = json.load(open(os.path.join(W, "data.json"), encoding="utf-8"))
    cfg = json.load(open(os.path.join(W, "review_config.json"), encoding="utf-8"))
    for k in ("metrics", "periods", "reaction", "consensus", "company", "period"):
        if k not in d: envelope("compute", f"data.json has no '{k}' (rebuild with build_dataset.py)")
    M = d["metrics"]; P = d["periods"]; n = len(P); i = n - 1
    if n == 0: envelope("compute", "data.json lists no periods")
    BASE = d.get("base_periods") or []; ALLP = BASE + P
    WARN = []
    S = ccy_symbol(d["company"].get("reporting_currency", "USD")); PS = ccy_symbol(d["reaction"].get("price_currency") or d["company"].get("reporting_currency", "USD"))
    cad = d["period"].get("cadence") or (sorted(PER.cadence_of(P)) or ["Q"])[0]

    def pct(a, b): return None if (a is None or b is None or b == 0) else (a - b) / abs(b) * 100
    def bp(a, b): return None if (a is None or b is None) else (a - b) * 100
    def mid(r): return None if not r else (r[0] + r[1]) / 2
    def crosses(a, b): return a is not None and b is not None and (a * b < 0 or b == 0)

    def f_bn(x): return f"{S}{q(x / 1000, 2):,.2f}B"
    def f_bt(x): return f"{S}{q(x / 1e6, 2):,.2f}T"
    def f_bm(x): return f"{S}{q(x, 2):,.2f}M"
    def f_m(x): return f"{q(x, 2):,.2f}"
    def f_int(x): return f"{q(x, 0):,.0f}"
    def f_k(x): return f"{S}{q(x, 0):,.0f}k"
    def f_knum(x): return f"{q(x, 0):,.0f}"
    def f_pct1(x): return f"{q(x, 1):.1f}%"
    def f_pct2(x): return f"{q(x, 2):.2f}%"
    def f_usd2(x): return f"{S}{q(x, 2):,.2f}"
    def f_num1(x): return f"{q(x, 1):,.1f}"
    def f_num2(x): return f"{q(x, 2):,.2f}"
    def f_days(x): return f"{q(x, 0):,.0f}"
    def f_x(x): return f"{q(x, 2):.2f}x"
    def f_cm(x): return f"{q(x / 1e6, 2):,.2f}M"
    def f_cb(x): return f"{q(x / 1e9, 2):,.2f}B"
    FMT = {"bn": f_bn, "bt": f_bt, "bm": f_bm, "m": f_m, "int": f_int, "k": f_k, "knum": f_knum, "pct1": f_pct1, "pct2": f_pct2, "usd2": f_usd2, "usd3": f_usd2,
           "num1": f_num1, "num2": f_num2, "days": f_days, "x": f_x, "cm": f_cm, "cb": f_cb, "mbn": f_bn}
    def nz(s): return any(ch in "123456789" for ch in s)
    def fmt(x, kind):
        if x is None: return "—"
        s = FMT[kind](abs(x)); return "\u2212" + s if (x < 0 and nz(s)) else s
    def pcn(x, dp=1):
        if x is None: return "—"
        s = f"{q(abs(x), dp)}%"; return (("\u2212" if x < 0 else "+") + s) if nz(s) else s
    def bps(x):
        if x is None: return "—"
        s = f"{q(abs(x), 0)} bps"; return (("\u2212" if x < 0 else "+") + s) if nz(s) else s
    def mk(mx, k_): return "bt" if mx >= 1e6 else ("bn" if mx >= 1e3 else ("bm" if k_ == "bn" else "m"))
    SH = {"cm": (1e6, 2), "cb": (1e9, 2), "pct1": (1, 1), "num1": (1, 1), "int": (1, 0), "k": (1, 0), "knum": (1, 0), "days": (1, 0)}
    MONEY = {"bn": 1e3, "mbn": 1e3, "bt": 1e3, "bm": 1e3, "m": 1e3, "k": 1e6, "knum": 1e6, "usd2": 1.0, "usd3": 1.0}
    MONEY_F = ("bn", "mbn", "bt", "bm")
    UI = {}; CUR = {"mid": None}
    def shown(x, k_):
        if x is None: return None
        ui = UI.get(CUR["mid"])
        if ui and k_ == ui["k"]:
            dv = UFULL[ui["letter"]] / ui["scale"]; dp = 0 if (ui["kind"] == "m" and ui["letter"] in ("K", "M")) else 2
        elif k_ in MONEY_F:
            dv = UFULL[UNIT] / 1e6; dp = 0 if UNIT in ("K", "M") else 2
        else:
            dv, dp = SH.get(k_, (1, 2))
        return float(q(x / dv, dp)) * dv
    def small(x, k_): return x is not None and k_ in MONEY and abs(x) < MONEY[k_]
    def rpct(a_, b_, ka, kb=None):
        kb = kb or ka
        return pct(a_, b_) if (a_ is None or b_ is None or small(b_, kb)) else pct(shown(a_, ka), shown(b_, kb))
    def rdif(a_, b_, k_): return None if (a_ is None or b_ is None) else (a_ - b_ if small(b_, k_) else shown(a_, k_) - shown(b_, k_))
    def rng(r, kind):
        if not r: return "—"
        if r[0] == r[1]: return fmt(r[0], kind)
        a_, b_ = fmt(r[0], kind), fmt(r[1], kind)
        if "\u2212" not in a_ + b_ and a_[-1:] == b_[-1:] and a_[-1:] in "BTMk%x" and not a_[-1:].isdigit(): a_ = a_[:-1]
        if "\u2212" not in a_ + b_ and S.strip() and b_.startswith(S) and a_.startswith(S): b_ = b_[len(S):]
        return f"{a_}⁠–​{b_}"
    def rng_approx(r, kind): return "—" if not r else (f"~{fmt(r[0], kind)}" if r[0] == r[1] else rng(r, kind))

    def row_fmt(m, extra):
        k = m["fmt"]; xs = [abs(x) for x in (m["values"] or []) + (m.get("base") or []) + extra if isinstance(x, (int, float))]
        mx = max(xs) if xs else 0
        if k in ("int", "knum", "num1") and m.get("unit") == "count":
            if mx >= 1e9: return "cb"
            if mx >= 1e7: return "cm"
        if k in ("bn", "m") and m.get("unit") == "m": return mk(mx, k)
        if k in ("pct1", "pct2"): return "pct2" if mx < 5 else "pct1"
        if k == "num1" and m.get("unit") in ("m", "b"): return "num2"
        return "usd2" if k == "usd3" else k

    UFULL = {"": 1.0, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
    _UO = ("", "K", "M", "B", "T")
    def vletter(x): a = abs(x or 0.0); return "T" if a >= 1e12 else "B" if a >= 1e9 else "M" if a >= 1e6 else "K" if a >= 1e3 else ""
    def mcl(ls):
        cnt = {}
        for l_ in ls: cnt[l_] = cnt.get(l_, 0) + 1
        if not cnt: return ""
        top = max(cnt.values()); return min((l_ for l_, c_ in cnt.items() if c_ == top), key=_UO.index)
    def k_of(m):
        cons_ = m.get("consensus") if (m.get("consensus") or {}).get("mean") is not None else None
        return row_fmt(m, [x for x in ((cons_ or {}).get("mean"), (m.get("consensus_next") or {}).get("mean")) if x is not None]
                       + list(m.get("guide_prior") or []) + list(m.get("guide_new") or []))
    def ukind(m, k_):
        if m.get("kind", "level") != "level": return None, 1.0
        if k_ in MONEY_F or (k_ == "m" and m.get("unit") == "m"): return "m", 1e6
        if k_ == "usd2": return "ps", 1.0
        if k_ == "k": return "ps", 1e3
        if m.get("unit") == "count" and k_ in ("int", "cm", "cb", "num1"): return "n", 1.0
        return None, 1.0
    _sc = cfg.get("scorecard") or {}; _ev = cfg.get("evolution") or {}; _gu = cfg.get("guidance") or {}
    SC_IDS = {x for b_ in _sc.get("bands", []) for x in b_.get("rows", [])}
    EV_IDS = {r_["id"] for b_ in _ev.get("bands", []) for r_ in b_.get("rows", [])}
    GU_IDS = set(_gu.get("rows", [])) | ({_gu["revenue_row"]["id"]} if _gu.get("revenue_row") else set()) | ({_gu["eps_row"]} if _gu.get("eps_row") else set())
    def printed(mid_, m):
        xs = []; act_ = m["values"][i] if m.get("values") else None; cm_ = (m.get("consensus") or {}).get("mean")
        if mid_ in SC_IDS or mid_ in GU_IDS:
            if not m.get("actual_text"): xs.append(act_)
            xs.append(cm_)
            if not m.get("guide_prior_text"): xs += list(m.get("guide_prior") or [])
        if mid_ in GU_IDS:
            if not m.get("guide_new_text"): xs += list(m.get("guide_new") or [])
            xs.append((m.get("consensus_next") or {}).get("mean"))
        if mid_ in EV_IDS: xs += list(m.get("values") or [])
        return [x for x in xs if isinstance(x, (int, float)) and not isinstance(x, bool)]
    _info, _seen = {}, []
    for mid_, m in M.items():
        k_ = k_of(m); kind_, scale_ = ukind(m, k_)
        if kind_ is None: continue
        xs = [x * scale_ for x in printed(mid_, m)]
        _info[mid_] = (k_, kind_, scale_, xs)
        if kind_ == "m": _seen += [vletter(x) for x in xs if vletter(x)]
    _FYU = d.get("fy_guide"); _FYU = [_FYU] if isinstance(_FYU, dict) else (_FYU or [])
    for FY in _FYU:
        if FY.get("fmt", "int") in ("bn", "m", "mbn", "bm", "bt"):
            _seen += [vletter(x * 1e6) for x in list(FY.get("prior") or []) + list(FY.get("new") or []) + [FY.get("consensus_next")]
                      if isinstance(x, (int, float)) and vletter(x * 1e6)]
    _seen += [vletter(x * 1e6) for x in ((d.get("valuation") or {}).get("market_cap_m"), (d.get("valuation") or {}).get("ev_m"))
              if isinstance(x, (int, float)) and vletter(x * 1e6)]
    UNIT = mcl(_seen) or "M"
    def _own(xs): return mcl([vletter(x) for x in xs if x and vletter(x)])
    for mid_, (k_, kind_, scale_, xs) in _info.items():
        if kind_ == "m":
            dv, dp = UFULL[UNIT], (0 if UNIT in ("K", "M") else 2)
            out_ = any(x and (abs(x) / dv >= 1e9 or float(q(abs(x) / dv, dp)) == 0) for x in xs)
            letter = (_own(xs) or UNIT) if out_ else UNIT
        else:
            letter = mcl([vletter(x) for x in xs])
        UI[mid_] = {"k": k_, "kind": kind_, "scale": scale_, "letter": letter}

    out = {"version": VERSION, "metrics": {}, "tokens": {}, "warnings": WARN, "large_surprise": [], "money_unit": UNIT}
    T = out["tokens"]
    T["period.seq_label"] = PER.seq_label(cad) or "sequential"

    for mid_, m in M.items():
        kind = m.get("kind", "level"); vals = list(m["values"]); base = list(m.get("base") or [None] * len(BASE))
        if len(vals) != n: envelope("compute", f"metric '{mid_}' has {len(vals)} values for {n} periods")
        if len(base) != len(BASE): base = (base + [None] * len(BASE))[:len(BASE)]
        full = dict(zip(ALLP, base + vals))
        cons = m.get("consensus"); gp = m.get("guide_prior"); gn = m.get("guide_new"); cn = m.get("consensus_next")
        if cons and cons.get("mean") is None: WARN.append(f"{mid_}: consensus present without a mean; treated as no consensus"); cons = None
        k = row_fmt(m, [x for x in ((cons or {}).get("mean"), (cn or {}).get("mean")) if x is not None] + list(gp or []) + list(gn or []))
        CUR["mid"] = mid_
        cur = P[i]; ya = PER.prior_year_of(cur)
        SC = m.get("stated_yoy"); sc_yago = None
        if SC and full.get(cur) is not None:
            cv, cu = SC["value"], SC["unit"]
            sc_yago = full[cur] - cv / 100 if cu == "bps" else (full[cur] / (1 + cv / 100) if cu == "pct" else full[cur] - cv)
            if SC.get("mode", "replace") == "replace" and ya in full: full[ya] = sc_yago
        def chg(a_, b_): return rpct(a_, b_, k) if kind == "level" else bp(a_, b_)
        def yoy_of(p): return chg(full.get(p), full.get(PER.prior_year_of(p)))
        def seq_of(p):
            pp = PER.prior_period_of(p)
            return chg(full.get(p), full.get(pp)) if cad in ("Q", "H") and pp in full else None
        yoy = [yoy_of(p) for p in P]; qoq = [seq_of(p) for p in P]
        nat = m.get("native_yoy") or [None] * n
        replace_sc = bool(SC and SC.get("mode", "replace") == "replace")
        usen = [nat[j] is not None and not (replace_sc and j == i) and (yoy[j] is None or PER.prior_year_of(P[j]) not in P) for j in range(n)]
        yoy_display = [nat[j] if usen[j] else yoy[j] for j in range(n)]
        for j, p in enumerate(P):
            if nat[j] is not None and yoy[j] is not None and kind == "level" and abs(nat[j] - yoy[j]) > 0.5:
                WARN.append(f"{mid_} {p}: InSync native Y/Y {nat[j]:.1f}% differs from the level-computed {yoy[j]:.1f}% (check basis)")
        act = full.get(cur)
        surprise = None if (act is None or not cons) else chg(act, cons["mean"])
        gpm = None if not gp else (mid(gp) if (kind != "level" or small(mid(gp), k)) else mid([shown(x, k) for x in gp]))
        vs_guide = None if (act is None or not gp) else (bp(act, gpm) if kind != "level" else pct(act, gpm) if small(gpm, k) else pct(shown(act, k), gpm))
        nx = d["period"].get("next_label"); ya_next = full.get(PER.prior_year_of(nx)) if nx else None
        r = {"actual": act, "prior": full.get(PER.prior_period_of(cur)), "yago": full.get(ya), "yoy": yoy, "qoq": qoq, "yoy_display": yoy_display,
             "surprise": surprise, "vs_guide_mid": vs_guide, "guide_prior_mid": mid(gp), "guide_new_mid": mid(gn),
             "new_mid_vs_actual": None if (not gn or act is None) else chg(mid(gn), act),
             "new_mid_vs_yago_next": None if (not gn or ya_next is None) else chg(mid(gn), ya_next),
             "new_mid_vs_cons_next": None if (not gn or not cn) else chg(mid(gn), cn["mean"]),
             "vs_guide_low": None if (act is None or not gp) else rdif(act, gp[0], k), "row_fmt": k, "yoy_native_used": any(usen),
             "table_values": [full.get(p) for p in P]}
        if mid_ in UI: r.update(table_unit=UI[mid_]["letter"], unit_kind=UI[mid_]["kind"], unit_scale=UI[mid_]["scale"])
        better = m.get("better"); band = m.get("inline_band", 1.0 if kind == "level" else 10.0)
        if surprise is None or not cons: verdict = "Not comparable"
        elif better not in ("higher", "lower"): verdict = "UNDECLARED"; WARN.append(f"POLARITY UNDECLARED: {mid_} ({m.get('resolved_code')}) is graded but has no declared direction")
        else:
            sp = float(q(surprise, 1 if kind == "level" else 0))
            verdict = "IN LINE" if abs(sp) < band else ("BEAT" if ((sp > 0) == (better == "higher")) else "MISS")
        if cons and surprise is not None and cons.get("thin") and verdict != "UNDECLARED": verdict += "†"
        r["verdict"] = verdict
        sa, sg = shown(act, k), [shown(x, k) for x in (gp or [])]
        r["guide_pos"] = None if (act is None or not gp) else ("below range" if sa < min(sg) else ("above range" if sa > max(sg) else "within range"))
        if surprise is not None and ((kind == "level" and abs(surprise) > 15) or (kind == "rate" and abs(surprise) > 200)):
            out["large_surprise"].append({"id": mid_, "label": m["label"], "code": m.get("resolved_code"), "cons_code": cons.get("code"), "surprise": surprise})
        if SC:
            r["stated_yoy"] = {"yago": sc_yago, "mode": SC.get("mode", "replace"), "basis": SC.get("basis")}
            if SC.get("mode") == "alongside" and sc_yago is not None:
                ay = chg(act, sc_yago); r["stated_yoy"]["yoy"] = ay
                T[f"{mid_}.alt_yago"] = fmt(sc_yago, k); T[f"{mid_}.alt_yoy"] = pcn(ay) if kind == "level" else bps(ay)
                T[f"{mid_}.alt_change"] = fmt(rdif(act, sc_yago, k), k) if kind == "level" else bps(ay)
            T[f"{mid_}.alt_label"] = SC.get("basis", ""); T[f"{mid_}.basis_yago"] = fmt(sc_yago, k)
        out["metrics"][mid_] = r
        ka = kc = k
        def delta(x, a_=None, b_=None):
            if x is None: return "—"
            if a_ is not None and b_ is not None and kind == "level" and crosses(a_, b_): return "n.m."
            return pcn(x) if kind == "level" else bps(x)
        T[f"{mid_}.actual"] = m.get("actual_text") or fmt(act, ka)
        T[f"{mid_}.prior"] = fmt(r["prior"], k); T[f"{mid_}.yago"] = fmt(r["yago"], k)
        T[f"{mid_}.yoy"] = ("n.m." if (kind == "level" and not usen[i] and crosses(act, full.get(ya))) else delta(yoy_display[i]))
        T[f"{mid_}.qoq"] = delta(qoq[i], act, r["prior"]); T[f"{mid_}.seq"] = T[f"{mid_}.qoq"]
        T[f"{mid_}.surprise"] = delta(surprise, act, (cons or {}).get("mean")); T[f"{mid_}.verdict"] = r["verdict"]; T[f"{mid_}.guide_pos"] = r["guide_pos"] or "—"
        T[f"{mid_}.consensus"] = "—" if not cons else fmt(cons["mean"], kc)
        T[f"{mid_}.consensus_n"] = "" if not cons else str(cons.get("count", ""))
        T[f"{mid_}.consensus_low"] = "—" if not cons or cons.get("low") is None else fmt(cons["low"], kc)
        T[f"{mid_}.consensus_high"] = "—" if not cons or cons.get("high") is None else fmt(cons["high"], kc)
        T[f"{mid_}.guide_prior"] = m.get("guide_prior_text") or rng_approx(gp, k)
        T[f"{mid_}.guide_new"] = m.get("guide_new_text") or rng_approx(gn, k)
        T[f"{mid_}.guide_prior_lo"] = "—" if not gp else fmt(gp[0], k); T[f"{mid_}.guide_prior_hi"] = "—" if not gp else fmt(gp[1], k)
        T[f"{mid_}.guide_new_lo"] = "—" if not gn else fmt(gn[0], k); T[f"{mid_}.guide_new_hi"] = "—" if not gn else fmt(gn[1], k)
        T[f"{mid_}.guide_new_mid"] = "—" if not gn else fmt(mid(gn), k)
        T[f"{mid_}.vs_guide"] = delta(vs_guide, act, mid(gp))
        T[f"{mid_}.vs_guide_low"] = "—" if r["vs_guide_low"] is None else fmt(abs(r["vs_guide_low"]), k)
        T[f"{mid_}.consensus_next"] = "—" if not cn else fmt(cn["mean"], k)
        T[f"{mid_}.consensus_next_n"] = "" if not cn else str(cn.get("count", ""))
        T[f"{mid_}.new_mid_vs_actual"] = delta(r["new_mid_vs_actual"]); T[f"{mid_}.new_mid_vs_yago_next"] = delta(r["new_mid_vs_yago_next"])
        T[f"{mid_}.new_mid_vs_cons_next"] = delta(r["new_mid_vs_cons_next"])
        for j, plabel in enumerate(P):
            T[f"{mid_}.v.{plabel}"] = fmt(full.get(plabel), k if plabel != cur else ka)
            T[f"{mid_}.yoy.{plabel}"] = ("n.m." if (kind == "level" and not usen[j] and crosses(full.get(plabel), full.get(PER.prior_year_of(plabel)))) else delta(yoy_display[j]))

    CUR["mid"] = None
    def sv(mid_, x):
        k_ = out["metrics"][mid_]["row_fmt"]
        if x is None or M[mid_].get("kind") == "rate" or small(x, k_): return x
        CUR["mid"] = mid_
        try: return shown(x, k_)
        finally: CUR["mid"] = None
    def v(mid_, j): return sv(mid_, M[mid_]["values"][j])
    def b(mid_, j): return sv(mid_, M[mid_]["base"][j])
    def vp(mid_, label):
        full_ = dict(zip(ALLP, (M[mid_].get("base") or [None] * len(BASE)) + M[mid_]["values"])); return sv(mid_, full_.get(PER.norm_period(label)))
    def fy_actual(mid_, yy):
        parts = PER.fy_parts(cad, 2000 + int(yy))
        xs = [vp(mid_, p) for p in parts]
        return None if any(x is None for x in xs) else sum(xs)
    ns = {"v": v, "b": b, "vp": vp, "pct": pct, "bp": bp, "mid": mid, "abs": abs, "sum": sum, "min": min, "max": max, "M": M, "F": d.get("forward", {}), "fy": fy_actual,
          "P": P, "cur": P[i], "prior_year": PER.prior_year_of, "prior_period": PER.prior_period_of}
    out["derived"] = {}
    for dv in cfg.get("derived", []):
        try: val = eval(dv["expr"], {"__builtins__": {}}, ns)
        except Exception as e: val = None; WARN.append(f"derived {dv['id']}: {type(e).__name__}: {e}")
        out["derived"][dv["id"]] = val
        k = dv.get("fmt", "num1")
        T[f"d.{dv['id']}"] = (pcn(val) if k == "pcn" else bps(val) if k == "bps" else pcn(val, 0) if k == "pcn0" else fmt(val, k)) if val is not None else "—"
        T[f"d.{dv['id']}.abs"] = ("—" if val is None else (f"{q(abs(val), 0)}" if k in ("bps", "pcn0") else f"{q(abs(val), 1)}" if k == "pcn" else fmt(abs(val), k)))

    out["implied"] = {}
    for im in cfg.get("implied", []):
        a = out["metrics"][im["a"]]["guide_new_mid"]; bb = out["metrics"][im["b"]]["guide_new_mid"]
        val = None if (a is None or bb is None) else a * bb * im.get("scale", 1)
        out["implied"][im["id"]] = val; T[f"i.{im['id']}"] = fmt(val, im.get("fmt", "bn"))

    R = d["reaction"]; dates = R.get("dates") or []; ix = {dt: j for j, dt in enumerate(dates)}
    sym = R["symbol"]; idx = R.get("index", "SPY")
    status = "ok" if dates and sym in (R.get("closes") or {}) else "missing"
    if status == "missing": WARN.append(f"REACTION NOT SHOWN: no price history for {sym} in raw/insync_prices.json")
    for key, side in (("pre_date", -1), ("post_date", 1), ("day2_date", 1)):
        if status != "ok": break
        dtv = R.get(key)
        if dtv is None:
            if key == "day2_date": continue
            rel = str((d.get("release") or {}).get("date") or "")[:10]
            base = rel if key == "pre_date" else str(R.get("pre_date") or rel)[:10]
            if not base:
                status = "missing"; WARN.append(f"REACTION NOT SHOWN: reaction.{key} is not set and no release date is known to default it from"); continue
            if key == "pre_date": dtv = base
            else:
                later = [x for x in dates if x > base]
                if not later:
                    status = "pending"; R["day2_date"] = None; R["timing_assumed"] = True
                    WARN.append(f"REACTION PENDING: reaction.post_date not set and no close after {base} in InSync yet; rerun once it is"); continue
                dtv = later[0]
            R[key] = dtv; R["timing_assumed"] = True
            WARN.append(f"REACTION TIMING ASSUMED: reaction.{key} was not set; defaulted to the after-close convention (pre = release-day close, post = next session): {dtv}. Disclosed in Source")
        if dtv not in ix:
            cand = [x for x in dates if (x < dtv if side < 0 else x > dtv)]
            if not cand:
                if key == "pre_date": status = "missing"; WARN.append(f"REACTION NOT SHOWN: pre-print date {dtv} is before the price history ({dates[0]}..{dates[-1]})")
                elif key == "post_date": status = "pending"; R["day2_date"] = None; WARN.append(f"REACTION PENDING: post-print close {dtv} is not in InSync yet (history ends {dates[-1]}); rerun once it is")
                else: R["day2_date"] = None
                continue
            new = cand[-1] if side < 0 else cand[0]; WARN.append(f"reaction.{key} {dtv} is not a trading day in the price file: using {new}"); R[key] = new
    def close(s, dt): return (R["closes"].get(s) or [None] * len(dates))[ix[dt]] if dt in ix else None
    if status == "ok" and close(sym, R["pre_date"]) is None: status = "missing"; WARN.append(f"REACTION NOT SHOWN: no {sym} close on the pre-print date {R['pre_date']}")
    if status == "ok" and close(sym, R["post_date"]) is None: status = "pending"; WARN.append(f"REACTION PENDING: no {sym} close on the post-print date {R['post_date']}; rerun once it is in")
    def ret(s, a_, b_, pr_=False): return rpct(close(s, b_), close(s, a_), "usd2") if pr_ else pct(close(s, b_), close(s, a_))
    ok_, has_pre = status == "ok", status != "missing"
    asof_ok = has_pre and R.get("asof_date") in ix
    rx = {"status": status, "pre_price": close(sym, R["pre_date"]) if has_pre else None, "post_price": close(sym, R["post_date"]) if ok_ else None,
          "current_price": close(sym, R["asof_date"]) if asof_ok else None,
          "chg": ret(sym, R["pre_date"], R["post_date"], True) if ok_ else None, "index_chg": ret(idx, R["pre_date"], R["post_date"]) if ok_ and idx in R["closes"] else None,
          "day2": ret(sym, R["post_date"], R["day2_date"]) if ok_ and R.get("day2_date") else None,
          "index_day2": ret(idx, R["post_date"], R["day2_date"]) if ok_ and R.get("day2_date") and idx in R["closes"] else None,
          "since": ret(sym, R["pre_date"], R["asof_date"], True) if asof_ok else None, "index_since": ret(idx, R["pre_date"], R["asof_date"]) if asof_ok and idx in R["closes"] else None,
          "peers": {p: ret(p, R["pre_date"], R["post_date"]) for p in R.get("peers", [])} if ok_ else {},
          "peers_day2": {p: ret(p, R["post_date"], R["day2_date"]) for p in R.get("peers", [])} if ok_ and R.get("day2_date") else {}}
    vols = R.get("volumes", {}).get(sym)
    if vols and ok_:
        pre_idx = ix[R["pre_date"]]; base_v = [x for x in vols[max(0, pre_idx - 5):pre_idx] if x]; avg = sum(base_v) / len(base_v) if base_v else None
        pv = vols[ix[R["post_date"]]]; dv2 = vols[ix[R["day2_date"]]] if R.get("day2_date") else None
        rx["vol_reaction_x"] = None if (not avg or pv is None) else pv / avg
        rx["vol_day2_x"] = None if (not avg or dv2 is None) else dv2 / avg
    if R.get("buyback_avg_price") and rx["current_price"]: rx["price_vs_buyback"] = pct(rx["current_price"], R["buyback_avg_price"])
    rx["timing_assumed"] = bool(R.get("timing_assumed"))
    out["reaction"] = rx
    fp = lambda x: "—" if x is None else f"{PS}{q(x, 2):,.2f}"
    pend = lambda t: "pending" if status == "pending" else t
    T.update({"reaction.pre_price": fp(rx["pre_price"]), "reaction.post_price": pend(fp(rx["post_price"])), "reaction.current_price": fp(rx["current_price"]),
              "reaction.status": status, "reaction.timing_assumed": "yes" if rx["timing_assumed"] else "", "reaction.chg": pend(pcn(rx["chg"])), "reaction.index_chg": pcn(rx["index_chg"]), "reaction.day2": pcn(rx["day2"]), "reaction.index_day2": pcn(rx["index_day2"]),
              "reaction.since": pcn(rx["since"]), "reaction.index_since": pcn(rx["index_since"]),
              "reaction.vol_reaction_x": "—" if rx.get("vol_reaction_x") is None else f"{q(rx['vol_reaction_x'], 2)}", "reaction.vol_day2_x": "—" if rx.get("vol_day2_x") is None else f"{q(rx['vol_day2_x'], 2)}",
              "reaction.vs_buyback": "—" if rx.get("price_vs_buyback") is None else f"{q(abs(rx['price_vs_buyback']), 1)}", "reaction.index": idx})
    for p, val in rx["peers"].items(): T[f"reaction.peer.{p}"] = pcn(val)
    for p, val in rx["peers_day2"].items(): T[f"reaction.peer_day2.{p}"] = pcn(val)

    VL = dict(d.get("valuation", {}))
    def eps_proxy():
        fw = d.get("forward", {}); e0, e1 = (fw.get("eps_fy0") or {}).get("post"), (fw.get("eps_fy1") or {}).get("post")
        if e0 and e1 and e0 > 0 and e1 > 0: return (min(e0, e1), max(e0, e1)), "forward EPS"
        em = next((k for k, m_ in M.items() if str(m_.get("resolved_code", "")).split("-")[0] in ("IS_P_128", "IS_P_127")), None)
        if not em: return None, None
        nper = {"Q": 4, "H": 2}.get(cad, 1); xs = [x for x in (M[em].get("values") or [])[-nper:] if x is not None]
        if len(xs) < nper or sum(xs) <= 0: return None, None
        return (sum(xs), sum(xs)), "trailing reported EPS"
    def ntm_pick(k):
        if VL.get(k + "_adj_ntm") is not None: return VL[k + "_adj_ntm"], "adj"
        if VL.get(k + "_gaap_ntm") is not None: return VL[k + "_gaap_ntm"], "reported"
        return None, None
    pe_v = ntm_pick("pe")[0]; px_ = rx.get("current_price"); band, eb = eps_proxy()
    if not px_: px_ = next((x for x in reversed((R.get("closes") or {}).get(sym) or []) if x), None)
    out["valuation_check"] = None
    if pe_v is not None and px_ and band and (d["reaction"].get("price_currency") or d["company"].get("reporting_currency")) == d["company"].get("reporting_currency", "USD"):
        lo_, hi_ = px_ / band[1], px_ / band[0]
        ok_ = lo_ / 4 <= pe_v <= hi_ * 4
        out["valuation_check"] = {"pe_vendor": pe_v, "implied_low": lo_, "implied_high": hi_, "basis": eb, "ok": ok_}
        if not ok_:
            WARN.append(f"VALUATION IMPLAUSIBLE: InSync P/E (NTM) {pe_v:.2f}x vs {lo_:.1f}x-{hi_:.1f}x implied by the price {px_:,.2f} and {eb}: "
                        "market cap, EV, NTM multiples and the own-history table print as dashes (verify the vendor valuation before quoting any)")
            for k_ in ("market_cap_m", "ev_m", "pe_adj_ntm", "ev_ebitda_adj_ntm", "pe_gaap_ntm", "ev_ebitda_gaap_ntm", "pb"): VL[k_] = None
            VL["history"] = None
    (pe_n, pe_b), (eve_n, eve_b) = ntm_pick("pe"), ntm_pick("ev_ebitda")
    out["valuation_ntm_basis"] = {"pe": pe_b, "ev_ebitda": eve_b}
    T.update({"val.mcap": fmt(VL.get("market_cap_m"), mk(abs(VL.get("market_cap_m") or 0), "bn")), "val.ev": fmt(VL.get("ev_m"), mk(abs(VL.get("ev_m") or 0), "bn")),
              "val.pe_ntm": "n/a" if (out["valuation_check"] or {}).get("ok") is False else fmt(pe_n, "x"), "val.ev_ebitda_ntm": fmt(eve_n, "x"), "val.pb": fmt(VL.get("pb"), "x"),
              "val.pe_ntm_basis": pe_b or "", "val.ev_ebitda_ntm_basis": eve_b or ""})
    SI_ = d.get("short_interest") or {"status": "not_fetched", "us": is_us_region(d["company"].get("region"))}
    SIP = short_interest_parts(SI_); out["short_interest"] = dict(SI_, printed=SIP["text"])
    LC_ = d.get("last_close") or {}
    lc_txt = f"{ccy_symbol(LC_.get('currency') or d['reaction'].get('price_currency') or d['company'].get('reporting_currency', 'USD'))}{q(LC_['price'], 2):,.2f}" if LC_.get("price") is not None else ""
    if not lc_txt: WARN.append("LAST CLOSE NOT SHOWN: data.json has no last_close (no recent InSync close); the masthead line prints Short Interest alone, or no line when short interest has no data either")
    out["last_close"] = dict(LC_, printed=lc_txt or None)
    T.update({"si.text": SIP["text"] or "—", "si.days": SIP["days"], "si.pct": SIP["pct"], "si.date": SIP["date"], "top.close": lc_txt or "—", "top.line": top_line(lc_txt, SIP["text"])})
    VK = {"P/E_Adj_Ratio": "pe", "P/E_Ratio": "pe_gaap", "EV/EBITDA_Adj": "ev_ebitda", "EV/EBITDA": "ev_ebitda_gaap", "P/B_Ratio": "pb", "EV/Sales": "ev_sales"}
    out["valuation_history"] = {}
    for mname, h in (VL.get("history") or {}).items():
        kk = VK.get(mname)
        if not kk or h.get("ltm") is None: continue
        y1, y3 = h.get("y1") or {}, h.get("y3") or {}
        o = {"ltm": h["ltm"], "avg1y": y1.get("avg"), "avg3y": y3.get("avg"), "min3y": y3.get("min"), "max3y": y3.get("max")}
        o["vs1y"] = rpct(o["ltm"], o["avg1y"], "x"); o["vs3y"] = rpct(o["ltm"], o["avg3y"], "x")
        out["valuation_history"][kk] = o
        fx = lambda x: fmt(x, "x")
        T.update({f"val.hist.{kk}.ltm": fx(o["ltm"]), f"val.hist.{kk}.avg1y": fx(o["avg1y"]), f"val.hist.{kk}.avg3y": fx(o["avg3y"]),
                  f"val.hist.{kk}.min3y": fx(o["min3y"]), f"val.hist.{kk}.max3y": fx(o["max3y"]), f"val.hist.{kk}.vs1y": pcn(o["vs1y"]), f"val.hist.{kk}.vs3y": pcn(o["vs3y"])})

    out["forward"] = {}
    for key, f in d.get("forward", {}).items():
        k = f.get("fmt", "usd2"); k = mk(max(abs(f["pre"] or 0), abs(f["post"] or 0)), k) if k in ("bn", "m") else k
        c_ = rpct(f["post"], f["pre"], k); out["forward"][key] = {"chg": c_, "code": f.get("pre_code")}
        T[f"fwd.{key}.pre"] = fmt(f["pre"], k); T[f"fwd.{key}.post"] = fmt(f["post"], k); T[f"fwd.{key}.chg"] = "n.m." if crosses(f["post"], f["pre"]) else pcn(c_)
        T[f"fwd.{key}.pre_n"] = str(f.get("pre_count", "")); T[f"fwd.{key}.post_n"] = str(f.get("post_count", "")); T[f"fwd.{key}.post_down"] = str(f.get("post_down", ""))
        T[f"fwd.{key}.label"] = f.get("label", key)

    GL = cfg.get("guide_vs_frozen"); GL = [GL] if isinstance(GL, dict) else (GL or [])
    out["guide_vs_frozen"] = []
    def _rtxt(r_):
        lo, hi = r_
        if lo is not None and hi is not None: return pcn(lo, 0) if lo == hi else f"{pcn(lo, 0)} to {pcn(hi, 0)}"
        return f"at least {pcn(lo, 0)}" if lo is not None else f"up to {pcn(hi, 0)}"
    def _pos(x, r_):
        if x is None or r_ is None: return "—"
        lo, hi = r_
        return "below the guided range" if (lo is not None and x < lo) else ("above the guided range" if (hi is not None and x > hi) else "within the guided range")
    FYA = {x.get("metric"): x for x in ((d.get("fy_guide") if isinstance(d.get("fy_guide"), list) else [d["fy_guide"]] if d.get("fy_guide") else []))}
    for gi, G in enumerate(GL):
        gp_ = "guide." if gi == 0 else f"guide{gi+1}."
        if G.get("forward") not in d.get("forward", {}): WARN.append(f"guide_vs_frozen: forward series {G.get('forward')} missing (not comparable or not fetched)"); continue
        mrow = M[G["metric"]]; fwd = d["forward"][G["forward"]]
        fpre, fpost = fwd["pre"], fwd["post"]
        if fwd.get("pre_code") and mrow.get("resolved_code") and fwd["pre_code"] != mrow["resolved_code"]:
            WARN.append(f"guide_vs_frozen {G['metric']}: the forward consensus is on {fwd['pre_code']}, the graded line item is {mrow['resolved_code']}; vs-guide left blank")
            fpre = fpost = None
        if G.get("mode") == "growth":
            row = FYA.get(G["metric"], {})
            yy = f"{int(d['period']['fy_label'][2:]) - 1:02d}"
            bv = fy_actual(G["metric"], yy) if G.get("base", "fy_prior") == "fy_prior" else out["derived"].get(G["base"])
            gtxt = G.get("guide_text") or row.get("new_text") or row.get("new_raw") or mrow.get("guide_fy_new_text"); ptxt = G.get("prior_text") or row.get("prior_text") or row.get("prior_raw") or mrow.get("guide_fy_prior_text")
            gr, pr_ = parse_growth_words(gtxt), parse_growth_words(ptxt)
            kf, kb_ = fwd.get("fmt", "usd2"), fwd.get("fmt", mrow["fmt"])
            o = {"base": bv, "implied": rpct(fpre, bv, kf, kb_), "implied_post": rpct(fpost, bv, kf, kb_), "range": gr, "prior_range": pr_}
            o["pos"] = _pos(o["implied"], gr); o["pos_post"] = _pos(o["implied_post"], gr); o["prior_pos"] = _pos(o["implied"], pr_)
            out["guide_vs_frozen"].append(o)
            if bv is None: WARN.append(f"guide_vs_frozen {G['metric']}: FY{yy} actual incomplete (needs {', '.join(PER.fy_parts(cad, 2000 + int(yy)))})")
            if gr is None: WARN.append(f"guide_vs_frozen {G['metric']}: no growth wording parsed from '{gtxt}'")
            T.update({gp_ + "implied_growth": pcn(o["implied"]), gp_ + "implied_growth_post": pcn(o["implied_post"]), gp_ + "guide_range": _rtxt(gr) if gr else "—",
                      gp_ + "prior_range": _rtxt(pr_) if pr_ else "—", gp_ + "pos": o["pos"], gp_ + "pos_post": o["pos_post"], gp_ + "prior_pos": o["prior_pos"],
                      gp_ + "base": fmt(bv, fwd.get("fmt", mrow["fmt"])), gp_ + "base_label": f"FY{yy}", gp_ + "guide_text": gtxt or "—",
                      gp_ + "frozen": fmt(fwd["pre"], fwd.get("fmt", "usd3")), gp_ + "frozen_n": str(fwd.get("pre_count", "")), gp_ + "metric": mrow["label"],
                      gp_ + "post": fmt(fwd["post"], fwd.get("fmt", "usd3"))})
            FYA.setdefault(G["metric"], {})["_growth"] = (gp_, o)
            continue
        gn_ = mrow.get("guide_fy_new") if G.get("basis") == "fy" else mrow.get("guide_new")
        if gn_:
            kf = fwd.get("fmt", "usd2")
            o = {"mid": rpct(mid(gn_), fpre, kf), "high": rpct(gn_[1], fpre, kf), "low": rpct(gn_[0], fpre, kf), "mid_vs_post": rpct(mid(gn_), fpost, kf)}
            out["guide_vs_frozen"].append(o)
            T[gp_ + "mid_vs_frozen"] = pcn(o["mid"]); T[gp_ + "high_vs_frozen"] = pcn(o["high"]); T[gp_ + "low_vs_frozen"] = pcn(o["low"]); T[gp_ + "mid_vs_post"] = pcn(o["mid_vs_post"])
            T[gp_ + "frozen"] = fmt(fwd["pre"], fwd.get("fmt", "usd3")); T[gp_ + "frozen_n"] = str(fwd.get("pre_count", "")); T[gp_ + "metric"] = mrow["label"]

    FYL = d.get("fy_guide"); FYL = [FYL] if isinstance(FYL, dict) else (FYL or [])
    out["fy_guide"] = []
    def _qw(q_, s_): return (QUAL_WORD[q_] + s_) if (q_ and s_ and s_ != "—") else s_
    for fi, FY in enumerate(FYL):
        px = "fy." if fi == 0 else f"fy{fi+1}."
        k = FY.get("fmt", "int"); o = {}
        qn, qp = guide_qualifier(FY.get("new_raw")), guide_qualifier(FY.get("prior_raw"))
        _qr = {"ceiling": -1, None: 0, "floor": 1}
        if k in ("bn", "m"): k = mk(max([abs(x) for x in list(FY.get("prior") or []) + list(FY.get("new") or []) + [FY.get("orig_target")] if x is not None] or [0]), k)
        o["cut_vs_orig"] = rpct(mid(FY["new"]), FY["orig_target"], k) if (FY.get("orig_target") and FY.get("new")) else None
        o["cut_units"] = rdif(mid(FY["prior"]), mid(FY["new"]), k) if (FY.get("prior") and FY.get("new")) else None
        o["change"] = rdif(mid(FY["new"]), mid(FY["prior"]), k) if (FY.get("prior") and FY.get("new")) else None
        o["change_pct"] = rpct(mid(FY["new"]), mid(FY["prior"]), k) if (FY.get("prior") and FY.get("new")) else None
        o["direction"] = None if o["change"] is None else ("raised" if o["change"] > 0 else "lowered" if o["change"] < 0 else
                                                        "raised" if _qr[qn] > _qr[qp] else "lowered" if _qr[qn] < _qr[qp] else "reaffirmed")
        o["implied_next"] = [x - FY["ytd_value"] for x in FY["new"]] if (FY.get("ytd_value") is not None and FY.get("new")) else None
        mrow = M.get(FY.get("metric") or "", {}); Fd = d.get("forward", {})
        fk = FY.get("forward") or next((c for c in ([{"EPS": "eps", "SALES": "rev"}.get(mrow.get("consensus_metric") or "", (mrow.get("consensus_metric") or "").lower()) + "_fy0"] if mrow.get("consensus_metric") else [])
                                        + ({"revenue": ["rev_fy0"], "eps": ["eps_fy0"]}.get(FY.get("metric"), [])) if c in Fd), None)
        cf, cfn, cs = None, None, None
        if fk: cf, cfn, cs = Fd[fk]["pre"], Fd[fk]["post"], "InSync"; o["cons_counts"] = (Fd[fk].get("pre_count"), Fd[fk].get("post_count"))
        elif mrow.get("consensus_fy"): cf, cs = mrow["consensus_fy"]["mean"], "InSync"; o["cons_counts"] = (mrow["consensus_fy"].get("count"), (mrow.get("consensus_fy_next") or {}).get("count"))
        if cfn is None and mrow.get("consensus_fy_next"): cfn = mrow["consensus_fy_next"]["mean"]
        gz = FYA.get(FY.get("metric"), {}).get("_growth")
        _grow = str(k).startswith("pct") and not str(mrow.get("fmt", "")).startswith("pct")
        if _grow:
            cf, cfn = (gz[1]["implied"], gz[1]["implied_post"]) if gz else (None, None)
            if not gz: WARN.append(f"fy_guide {FY.get('metric')}: a growth guide on a level line needs a guide_vs_frozen growth entry; consensus left blank")
        o["consensus_frozen"], o["consensus_post"], o["consensus_src"] = cf, cfn, cs
        nm = mid(FY.get("new")) if FY.get("new") else None; pm = mid(FY.get("prior")) if FY.get("prior") else None
        kd = "rate" if _grow else mrow.get("kind", "level")
        dlt = (lambda a_, b_: rpct(a_, b_, k)) if kd == "level" else (lambda a_, b_: bp(a_, b_))
        o["new_mid_vs_cons"] = dlt(nm, cf) if (nm is not None and cf is not None) else None
        o["prior_mid_vs_cons"] = dlt(pm, cf) if (pm is not None and cf is not None) else None
        _nr_ = FY.get("new"); _nr_ = ((_nr_[0], None) if qn == "floor" else (None, _nr_[1]) if qn == "ceiling" else _nr_) if _nr_ else _nr_
        o["cons_pos"] = _pos(cf, _nr_) if (cf is not None and _nr_) else "—"
        if cf is not None:
            T[px + "consensus"] = fmt(cf, k); T[px + "consensus_src"] = cs
            gz = FYA.get(FY.get("metric"), {}).get("_growth")
            if gz: T[px + "consensus_growth"] = T[gz[0] + "implied_growth"]
        if FY.get("consensus_next") is None and cfn is not None:
            FY["consensus_next"] = cfn
            _nr = (Fd[fk].get("post_status") == "not_revised") if fk else bool((mrow.get("consensus_fy_next") or {}).get("not_revised"))
            FY.setdefault("consensus_next_tag", "InSync pre-print" if _nr else "InSync post-print")
        T[px + "new_mid_vs_cons"] = (pcn(o["new_mid_vs_cons"]) if kd == "level" else bps(o["new_mid_vs_cons"])) if o["new_mid_vs_cons"] is not None else "—"
        T[px + "prior_mid_vs_cons"] = (pcn(o["prior_mid_vs_cons"]) if kd == "level" else bps(o["prior_mid_vs_cons"])) if o["prior_mid_vs_cons"] is not None else "—"
        T[px + "cons_pos"] = o["cons_pos"]
        out["fy_guide"].append(o)
        T.update({px + "prior": FY.get("prior_text") or _qw(qp, rng(FY.get("prior"), k)), px + "new": FY.get("new_text") or _qw(qn, rng(FY.get("new"), k)), px + "orig": fmt(FY.get("orig_target"), k), px + "cut_vs_orig": pcn(o["cut_vs_orig"]),
                  px + "cut_units": fmt(o["cut_units"], k) if o["cut_units"] is not None else "—", px + "implied_next": rng(o["implied_next"], k) if o["implied_next"] else "—",
                  px + "ytd": FY.get("ytd_text", "—"), px + "consensus_next": fmt(FY.get("consensus_next"), k) if FY.get("consensus_next") is not None else "—", px + "label": FY["label"],
                  px + "change": ("—" if o["change"] is None else ("+" if (o["change"] > 0 and nz(fmt(o["change"], k))) else "") + fmt(o["change"], k)), px + "change_pct": pcn(o["change_pct"]), px + "direction": o["direction"] or "—"})

    for k2, v2 in d.get("facts", {}).items(): T[f"f.{k2}"] = str(v2)
    C = d["company"]; PD = d["period"]
    if cfg.get("primary_kpi") in M: T["kpi.primary"] = M[cfg["primary_kpi"]]["label"]
    T.update({"co.name": C["name"], "co.ticker": C["ticker"], "period": PD["label"], "period.next": PD["next_label"], "period.fy": PD["fy_label"],
              "consensus.frozen_date": d["consensus"]["frozen_date"], "consensus.post_date": d["consensus"]["post_print_date"], "consensus.source": d["consensus"]["frozen_source"]})
    out["fy_rows"] = FYL
    json.dump(out, open(os.path.join(W, "computed.json"), "w", encoding="utf-8"), indent=1, default=str, ensure_ascii=False)
    print(f"computed.json written: {len(out['metrics'])} metrics, {len(T)} tokens")
    for w in WARN: print("WARN:", w, file=sys.stderr)

if __name__ == "__main__": guarded("compute", main)
