#!/usr/bin/env python3
"""Add saved InSync replies to raw_data.json as returned - no value passes through the model's output.

    python scripts/assemble_raw.py raw_data.json SLOT=FILE[#MEMBER] [SLOT=FILE[#MEMBER] ...]

SLOT is a raw_data key (actuals_annual, actuals_quarter, actuals_quarterly, peer_call,
forward_estimates, resolver, market_close, short_interest, valuation, tsr_start, call_calendar,
...), or peers.TICKER.actuals_annual / peers.TICKER.valuation for one peer. FILE is a reply saved
exactly as returned, JSON or TOON: one result ({"status", "data", "meta"}), a multi-call reply
({"get_actuals": {...}, "get_actuals_2": {...}}), or the app's saved tool-result text holding it.
#MEMBER picks one result of a multi-call reply; without it every result in the file joins the
slot. A result holding fewer rows than its own meta.row_count is refused (cut short). Each slot
becomes a list of result pages, which the engine reads like a single envelope. raw_data.json is
created when absent; its other keys (meta, market, peers) are left as they are. Standard
library only.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from toon_reply import load_reply_text

PEER_KEYS = ("actuals_annual", "valuation")


def _load(path):
    with open(path, encoding="utf-8-sig") as fh:
        txt = fh.read()
    try:
        return load_reply_text(txt)
    except ValueError:
        i, j = txt.find("{"), txt.rfind("}")
        if i < 0 or j <= i:
            raise
        return load_reply_text(txt[i:j + 1])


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


def _cut_short(pg):
    meta = pg.get("meta")
    want = meta.get("row_count") if isinstance(meta, dict) else None
    if not isinstance(want, int) or isinstance(want, bool):
        return None
    got = _rows_in(pg.get("data"))
    return (got, want) if got < want else None


def _holder(raw, slot):
    if not slot.startswith("peers."):
        return raw, slot
    parts = slot.split(".")
    if len(parts) != 3 or not parts[1].strip() or parts[2] not in PEER_KEYS:
        raise SystemExit("assemble_raw: %r is not peers.TICKER.%s" % (slot, "|".join(PEER_KEYS)))
    tk = parts[1].strip().upper()
    peers = raw.get("peers")
    if not isinstance(peers, list):
        peers = raw["peers"] = []
    for p in peers:
        if isinstance(p, dict) and str(p.get("ticker") or "").strip().upper() == tk:
            return p, parts[2]
    p = {"ticker": parts[1].strip()}
    peers.append(p)
    return p, parts[2]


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
            raise SystemExit("assemble_raw: %s could not be read as a saved reply, neither JSON nor "
                             "TOON (%s); re-send the call and save the reply as returned" % (src, e))
        if not pages:
            raise SystemExit("assemble_raw: %s holds no InSync result" % src)
        short = [c for pg in pages for c in [_cut_short(pg)] if c]
        if short:
            raise SystemExit("assemble_raw: %s holds %d of the %d row(s) its own meta.row_count "
                             "says, so it was cut short or altered. Nothing was added; re-run the "
                             "call and save the reply as returned." % (src, short[0][0], short[0][1]))
        conv = [pg for pg in pages if (pg.get("meta") or {}).get("conversion")]
        if conv and slot != "peer_call":
            raise SystemExit(
                "assemble_raw: %s was converted by InSync (meta.conversion %s), so its figures are not "
                "in the company's own currency. Re-send that call without the lines named in another "
                "currency (e.g. CF_P_103 Average Share Price (USD), any '(USD)' line) - fetch those in a "
                "call of their own - and add the new reply. Nothing was added."
                % (src, json.dumps(conv[0]["meta"]["conversion"])[:120]))
        box, key = _holder(raw, slot)
        cur = box.get(key)
        cur = [] if cur is None else (cur if isinstance(cur, list) and all(isinstance(x, dict) and "LTCODE" not in x and "metric" not in x for x in cur) else [cur])
        for pg in pages:
            if pg not in cur:
                cur.append(pg)
        box[key] = cur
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
