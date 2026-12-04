#!/usr/bin/env python3
"""
KPI-relevance build gate for the Earnings Wrap.

Source of truth: the LIVE InSync MCP KPI universe resolved by the Step 0 ladder
(mcp_top_kpi, else kpi_rank). Checks that the wrap's declared Primary
KPI (the "<name> (Primary KPI)" tag in the Event Snapshot) is a real KPI for the company,
and picks that Primary KPI mechanically when several universe entries compete.

There is NO local KPI file and no file-based mode. Every KPI name and every KPI number in
a wrap traces to a live MCP call recorded in the config, so KPI relevance cannot drift with
a stale spreadsheet and cannot differ between two installs.

Tiers:
  PASS  (exit 0) - matches a member of the live MCP KPI universe.
  WARN  (exit 0) - matches, with provenance kpi_rank: legitimate tier, but the note
                   must disclose it in kpiCap and sources.
  WARN  (exit 0) - provenance "none" with an empty universe: both tiers ran and found no KPI.
                   The wrap builds on the financial spine with no KPI table, disclosed.
  FAIL  (exit 2) - matches no member, OR the universe is empty under a KPI tier (the ladder
                   was not run), OR provenance "none" with a non-empty universe.

Usage:
  python kpi_gate.py --check-mcp "Primary KPI name" "name1;name2;..." [provenance]
  python kpi_gate.py --pick-primary "name~tags~value~unit;..."
  python kpi_gate.py --pick-secondary "name~tags~value~unit;..."
  python kpi_gate.py --rank PERIOD PRIOR FILE [FILE ...]   (kpi_rank tier, see SKILL.md Step 0)
  python kpi_gate.py --selftest-mcp
"""
import json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kpi_rank
from saved_reply import load_reply_file

STOP = {"total","market","the","and","for","per","adj","non","gaap","revenue","sales",
        "rate","margin","quarterly","ending","net","inc","corp","company","of","ex","gas",
        "consensus","tracked","actual","primary","kpi"}

def toks(s):
    return [t for t in re.split(r"[^a-z0-9]+", (s or "").lower()) if len(t) >= 4 and t not in STOP]

def overlap(a, b):
    for x in a:
        for y in b:
            if x == y:
                return True
            n = 0
            while n < len(x) and n < len(y) and x[n] == y[n]:
                n += 1
            if n >= 5:
                return True
    return False


TAG_RANK = ["driver_kpi", "earnings_flash_kpi", "company_kpi", "industry_kpi"]

def pick_secondary_kpi(entries):
    if not entries:
        return (None, "empty universe")
    primary, _ = pick_primary_kpi(entries)
    rest = [e for e in entries if e.get("name") != primary]
    if not rest:
        return (None, "universe holds only the Primary KPI")
    name, why = pick_primary_kpi(rest)
    return (name, "primary %r removed; %s" % (primary, why))


def pick_primary_kpi(entries):
    if not entries:
        return (None, "empty universe")
    def tags(e):
        return [t for t in str(e.get("tags", "")).split("|") if t]
    if not any(tags(e) for e in entries):
        return (None, "TAGLESS UNIVERSE - cannot be ranked mechanically. Every entry carries no "
                      "tag, so the tie-break has nothing to rank on and would return whichever "
                      "name you listed first. An untagged company is the kpi_rank tier: take "
                      "the primary and secondary that `kpi_gate.py --rank` prints.")
    pool, why = list(entries), "no ranked tag present, whole universe considered"
    for tag in TAG_RANK:
        hit = [e for e in entries if tag in tags(e)]
        if hit:
            pool, why = hit, "highest-priority tag present is %s (%d candidate%s)" % (
                tag, len(hit), "" if len(hit) == 1 else "s")
            break
    best = max(range(len(pool)), key=lambda i: (len(tags(pool[i])), -i))
    e = pool[best]
    tied = [x for x in pool if len(tags(x)) == len(tags(e))]
    if len(tied) > 1 and all(x.get("value") is not None for x in tied) and len({x.get("unit") for x in tied}) == 1             and tied[0].get("unit"):
        e = max(tied, key=lambda x: (abs(x["value"]), -pool.index(x)))
        return (e["name"], "%s; tag count %d tied %d ways, won on latest-quarter size %s %s, MCP order index %d"
                % (why, len(tags(e)), len(tied), e["value"], e["unit"], entries.index(e)))
    return (e["name"], "%s; won on tag count %d, MCP order index %d"
            % (why, len(tags(e)), entries.index(e)))

def _entries(arg):
    out = []
    for p in arg.split(";"):
        if not p.strip(): continue
        f = p.split("~") + ["", "", ""]
        try: v = float(f[2].replace(",", "")) if f[2].strip() else None
        except ValueError: v = None
        out.append({"name": f[0], "tags": f[1], "value": v, "unit": f[3].strip() or None})
    return out

def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())

MCP_TIERS = ("mcp_top_kpi", "kpi_rank")

def classify_mcp(wrap_primary, universe, provenance="mcp_top_kpi"):
    prov = (provenance or "mcp_top_kpi").strip().lower()
    if prov == "none":
        if [u for u in universe if str(u).strip()]:
            return ("FAIL", wrap_primary, None, prov,
                    "provenance 'none' means Step 0 found no KPI, but the universe is not empty")
        return ("WARN", wrap_primary, None, prov,
                "no KPI universe: both Step 0 tiers ran and found nothing")
    if prov not in MCP_TIERS:
        return ("FAIL", wrap_primary, None, prov,
                "unknown provenance: expected one of " + ", ".join(MCP_TIERS))
    if not [u for u in universe if str(u).strip()]:
        return ("FAIL", wrap_primary, None, prov,
                "EMPTY MCP KPI universe - run Step 0 (top_kpi, else kpi_gate.py --rank) "
                "before building")
    wt = toks(wrap_primary); wn = _norm(wrap_primary)
    tier = "WARN" if prov == "kpi_rank" else "PASS"
    _specific = toks(wrap_primary)
    if not _specific and len(re.split(r"[^A-Za-z0-9]+", str(wrap_primary or "").strip())) < 2:
        return ("FAIL", wrap_primary, None, prov,
                "%r is a single generic term, not an operating driver. The Primary KPI names "
                "the ONE line that explains this quarter for this issuer - a segment, a "
                "geography, a product line, a volume or a rate - so it reads like 'Data Center "
                "Revenue' or 'Regulated Electric Revenue', never 'Revenue'. Pick it "
                "mechanically from the tagged universe with --pick-primary."
                % wrap_primary)
    for name in universe:
        if wn and wn == _norm(name):
            return (tier, wrap_primary, name, prov, "")
    for name in universe:
        nn = _norm(name)
        if wn and nn and (wn in nn or nn in wn):
            return (tier, wrap_primary, name, prov, "")
    for name in universe:
        if overlap(wt, toks(name)):
            return (tier, wrap_primary, name, prov, "")
    return ("FAIL", wrap_primary, None, prov, "matches no member of the MCP KPI universe")

def report_mcp(tier, wrap_primary, matched, provenance, why):
    tag = {"PASS":"[PASS]","WARN":"[WARN]","FAIL":"[FAIL]"}[tier]
    print(f"{tag} wrap Primary KPI: {wrap_primary!r}")
    print(f"       MCP KPI provenance: {provenance}")
    if tier == "PASS":
        print(f"       -> matches a live MCP KPI: {matched!r}.")
    elif tier == "WARN" and provenance == "none":
        print(f"       -> {why}. Build on the financial spine; Section 6 shows no KPI table and "
              "its caption says so.")
    elif tier == "WARN":
        print(f"       -> matches a ranked MCP line item: {matched!r}.")
        print("       -> tier kpi_rank is allowed; disclose it in kpiCap and sources.")
    else:
        print(f"       -> {why} -> BUILD BLOCKED.")


RANK_PROBE_CAP, RANK_UNIVERSE_CAP = 40, 6
_SUFFIX = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def _bare(p):
    return re.sub(r"^R\d*-", "", str(p or "")).strip()


def _amount(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"(-?\d[\d,]*\.?\d*|-?\.\d+)\s*([KkMBT])?(?![A-Za-z])", str(v))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "")) * _SUFFIX.get((m.group(2) or "").upper(), 1.0)
    except ValueError:
        return None


def _harvest(x, h, in_meta=False):
    """Walk saved MCP replies, exactly as returned (either edition's field names)."""
    if isinstance(x, list):
        for v in x:
            _harvest(v, h, in_meta)
        return
    if not isinstance(x, dict):
        return
    if "insync_subindustry" in x and not in_meta:
        h["company"].append(x)
        return
    lt = x.get("LTCODE") or x.get("ltcode") or x.get("metric")
    name = x.get("LINEITEM") or x.get("line_item") or x.get("name")
    fp = x.get("FISCALPERIOD", x.get("fiscal_period"))
    if isinstance(lt, str) and lt:
        if name:
            h["names"].setdefault(lt, str(name))
        if fp is not None:
            kind = "est" if ("BROKERCOUNT" in x or "broker_count" in x) else "act"
            h.setdefault("ccy", []).append({"LTCODE": lt, "VALUE": x.get("VALUE", x.get("value")),
                                            "currency": x.get("currency") or x.get("CURRENCY"),
                                            "_kind": "estimate" if kind == "est" else "actual"})
            h[kind].append((lt, _bare(fp), x.get("VALUE", x.get("value")),
                            x.get("SOURCE_DERIVED") or x.get("source_derived") or ""))
        elif not in_meta and name:
            h["items"].append({"ltcode": lt, "name": str(name), "tags": x.get("tags") or ""})
        return
    for k, v in x.items():
        if in_meta and isinstance(v, dict) and "line_item" in v and "metric" not in v:
            h["names"].setdefault(k, str(v["line_item"]))
        _harvest(v, h, in_meta or k == "meta")


def rank_untagged(payloads, period, prior):
    """The kpi_rank tier. Without probe rows: the ltcodes to probe. With them: the ranked universe,
    taken from the top, keeping lines with a printed and a year-ago actual and printed-quarter consensus."""
    h = {"company": [], "items": [], "names": {}, "act": [], "est": []}
    for p in payloads:
        _harvest(p, h)
    co = next((c for c in h["company"] if c.get("match_type") == "exact_ticker"), (h["company"] or [{}])[0])
    ind, sub = co.get("industry") or "", co.get("insync_subindustry") or ""
    sector = kpi_rank.detect_sector(ind, sub)
    cands = {}
    for it in h["items"]:
        cands.setdefault(it["ltcode"], dict(it))
    for lt in kpi_rank.sector_codes(sector):
        cands.setdefault(lt, {"ltcode": lt, "name": lt, "tags": ""})
    for lt, c in cands.items():
        if c["name"] == lt:
            c["name"] = h["names"].get(lt, lt)
    if not h["act"] and not h["est"]:
        order = sorted((c for c in cands.values() if c["ltcode"] not in kpi_rank.SPINE), key=kpi_rank._kind)
        codes = list(dict.fromkeys(kpi_rank.sector_codes(sector) + [c["ltcode"] for c in order]))
        codes = codes[:RANK_PROBE_CAP]
        groups = kpi_rank.probe_groups(codes, {lt: c["name"] for lt, c in cands.items()})
        out = {"probe": groups[0] if groups else [], "sector": sector, "candidates": len(cands)}
        if len(groups) > 1:
            out["probe_alone"] = groups[1]
        return out
    P, Y = _bare(period), _bare(prior)
    act, est, src = {}, {}, {}
    for rows, into in ((h["act"], act), (h["est"], est)):
        for lt, fp, v, s in rows:
            a = _amount(v)
            if a is not None:
                into.setdefault((lt, fp), a)
                if into is act and s and fp == P:
                    src[lt] = s
    pool = [dict(c, has_consensus=(lt, P) in est, has_data=(lt, P) in act,
                 value=est.get((lt, P), act.get((lt, P))), source=src.get(lt, ""),
                 periods=len([k for k in act if k[0] == lt]) + len([k for k in est if k[0] == lt]))
            for lt, c in cands.items()]
    res = kpi_rank.rank_kpis(pool, ind, sub, kpi_rank.reporting_currency(h.get("ccy")), rows=h.get("ccy"))
    uni, skipped = [], []
    for c in res["kpis"]:
        lt = c["ltcode"]
        why = [w for w, ok in (("no printed-quarter actual", (lt, P) in act), ("no year-ago actual", (lt, Y) in act),
                               ("no printed-quarter consensus", (lt, P) in est)) if not ok]
        if why:
            skipped.append({"ltcode": lt, "name": c["name"], "reason": "; ".join(why)})
        elif len(uni) < RANK_UNIVERSE_CAP:
            uni.append(c)
    names = [c["name"] for c in uni]
    return {"basis": res["basis"], "sector": res["sector"], "period": P, "priorPeriod": Y,
            "candidates": len(cands), "universe": names, "ltcodes": [c["ltcode"] for c in uni],
            "primary": names[0] if names else None, "secondary": names[1] if len(names) > 1 else None,
            "skipped": skipped, "warnings": res["warnings"]}


def _no_secondary_ok(r):
    """The note contract takes a one-member universe with no secondaryKpi, and still asks for one
    when the universe has two members."""
    import render_wrap
    def asks(uni):
        cfg = {"kpiUniverse": uni, "primaryKpi": r.get("primary"), "kpiProvenance": "kpi_rank"}
        return any("no secondaryKpi" in f for f in render_wrap.note_contract(cfg))
    return not asks(r.get("universe") or []) and asks((r.get("universe") or []) + ["Other KPI"])


def _rank_selftest():
    def items(*p):
        return {"status": "success", "data": [{"ltcode": lt, "name": n, "tags": ""} for lt, n in p]}

    def rows(est, *r):
        return {"status": "success", "data": [dict({"LTCODE": lt, "LINEITEM": lt, "FISCALPERIOD": fp, "VALUE": v,
                                                     "SOURCE_DERIVED": "Company"}, **({"BROKERCOUNT": 4} if est else {}))
                                              for lt, fp, v in r]}
    co = {"status": "success", "data": {"success": [{"ticker": "X", "match_type": "exact_ticker",
                                                     "industry": "Technology Hardware",
                                                     "insync_subindustry": "Semiconductors"}]}}
    srch = items(("KM_S_1", "Smartphone - Shipment"), ("KM_S_3", "Mobile Phones units (mil)"),
                 ("SD_S_10", "Memory - Revenue"), ("SD_S_11", "DX - Revenue"), ("SD_S_12", "DS - Operating Profit"),
                 ("SD_S_13", "New Segment - Revenue"), ("IS_P_101", "Revenue"))
    A = rows(False, ("SD_S_10", "3Q26", "KRW 26T"), ("SD_S_10", "3Q25", "KRW 20T"), ("SD_S_11", "3Q26", "KRW 44T"),
             ("SD_S_11", "3Q25", "KRW 43T"), ("SD_S_12", "3Q26", "KRW 7T"), ("SD_S_12", "3Q25", "KRW 4T"),
             ("SD_S_13", "3Q26", "KRW 90T"), ("KM_S_1", "3Q26", "57.44k"), ("KM_S_1", "3Q25", "55k"),
             ("KM_S_3", "3Q26", "57.4"), ("KM_S_3", "3Q25", "55"))
    E = rows(True, ("SD_S_10", "3Q26", "KRW 25T"), ("SD_S_11", "3Q26", "KRW 45T"), ("SD_S_12", "3Q26", "KRW 6T"),
             ("SD_S_13", "3Q26", "KRW 91T"), ("KM_S_1", "3Q26", "58k"), ("KM_S_3", "3Q26", "58"))
    v6co = {"status": "success", "data": {"companies": [{"ticker": "B", "industry": "Banking",
                                                         "insync_subindustry": "Diversified Banks", "match_type": None}]}}
    v6A = {"status": "success", "meta": {"series": [{"identifier": "1", "metric": "IS_P_202", "line_item": "NII"}]},
           "data": [{"identifier": "1", "metric": "IS_P_202", "fiscal_period": fp, "value": v, "source_derived": "Company"}
                    for fp, v in (("3Q26", 5.0e9), ("3Q25", 4.6e9))]}
    v6E = {"status": "success", "data": [{"identifier": "1", "metric": "IS_P_202", "fiscal_period": "3Q26",
                                          "value": 4.9e9, "broker_count": 9}]}
    cases = []
    p = rank_untagged([co, srch], "3Q26", "3Q25")
    cases.append(("rank: probe list, revenue lines first, spine left out",
                  p.get("probe", [])[:3] == ["SD_S_10", "SD_S_11", "SD_S_13"] and "IS_P_101" not in p.get("probe", [])))
    r = rank_untagged([co, srch, A, E], "3Q26", "3Q25")
    cases.append(("rank: segment-rank order, largest revenue first", r.get("ltcodes", [])[:3] == ["SD_S_11", "SD_S_10", "SD_S_12"]
                  and r.get("primary") == "DX - Revenue" and r.get("basis") == "segment-rank"))
    cases.append(("rank: line with no year-ago actual skipped", any(s["ltcode"] == "SD_S_13" for s in r.get("skipped", []))))
    cases.append(("rank: ~1,000x shipment pair flagged", any("1,000x" in w for w in r.get("warnings", []))))
    b = rank_untagged([v6co, v6A, v6E], "3Q26", "3Q25")
    cases.append(("rank: bank uses the sector list (6.0.0 field names)", b.get("basis") == "sector-list"
                  and b.get("universe") == ["NII"]))
    cases.append(("rank: one-member universe, no secondary; note contract accepts it",
                  b.get("secondary") is None and _no_secondary_ok(b)))
    return cases


if __name__ == "__main__":
    argv = sys.argv[1:]
    if argv[:1] == ["--check-mcp"]:
        if len(argv) < 3:
            print('usage: kpi_gate.py --check-mcp "<Primary KPI>" "<name1;name2;...>" [provenance]')
            sys.exit(1)
        name = argv[1]
        universe = [u.strip() for u in argv[2].split(";") if u.strip()]
        provenance = argv[3] if len(argv) > 3 else "mcp_top_kpi"
        tier, wp, matched, prov, why = classify_mcp(name, universe, provenance)
        report_mcp(tier, wp, matched, prov, why)
        print(f"       MCP KPI universe ({len(universe)}): {universe}")
        sys.exit(2 if tier == "FAIL" else 0)
    if argv[:1] == ["--pick-primary"]:
        if len(argv) < 2:
            print('usage: kpi_gate.py --pick-primary "<name~tags~value~unit;...>"'); sys.exit(1)
        ents = _entries(argv[1])
        nm, why = pick_primary_kpi(ents)
        print("PRIMARY KPI: %s\n     reason: %s" % (nm, why))
        sys.exit(0 if nm else 2)
    if argv[:1] == ["--pick-secondary"]:
        if len(argv) < 2:
            print('usage: kpi_gate.py --pick-secondary "<name~tags~value~unit;...>"'); sys.exit(1)
        ents = _entries(argv[1])
        nm, why = pick_secondary_kpi(ents)
        print("SECONDARY KPI: %s\n     reason: %s" % (nm, why))
        sys.exit(0 if nm else 2)
    if argv[:1] == ["--rank"]:
        if len(argv) < 4:
            print("usage: kpi_gate.py --rank PERIOD PRIOR FILE [FILE ...]"); sys.exit(1)
        out = rank_untagged([load_reply_file(f) for f in argv[3:]], argv[1], argv[2])
        print(json.dumps(out, indent=1, ensure_ascii=False))
        if "probe" in out and not out["probe"]:
            print("EMPTY: no candidate line to probe. Record kpiProvenance \"none\", kpiUniverse [] "
                  "and this JSON as kpiRank, and build on the financial spine: Section 6 shows no "
                  "KPI table and says so.")
            sys.exit(0)
        if "probe" in out:
            print("NEXT: get_actuals (printed and year-ago quarter) and get_estimates (printed quarter, plain call) "
                  "for the probe ltcodes; save both replies and re-run with them added. Any "
                  "probe_alone ltcodes (named in a currency) go in calls of their own, never with the "
                  "probe ltcodes.")
            sys.exit(0)
        if not out["universe"]:
            print("EMPTY: no line has a printed and a year-ago actual and printed-quarter consensus. "
                  "Record kpiProvenance \"none\", kpiUniverse [] and this JSON as kpiRank, and build "
                  "on the financial spine: Section 6 shows no KPI table and says so.")
        sys.exit(0)
    if argv[:1] == ["--selftest-mcp"]:
        uni = ["Data Center - Revenue By Segment", "Networking - Data Center Revenue"]
        disc = ["EUV - Revenue", "System - Revenue", "Bookings Value", "Backlog Value"]
        cases = [
            ("real KPI, top tier",             "Data Center revenue", uni,  "mcp_top_kpi",  "PASS"),
            ("fabricated KPI",                 "Bitcoin holdings",    uni,  "mcp_top_kpi",  "FAIL"),
            ("ranked KPI, disclosed",          "EUV Revenue",         disc, "kpi_rank",     "WARN"),
            ("ranked universe, bad KPI",       "Bitcoin holdings",    disc, "kpi_rank",     "FAIL"),
            ("EMPTY universe (ladder skipped)","Bookings Value",      [],   "kpi_rank",     "FAIL"),
            ("no universe, declared 'none'",   "",                    [],   "none",         "WARN"),
            ("'none' with a universe",         "Bookings Value",      disc, "none",         "FAIL"),
            ("retired tier rejected",          "Bookings Value",      disc, "mcp_discovery","FAIL"),
            ("file-based provenance rejected", "Bookings Value",      disc, "local_file",   "FAIL"),
        ]
        bad = 0
        for label, kpi, u, prov, want in cases:
            tier, wp, matched, pr, why = classify_mcp(kpi, u, prov)
            ok = (tier == want)
            print(f"{'ok  ' if ok else 'BAD '} {label:34s} want={want:4s} got={tier}")
            if not ok:
                bad = 1
        for label, ok in _rank_selftest():
            print(f"{'ok  ' if ok else 'BAD '} {label}")
            if not ok:
                bad = 1
        print("\nRESULT:", "ladder gate behaves as specified" if not bad else "LADDER GATE REGRESSION")
        sys.exit(bad)
    print('usage: kpi_gate.py --check-mcp "<Primary KPI>" "<name1;name2;...>" [provenance]')
    print('       kpi_gate.py --pick-primary "<name~tags~value~unit;...>"')
    print("       kpi_gate.py --rank PERIOD PRIOR FILE [FILE ...]")
    print("       kpi_gate.py --selftest-mcp")
    sys.exit(1)
