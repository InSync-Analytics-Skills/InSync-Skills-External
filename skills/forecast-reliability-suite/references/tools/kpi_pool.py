#!/usr/bin/env python3
"""kpi_pool.py - Step 2 KPI pool for a company InSync has NOT tagged (top_kpi search empty).

Reads the replies the run saved, exactly as returned (JSON or TOON), and hands them to kpi_rank.py (the shared
KPI rule, identical in every InSync skill). The model never writes the KPI list itself.

  probe  python3 references/tools/kpi_pool.py probe --resolve R.json --search S.json [S2.json ...]
             --ticker-id ID --period NEXT_Q
         prints the consensus probe call(s): every searched line except the financial spine,
         plus the sector list when the company is a sector company.
  rank   python3 references/tools/kpi_pool.py rank --resolve R.json --search S.json [...]
             --probe P.json [P2.json ...]
         prints the ranked pool {"basis", "sector", "kpis": [{ltcode, name, has_consensus, value}],
         "warnings", "data_flags"}: take from the top (SKILL.md Step 2).

R.json is the search_tickerid reply (industry, insync_subindustry); S.json the unfiltered
search_lineitem replies; P.json the get_estimates probe replies. Standard library only.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kpi_rank
from toon_reply import load_reply_text

CODES_PER_CALL = 100
_SCALE = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def _walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)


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


def _count(d):
    t = _tree_rows(d)
    if t is not None:
        return t
    if isinstance(d, list):
        return len(d)
    if isinstance(d, dict):
        return sum(_count(v) for v in d.values())
    return 0


def read_reply(path):
    """A saved InSync reply, JSON or TOON as returned; refuses one that is neither or has fewer
    rows than its own meta.row_count."""
    with open(path, encoding="utf-8-sig") as fh:
        try:
            obj = load_reply_text(fh.read())
        except ValueError as e:
            raise SystemExit("%s is neither JSON nor TOON (%s): re-run the call and save the reply "
                             "as returned" % (path, e))
    stack = [obj]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack += x
        elif isinstance(x, dict):
            want = x["meta"].get("row_count") if isinstance(x.get("meta"), dict) else None
            if "data" in x and isinstance(want, int) and not isinstance(want, bool) and _count(x["data"]) < want:
                raise SystemExit("%s has %d of the %d row(s) its meta.row_count says: cut short or "
                                 "altered; re-run the call and save the reply as returned"
                                 % (path, _count(x["data"]), want))
            stack += [v for k, v in x.items() if k != "meta"]
    return obj


def _load(paths):
    for p in paths or []:
        yield read_reply(p)


def _num(v):
    """A probe VALUE as a number for ranking only ("$3.2000B", "48.3000M", "(6.0%)", 4.4)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.search(r"(-?[\d,]*\.?\d+)\s*([KMBT](?![A-Za-z]))?", str(v or ""), re.I)
    if not m:
        return None
    x = float(m.group(1).replace(",", "")) * _SCALE.get((m.group(2) or "").upper(), 1.0)
    return -abs(x) if str(v).strip().startswith(("(", "-")) else x


def industry(paths):
    for blob in _load(paths):
        for d in _walk(blob):
            if d.get("industry") or d.get("insync_subindustry"):
                return str(d.get("industry") or ""), str(d.get("insync_subindustry") or "")
    return "", ""


def searched(paths):
    out, seen = [], set()
    for blob in _load(paths):
        for d in _walk(blob):
            code, name = d.get("ltcode"), d.get("name") or d.get("lineitem")
            if code and name and not d.get("QUARTERENDDATE") and code not in seen:
                seen.add(code)
                out.append({"ltcode": code, "name": name, "tags": d.get("tags") or ""})
    return out


def probed(paths):
    out = {}
    for blob in _load(paths):
        for d in _walk(blob):
            code = d.get("LTCODE")
            if code and "VALUE" in d and code not in out:
                out[code] = {"name": d.get("LINEITEM"), "value": _num(d.get("VALUE")),
                             "source": d.get("SOURCE_DERIVED"), "raw": d.get("VALUE")}
    return out


def probe_codes(cands, ind, sub):
    codes = [c["ltcode"] for c in cands if c["ltcode"] not in kpi_rank.SPINE]
    for c in kpi_rank.sector_codes(kpi_rank.detect_sector(ind, sub)):
        if c not in codes:
            codes.append(c)
    return codes


def probe_calls(codes, ticker_id, period, names=None):
    """The probe calls; a currency-named line ("... (USD)") goes in its own call, because InSync
    converts a call that mixes it with the company's own lines to USD."""
    return [c for grp in kpi_rank.probe_groups(codes, names) for c in _probe_calls(grp, ticker_id, period)]


def _probe_calls(codes, ticker_id, period):
    return [{"tool_name": "get_estimates",
             "tool_arguments": {"ticker_id": str(ticker_id), "ltcode": ",".join(codes[i:i + CODES_PER_CALL]),
                                "fiscal_period": period, "calendarize": False, "limit": 100}}
            for i in range(0, len(codes), CODES_PER_CALL)]


def rank(cands, probe, ind, sub):
    names = {c["ltcode"]: c for c in cands}
    pool = []
    for code in probe_codes(cands, ind, sub):
        c, p = names.get(code), probe.get(code)
        if c is None and p is None:
            continue
        has = bool(p and p["value"] is not None)
        pool.append({"ltcode": code, "name": (c or {}).get("name") or (p or {}).get("name") or code,
                     "tags": (c or {}).get("tags") or "", "has_consensus": has, "has_data": has,
                     "value": (p or {}).get("value"), "source": (p or {}).get("source")})
    res = kpi_rank.rank_kpis(pool, ind, sub, kpi_rank.reporting_currency(
        [{"LTCODE": k, "VALUE": v.get("raw"), "currency": v.get("ccy")} for k, v in probe.items()]),
        rows=[{"LTCODE": k, "VALUE": v.get("raw"), "currency": v.get("ccy"), "_kind": "estimate"}
              for k, v in probe.items()])
    res["kpis"] = [{k: c.get(k) for k in ("ltcode", "name", "has_consensus", "value")} for c in res["kpis"]]
    res["data_flags"] = ["KPI pool: no InSync KPI tags; shared KPI rule (kpi_rank.py), basis %s%s"
                         % (res["basis"], ", sector %s" % res["sector"] if res["sector"] else "")] + \
        list(res["warnings"])
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=["probe", "rank"])
    ap.add_argument("--resolve", nargs="+", required=True)
    ap.add_argument("--search", nargs="+", required=True)
    ap.add_argument("--probe", nargs="*", default=[])
    ap.add_argument("--ticker-id")
    ap.add_argument("--period")
    a = ap.parse_args(argv)
    ind, sub = industry(a.resolve)
    cands = searched(a.search)
    if a.mode == "probe":
        if not (a.ticker_id and a.period):
            ap.error("probe needs --ticker-id and --period (the next, unreported quarter)")
        codes = probe_codes(cands, ind, sub)
        out = {"sector": kpi_rank.detect_sector(ind, sub), "codes": len(codes),
               "tool_calls": probe_calls(codes, a.ticker_id, a.period,
                                         {c["ltcode"]: c.get("name") for c in cands})}
    else:
        if not a.probe:
            ap.error("rank needs --probe (the saved probe replies)")
        out = rank(cands, probed(a.probe), ind, sub)
    sys.stdout.write(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
