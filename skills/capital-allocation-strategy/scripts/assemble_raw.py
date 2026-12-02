#!/usr/bin/env python3
"""Add saved InSync replies to raw_data.json verbatim - no value passes through the model's output.

    python scripts/assemble_raw.py raw_data.json SLOT=FILE[#MEMBER] [SLOT=FILE[#MEMBER] ...]

SLOT is a raw_data key (actuals_annual, actuals_quarter, actuals_quarterly, peer_call,
forward_estimates, resolver, market_close, short_interest, ...). FILE is a reply saved exactly as returned: one result ({"status", "data",
"meta"}), a multi-call reply ({"get_actuals": {...}, "get_actuals_2": {...}}), or the app's
saved tool-result text holding that JSON. #MEMBER picks one result of a multi-call reply; without
it every result in the file joins the slot. Each slot becomes a list of result pages, which the
engine reads like a single envelope. raw_data.json is created when absent; its other keys (meta,
market, tsr, peers) are left as they are. Standard library only.
"""
import json
import os
import sys


def _load(path):
    with open(path, encoding="utf-8-sig") as fh:
        txt = fh.read()
    try:
        return json.loads(txt)
    except ValueError:
        i, j = txt.find("{"), txt.rfind("}")
        if i < 0 or j <= i:
            raise
        return json.loads(txt[i:j + 1])


def _results(blob, member=None):
    if isinstance(blob, list):
        if blob and all(isinstance(x, dict) and ("LTCODE" in x or "metric" in x) for x in blob):
            return [{"data": blob}]
        return [x for x in blob if isinstance(x, dict)]
    if not isinstance(blob, dict):
        return []
    if "data" in blob or "status" in blob:
        return [blob]
    parts = {k: v for k, v in blob.items() if isinstance(v, dict)}
    if member is not None:
        if member not in parts:
            raise SystemExit("assemble_raw: %r is not a result in this file (it holds %s)"
                             % (member, ", ".join(sorted(parts)) or "none"))
        return [parts[member]]
    return [v for _k, v in sorted(parts.items())]


def main(argv):
    if len(argv) < 3:
        sys.stderr.write(__doc__)
        return 2
    out = argv[1]
    raw = {}
    if os.path.exists(out):
        with open(out, encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    report = []
    for spec in argv[2:]:
        if "=" not in spec:
            raise SystemExit("assemble_raw: %r is not SLOT=FILE" % spec)
        slot, src = spec.split("=", 1)
        member = None
        if "#" in src and not os.path.exists(src):
            src, member = src.rsplit("#", 1)
        try:
            pages = _results(_load(src), member)
        except (OSError, ValueError) as e:
            raise SystemExit("assemble_raw: %s could not be read as a saved reply (%s); re-send the "
                             "call and save the reply as returned" % (src, e))
        if not pages:
            raise SystemExit("assemble_raw: %s holds no InSync result" % src)
        conv = [pg for pg in pages if (pg.get("meta") or {}).get("conversion")]
        if conv and slot != "peer_call":
            raise SystemExit(
                "assemble_raw: %s was converted by InSync (meta.conversion %s), so its figures are not "
                "in the company's own currency. Re-send that call without the lines named in another "
                "currency (e.g. CF_P_103 Average Share Price (USD), any '(USD)' line) - fetch those in a "
                "call of their own - and add the new reply. Nothing was added."
                % (src, json.dumps(conv[0]["meta"]["conversion"])[:120]))
        cur = raw.get(slot)
        cur = [] if cur is None else (cur if isinstance(cur, list) and all(isinstance(x, dict) and "LTCODE" not in x and "metric" not in x for x in cur) else [cur])
        for pg in pages:
            if pg not in cur:
                cur.append(pg)
        raw[slot] = cur
        for pg in pages:
            d, m = pg.get("data"), pg.get("meta") or {}
            report.append({"slot": slot, "file": os.path.basename(src), "status": pg.get("status"),
                           "rows": len(d) if isinstance(d, list) else None,
                           "has_more": bool(m.get("has_more"))})
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, indent=1, ensure_ascii=False)
    print(json.dumps({"status": "ok", "out": out, "added": report,
                      "warnings": ["%s in %s has more pages: fetch them and add them too"
                                   % (r["slot"], r["file"]) for r in report if r["has_more"]]},
                     indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
