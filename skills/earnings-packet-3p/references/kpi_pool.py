#!/usr/bin/env python3
"""earnings-packet-3p, the KPI and driver pool for an issuer InSync has NOT tagged.

    python3 references/kpi_pool.py --codes --industry "<i>" --subindustry "<s>"   # codes to probe
    python3 references/kpi_pool.py --industry "<i>" --subindustry "<s>" --target 3Q26
    python3 references/kpi_pool.py --plan plan.json                                # record it in plan.warnings

Used ONLY when the `top_kpi` search came back empty. A tagged issuer keeps the sector scaffold.
The ranking is the shared rule in `kpi_rank.py` (identical in every skill); this file only builds
its candidates from the replies the run saved under `mcp/`, exactly as returned (JSON or TOON):

    search*.json     the line-item searches with no filter (the candidates)
    target*.json     estimates, plain call, the target quarter (consensus, size)
    forward*.json    estimates, history, the forward periods (consensus)
    actuals*.json    actuals over the probe grid (data, source, periods)
    lookup*.json     the company lookup (industry and subindustry, when not passed)

It writes `kpi_pool.json` and prints the pool in order. Each line carries the `band` it fills:
a revenue line `segments`, a segment profit line `seg_ebit`, any other line `kpis` (a sector
company's list is all `kpis`). Take each band from the top, skipping only a line without the
data the packet needs; never reorder it and never add a line by hand. Standard library only.
"""
import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import kpi_rank
from toon_reply import load_reply_text

_NUM = re.compile(r"^\s*\(?\s*(-)?\s*[^\d\s.,+-]*\s*(-)?\s*([\d,]*\.?\d+)\s*(bps|[TBMKk%x])?\s*\)?\s*[A-Z]{0,3}\s*$")
_MAG = {"T": 1e12, "B": 1e9, "M": 1e6, "K": 1e3, "k": 1e3}
EST, ACT = ("target", "forward"), ("actuals",)
BANDS = {0: "segments", 1: "seg_ebit"}


def value_of(v):
    """A feed value -> a number: a full amount (6.0.0) as is, '$5.1B' / '12.3k' / '15.8%' read."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = _NUM.match(str(v))
    if not m:
        return None
    n = float(m.group(3).replace(",", ""))
    if m.group(1) or m.group(2) or str(v).strip().startswith("("):
        n = -n
    return n * _MAG.get(m.group(4) or "", 1.0)


def _walk(obj):
    """Every dict in a saved reply, in document order, request blocks skipped."""
    st = [obj]
    while st:
        x = st.pop()
        if isinstance(x, dict):
            yield x
            st += [v for k, v in x.items() if k != "request" and isinstance(v, (dict, list))][::-1]
        elif isinstance(x, list):
            st += [v for v in x if isinstance(v, (dict, list))][::-1]


def _files(mcp, kinds):
    out = []
    for k in kinds:
        out += sorted(glob.glob(os.path.join(mcp, k + "*.json")))
    return out


def _load(f):
    with open(f, encoding="utf-8") as fh:
        return json.load(fh)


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
        inner = [v for v in data.values() if isinstance(v, (list, dict))]
        if inner:
            return sum(_rows_in(v) for v in inner)
        return 1 if data else 0
    return 0


def _reply(f):
    """A saved reply, JSON or TOON; refused when it is neither or holds fewer rows than its
    own meta.row_count (cut short: re-run the call)."""
    with open(f, encoding="utf-8") as fh:
        try:
            obj = load_reply_text(fh.read())
        except ValueError as e:
            raise SystemExit("%s is neither JSON nor TOON (%s): the saved reply was cut short or "
                             "altered. Re-run the call and save its reply again, exactly as returned."
                             % (f, e))
    for x in _walk(obj):
        m = x.get("meta")
        want = m.get("row_count") if isinstance(m, dict) else None
        if isinstance(want, int) and not isinstance(want, bool) and "data" in x:
            got = _rows_in(x.get("data"))
            if got < want:
                raise SystemExit("%s holds %d of the %d row(s) its meta.row_count says: the saved "
                                 "reply was cut short. Re-run the call and save its reply again, "
                                 "exactly as returned." % (f, got, want))
    return obj


def read_folder(mcp):
    search, names, rows, ident, seen_ccy = [], {}, [], {}, []
    for f in _files(mcp, ("search",)):
        for x in _walk(_reply(f)):
            if "format_code" in x:
                continue
            if "ltcode" in x and "name" in x:
                search.append({"ltcode": str(x["ltcode"]), "name": x["name"], "tags": x.get("tags") or ""})
            elif "metric" in x and "line_item" in x and "fiscal_period" not in x:
                search.append({"ltcode": str(x["metric"]), "name": x["line_item"], "tags": x.get("tags") or ""})
    for f in _files(mcp, EST + ACT):
        for x in _walk(_reply(f)):
            if "metric" in x and "line_item" in x and "fiscal_period" not in x:
                names.setdefault(str(x["metric"]), x["line_item"])
                continue
            code = x.get("LTCODE", x.get("metric"))
            per = x.get("FISCALPERIOD", x.get("fiscal_period"))
            if code is None or per is None:
                continue
            if x.get("LINEITEM"):
                names.setdefault(str(code), x["LINEITEM"])
            kind = "est" if any(x.get(k) not in (None, "") for k in
                                ("BROKERCOUNT", "broker_count", "UPDATEDATE", "update_date")) else "act"
            seen_ccy.append({"LTCODE": str(code), "VALUE": x.get("VALUE", x.get("value")),
                             "currency": x.get("currency") or x.get("CURRENCY"),
                             "_kind": "estimate" if kind == "est" else "actual"})
            rows.append({"kind": kind, "code": str(code), "per": re.sub(r"^R\d*-", "", str(per)),
                             "value": value_of(x.get("VALUE", x.get("value"))),
                             "date": str(x.get("UPDATEDATE", x.get("update_date")) or "")[:10],
                             "source": x.get("SOURCE_DERIVED", x.get("source_derived"))})
    own = os.path.join(mcp, "lookup.json")
    for f in ([own] if os.path.exists(own) else _files(mcp, ("lookup",))[:1]):
        for x in _walk(_reply(f)):
            if x.get("industry") or x.get("insync_subindustry"):
                ident = {"industry": x.get("industry") or "", "subindustry": x.get("insync_subindustry") or ""}
                break
    ident["currency"] = kpi_rank.reporting_currency(seen_ccy)
    ident["ccy_rows"] = seen_ccy
    return search, names, rows, ident


def candidates(search, names, rows, sector, target=None):
    seen, out = set(), []
    pool = search + [{"ltcode": c, "name": names.get(c) or c, "tags": ""} for c in kpi_rank.sector_codes(sector)]
    for r in pool:
        c = r["ltcode"]
        if c in seen:
            continue
        seen.add(c)
        e = [x for x in rows if x["code"] == c and x["kind"] == "est" and x["value"] is not None]
        a = [x for x in rows if x["code"] == c and x["kind"] == "act" and x["value"] is not None]
        eq = [x for x in e if target and x["per"] == target]
        best = max(eq or e, key=lambda x: (x["date"], x["per"]), default=None)
        out.append({"ltcode": c, "name": r["name"], "tags": r["tags"], "has_consensus": bool(e),
                    "has_data": bool(e or a), "value": best["value"] if best else None,
                    "source": next((x["source"] for x in a if x["source"]), None),
                    "periods": len({x["per"] for x in e + a}), "target_consensus": bool(eq)})
    return out


def record(plan_path, pool_path):
    pool = _load(pool_path)
    plan = _load(plan_path)
    w = [s for s in plan.get("warnings") or [] if not str(s).startswith("KPI pool")]
    w.append("KPI pool (no InSync KPI tags): kpi_rank.py, basis %s%s; rows in its order: %s" % (
        pool["basis"], ", sector %s" % pool["sector"] if pool.get("sector") else "",
        ", ".join(k["ltcode"] for k in pool["kpis"]) or "none"))
    w += ["KPI pool: " + s for s in pool.get("warnings") or []]
    plan["warnings"] = w
    with open(plan_path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    print("plan.warnings: KPI pool basis %s recorded" % pool["basis"])
    return 0


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--mcp", default="mcp")
    ap.add_argument("--industry")
    ap.add_argument("--subindustry")
    ap.add_argument("--target")
    ap.add_argument("--out", default="kpi_pool.json")
    ap.add_argument("--codes", action="store_true")
    ap.add_argument("--plan")
    a = ap.parse_args(argv)
    if a.plan:
        return record(a.plan, a.out)
    search, names, rows, ident = read_folder(a.mcp)
    if any("top_kpi" in str(r["tags"]) for r in search):
        print("tagged: the top_kpi search returned rows, so the sector scaffold applies; no pool")
        return 0
    ind = a.industry if a.industry is not None else ident.get("industry", "")
    sub = a.subindustry if a.subindustry is not None else ident.get("subindustry", "")
    sector = kpi_rank.detect_sector(ind, sub)
    cands = candidates(search, names, rows, sector, a.target)
    if a.codes:
        todo = [c["ltcode"] for c in cands if c["ltcode"] not in kpi_rank.SPINE]
        print("sector: %s; add these codes to the Step 2 probe (target estimates + actuals):" % (sector or "none"))
        groups = kpi_rank.probe_groups(todo, {c["ltcode"]: c.get("name") for c in cands})
        for g, grp in enumerate(groups):
            if g:
                print("# currency-named lines: probe these in their OWN call(s), never with the codes above "
                      "(InSync converts a mixed call to USD):")
            for i in range(0, len(grp), 50):
                print(",".join(grp[i:i + 50]))
        return 0 if todo else 1
    if not rows:
        print("no saved probe replies in %s/: save the Step 2 probe (target, actuals) first" % a.mcp)
        return 1
    res = kpi_rank.rank_kpis(cands, ind, sub, ident.get("currency"), rows=ident.get("ccy_rows"))
    for k in res["kpis"]:
        k["band"] = "kpis" if res["basis"] == "sector-list" else BANDS.get(kpi_rank._kind(k), "kpis")
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    print("KPI pool: basis %s%s, %d lines -> %s" % (res["basis"], ", sector " + res["sector"] if res["sector"] else "",
                                                  len(res["kpis"]), a.out))
    for i, k in enumerate(res["kpis"], 1):
        print("%2d  %-9s %-14s %s%s" % (i, k["band"], k["ltcode"], k["name"],
                                       "" if k.get("target_consensus") else "  (no target-quarter consensus)"))
    for w in res["warnings"]:
        print("warning: " + w)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
