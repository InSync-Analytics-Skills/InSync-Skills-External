"""Read the saved InSync replies that input.json and metricset_input.json name, and fill the
fields a script can read straight off them.

The model names reply FILES; it never copies, retypes or converts reply values. Each file is
read exactly as returned (JSON or TOON) through saved_reply.py, which refuses a file cut short
(fewer rows than its own meta.row_count). "reply.txt#2" takes the 2nd call's result out of a
file that holds several calls' results, in the order the calls were sent.

  prepare_input(J, in_path, parse)              input.json: mcp groups, meta.metricset,
                                                meta.ticker_lookup, meta.prints / upcoming
  prepare_metricset_input(D, in_path, parse)    metricset_input.json: candidate buckets,
                                                ticker_lookup, guided_ltcodes, probe_replies
Both return a list of notes; both raise ReplyRefError with a plain "what to do" message.
`parse` re-reads a loaded reply through the caller's own JSON reader, so a reply named by file
gives the caller exactly what the same reply pasted as JSON gave it.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from saved_reply import load_reply_text_checked, _members
from toon_reply import is_toon


class ReplyRefError(ValueError):
    pass


_EXT = (".json", ".txt", ".toon", ".md")
_ROWKEYS = {"status", "data", "meta", "ltcode", "guide_text", "date", "call_date", "settlement_date",
            "value", "metric", "fiscalperiod", "adjusted_close", "mean", "lineitem", "name"}
_REF = re.compile(r"^(.+?)(?:#(\d+))?\Z", re.S)


def _checked(text, label):
    try:
        return load_reply_text_checked(text, label)
    except SystemExit as e:
        raise ReplyRefError(str(e))


def _is_ref(s):
    if not isinstance(s, str) or "\n" in s or not (0 < len(s) <= 400) or s.strip() != s:
        return False
    m = _REF.match(s)
    return os.path.splitext(m.group(1))[1].lower() in _EXT


def _find(name, base):
    for p in ([name] if os.path.isabs(name) else [os.path.join(base, name), name]):
        if os.path.isfile(p):
            return p
    return None


def _same(obj, parse):
    return obj if parse is None else parse(json.dumps(obj, ensure_ascii=False))


def load_ref(ref, base, parse=None):
    m = _REF.match(ref)
    name, nth = m.group(1), m.group(2)
    p = _find(name, base)
    if p is None:
        raise ReplyRefError('"%s" names a saved reply file that does not exist (looked beside %s and in '
                            "the working folder). Save the reply exactly as returned and name that file."
                            % (name, base))
    try:
        with open(p, encoding="utf-8-sig") as fh:
            text = fh.read()
    except OSError as e:
        raise ReplyRefError("%s: the saved reply cannot be read (%s). Save the reply exactly as returned "
                            "and name that file." % (name, e))
    reply = _checked(text, name)
    if nth is not None:
        mem = _members(reply)
        k = int(nth)
        if not 1 <= k <= len(mem):
            raise ReplyRefError('"%s" asks for call %d, but %s holds %d call result(s). Count the calls in '
                                "the order they were sent, from 1." % (ref, k, name, len(mem)))
        reply = mem[k - 1]
    return _same(reply, parse)


def _is_row(d):
    return any(str(k).lower() in _ROWKEYS for k in d)


def resolve(node, base, parse=None, hits=None):
    """Every reply-file name (and every TOON reply pasted as text) in node, replaced by the reply."""
    if isinstance(node, str):
        if _is_ref(node):
            if hits is not None:
                hits.append(node)
            return load_ref(node, base, parse)
        if "\n" in node and is_toon(node):
            if hits is not None:
                hits.append("(text)")
            return _same(_checked(node, "a reply pasted as text"), parse)
        return node
    if isinstance(node, list):
        return [resolve(x, base, parse, hits) for x in node]
    if isinstance(node, dict) and not _is_row(node):
        return {k: resolve(v, base, parse, hits) for k, v in node.items()}
    return node


def _dicts(node, out=None, skip_meta=False):
    out = [] if out is None else out
    if isinstance(node, list):
        for x in node:
            _dicts(x, out, skip_meta)
    elif isinstance(node, dict):
        out.append(node)
        for k, v in node.items():
            if not (skip_meta and k == "meta"):
                _dicts(v, out, skip_meta)
    return out


def _get(d, *keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def lookup_row(reply):
    rows = [d for d in _dicts(reply) if "match_type" in d or "insync_subindustry" in d]
    if not rows:
        raise ReplyRefError("the ticker lookup reply holds no company row (search_tickerid). Name the "
                            "file that holds the search_tickerid reply.")
    return next((r for r in rows if r.get("match_type") == "exact_ticker"), rows[0])


def _period_rank(p):
    s = re.sub(r"^R-", "", str(p or "").strip())
    m = re.match(r"^(\d)([QqHh])(\d{2})\Z", s)
    if m:
        n = int(m.group(1))
        return int(m.group(3)) * 4 + (n * 2 if m.group(2).upper() == "H" else n)
    m = re.match(r"^(?:FY)?(\d{2})?(\d{2})\Z", s)
    if m:
        return int(m.group(2)) * 4 + 4
    return -1


def _fill_prints(meta, mcp):
    src = mcp.get("call_dates") if isinstance(mcp, dict) else None
    dates = {}
    for d in _dicts(src):
        cd = _get(d, "CALL_DATE", "call_date")
        fp = _get(d, "FISCALPERIOD", "fiscal_period")
        if cd is None or fp is None:
            continue
        s = str(cd).strip()
        s = s[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", s) else s
        dates.setdefault(str(fp).strip(), [])
        if s not in dates[str(fp).strip()]:
            dates[str(fp).strip()].append(s)

    def fill(p):
        if isinstance(p, str):
            p = {"q": p}
        if isinstance(p, dict) and p.get("call_date") in (None, "") and src is not None:
            got = dates.get(str(p.get("q", "")).strip(), [])
            if len(got) > 1:
                raise ReplyRefError("the get_call_date reply holds %d dates for %s (%s). Write that print's "
                                    "call_date yourself, as the reply gives it." % (len(got), p.get("q"),
                                                                                   ", ".join(got)))
            if got:
                p = dict(p, call_date=got[0])
        return p
    if isinstance(meta.get("prints"), list):
        meta["prints"] = [fill(p) for p in meta["prints"]]
    up = meta.get("upcoming")
    if isinstance(up, (str, dict)):
        meta["upcoming"] = fill(up)


def prepare_input(J, in_path, parse=None):
    notes = []
    if not isinstance(J, dict):
        return notes
    base = os.path.dirname(os.path.abspath(in_path))
    mcp = J.get("mcp")
    if isinstance(mcp, (dict, list)):
        J["mcp"] = mcp = resolve(mcp, base, parse)
    meta = J.get("meta")
    if not isinstance(meta, dict):
        return notes
    ms = meta.get("metricset")
    if _is_ref(ms):
        meta["metricset"] = load_ref(ms, base, parse)
    lk = meta.get("ticker_lookup")
    if lk is not None:
        row = lookup_row(resolve(lk, base, parse))
        ident = meta.get("identity") if isinstance(meta.get("identity"), dict) else {}
        for k, v in (("match_type", row.get("match_type")), ("score", row.get("score")),
                     ("input_query", meta.get("ticker")), ("resolved_ticker", row.get("ticker"))):
            if k not in ident and v is not None:
                ident[k] = v
        if ident:
            meta["identity"] = ident
        for k, v in (("ticker_id", row.get("ticker_id")), ("region", row.get("region")),
                     ("company", _get(row, "company", "company_name", "name"))):
            if meta.get(k) in (None, "") and v is not None:
                meta[k] = v
    _fill_prints(meta, mcp)
    return notes


def _candidates(node):
    out, seen = [], set()
    for d in _dicts(node, skip_meta=True):
        lt = d.get("ltcode")
        nm = d.get("name") if "name" in d else d.get("lineitem")
        if not isinstance(lt, str):
            lt, nm = d.get("LTCODE"), _get(d, "LINEITEM", "lineitem")
        if not isinstance(lt, str) or not lt or not isinstance(nm, str) or lt in seen:
            continue
        seen.add(lt)
        if isinstance(d.get("ltcode"), str) and isinstance(d.get("name"), str):
            out.append(dict(d))
        else:
            out.append({"name": nm, "ltcode": lt, "tags": d.get("tags") or ""})
    return out


def _guided(node):
    rows = [d for d in _dicts(node) if isinstance(_get(d, "LTCODE", "ltcode"), str)
            and _get(d, "SOURCE_PERIOD", "source_period") is not None]
    if not rows:
        return []
    top = max(_period_rank(_get(d, "SOURCE_PERIOD", "source_period")) for d in rows)
    return list(dict.fromkeys(_get(d, "LTCODE", "ltcode") for d in rows
                              if _period_rank(_get(d, "SOURCE_PERIOD", "source_period")) == top))


_SIZE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*([TBMKk])?(?![A-Za-z])")
_MULT = {"T": 1e12, "B": 1e9, "M": 1e6, "K": 1e3}


def _size(value):
    s = str(value)
    m = _SIZE.search(s)
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    v *= _MULT.get((m.group(2) or "").upper(), 1.0)
    neg = s.strip().startswith("(") or re.match(r"^\s*-", s) or re.search(r"[A-Za-z$€£¥₩₹]\s*-\s*\d", s)
    return -v if neg else v


def _estimates(node):
    idx = {}
    for d in _dicts(node):
        lt, fp, v = d.get("LTCODE"), d.get("FISCALPERIOD"), d.get("VALUE")
        if not isinstance(lt, str) or fp is None or v is None or str(v).strip() == "":
            continue
        bc = d.get("BROKERCOUNT")
        if bc is not None:
            try:
                if float(str(bc).replace(",", "")) < 1:
                    continue
            except ValueError:
                pass
        key = (lt, str(fp).strip())
        old = idx.get(key)
        if old is None or str(d.get("UPDATEDATE") or "") >= str(old.get("UPDATEDATE") or ""):
            idx[key] = d
    by = {}
    for (lt, fp), d in idx.items():
        by.setdefault(lt, {})[fp] = d
    return by


_UNGATED_KEYS = ("debt", "cash")
_UNGATED_CODES = ("BS_P_113", "IS_P_125")


def _probe_fill(D, base, parse, notes):
    probes = D.get("probe_replies")
    if not probes:
        return
    by = _estimates(resolve(probes, base, parse))
    periods = [str(p).strip() for p in (D.get("probe_periods") or [])]
    dropped = []

    def hit(lt):
        per = by.get(lt)
        if not per:
            return None
        for p in periods:
            if p in per:
                return per[p]
        return per[sorted(per, key=_period_rank)[0]]

    def fill(rows, gated):
        if not isinstance(rows, list):
            return rows
        out = []
        for r in rows:
            if not (isinstance(r, dict) and isinstance(r.get("ltcode"), str) and isinstance(r.get("name"), str)) \
                    or "sample" in r:
                out.append(r)
                continue
            h = hit(r["ltcode"])
            if h is None:
                if gated and r["ltcode"] not in _UNGATED_CODES:
                    dropped.append(r["ltcode"])
                else:
                    out.append(r)
                continue
            r = dict(r, sample=h["VALUE"] if isinstance(h["VALUE"], str) else json.dumps(h["VALUE"]))
            tgt = by[r["ltcode"]].get(periods[0]) if periods else None
            sz = _size(tgt["VALUE"]) if tgt is not None else None
            if sz is not None and "size" not in r:
                r["size"] = sz
            out.append(r)
        return out
    for k in ("top_kpi_rows", "kpi_fallback_rows"):
        if k in D:
            D[k] = fill(D[k], True)
    sp = D.get("spine")
    if isinstance(sp, dict):
        for k in list(sp):
            sp[k] = fill(sp[k], k not in _UNGATED_KEYS)
    if dropped:
        u = list(dict.fromkeys(dropped))
        notes.append("NOTE: probe replies: dropped %d candidate(s) with no consensus estimate in any probed "
                     "period: %s." % (len(u), ", ".join(u)))


def prepare_metricset_input(D, in_path, parse=None):
    notes = []
    if not isinstance(D, dict):
        return notes
    base = os.path.dirname(os.path.abspath(in_path))
    for k in ("top_kpi_rows", "kpi_fallback_rows"):
        if k in D:
            hits = []
            v = resolve(D[k], base, parse, hits)
            D[k] = _candidates(v) if hits else v
    sp = D.get("spine")
    if isinstance(sp, dict):
        for k in list(sp):
            hits = []
            v = resolve(sp[k], base, parse, hits)
            if hits:
                v = _candidates(v)
                if k == "cash":
                    v = [r for r in v if "cash" in re.sub(r"[^a-z0-9]", "", str(r.get("name", "")).lower())]
                elif k == "debt":
                    v = [r for r in v if re.search(r"net debt|total debt", str(r.get("name", "")), re.I)]
            sp[k] = v
    gl = D.get("guided_ltcodes")
    if gl is not None:
        hits = []
        v = resolve(gl if isinstance(gl, list) else [gl], base, parse, hits)
        if hits:
            D["guided_ltcodes"] = list(dict.fromkeys([x for x in v if isinstance(x, str)] + _guided(v)))
    lk = D.get("ticker_lookup")
    if lk is not None:
        row = lookup_row(resolve(lk, base, parse))
        ti = D.get("tickerinfo") if isinstance(D.get("tickerinfo"), dict) else {}
        for k in ("ticker", "ticker_id", "company", "industry", "insync_subindustry", "subindustry",
                  "latest_fiscal_quarter", "region"):
            if ti.get(k) in (None, "") and row.get(k) is not None:
                ti[k] = row[k]
        D["tickerinfo"] = ti
    _probe_fill(D, base, parse, notes)
    return notes
