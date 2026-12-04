#!/usr/bin/env python3
"""One driver for the whole pipeline, reading the saved MCP responses from disk.

Run one command at a time, the pipeline takes dozens of model steps (plan,
ingest, verify, build, render, chat, lint, ground truth, QC summary), and the
model's steps, not the engine, dominate a run's cost and time.

This driver runs every engine step in order over ONE run folder and prints a
short summary per stage. The model's remaining jobs are the ones only it can
do: make the MCP calls and save each response as returned, write the small
run.json, the commentary and the narrative.

    scratch/<TICKER>_<Q>_<runid>/          one folder per run
        run.json          {"ticker", "company", "ticker_id", "match_type",
                           "subindustry", "latest_quarter", "report_date",
                           "prepared_by"}                    (written by the model)
        discovered.json   search_lineitem(queries="all") response, as returned
        sweep/            one file per keyword bank, as returned (any shape)
        kpi_probe/        consensus probe replies (untagged company only)
        responses/        get_actuals responses, one file each
        annual/           the plan's annual batches
        guidance/         get_guidance pages
        calls.json        get_call_date response
        short_interest/   get_short_interest reply, as returned (masthead line)
        last_close/       latest-close get_market_data reply, as returned (masthead line)
        commentary.json   step 4b (optional; required for a client note)
        narrative.json    the prose (publish only)

    python3 run_pipeline.py RUN_DIR file PATH  # file a saved MCP result into the run
                                               # folder (see stage_file)
    python3 run_pipeline.py RUN_DIR save NAME  # store an inline result piped on stdin,
                                               # exactly as returned, then file it
    python3 run_pipeline.py RUN_DIR plan       # fetch plan: batches and keyword banks
    python3 run_pipeline.py RUN_DIR prepare    # ingest, verify, build, dives, template
    python3 run_pipeline.py RUN_DIR publish    # build, render PDF, chat, lint once,
                                               # ground truth, QC summary

Every stage stops at the first failure and prints the failing step's own
output; nothing downstream runs on a failed step. The timeout is per command
(600 s), not per stage.
"""

import argparse
import glob
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from toon_reply import load_reply_text
PY = sys.executable
TIMEOUT = 600


def _files(run, *patterns):
    out = []
    for pat in patterns:
        out += sorted(glob.glob(os.path.join(run, pat)))
    return [f for f in out if os.path.isfile(f)]


def _step(name, cmd, capture=None):
    r = subprocess.run([PY] + cmd, capture_output=True, text=True, timeout=TIMEOUT)
    if capture:
        with open(capture, "w", encoding="utf-8") as fh:
            fh.write(r.stdout)
    return {"step": name, "rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr}


def _clip(s):
    return s if len(s) <= 3000 else s[:1500] + "\n...\n" + s[-1500:]


def _stop(results, extra=None):
    last = results[-1]
    print(json.dumps({"status": "error", "stage": last["step"], "exit": last["rc"],
                      "message": _clip(last["stdout"].strip() or last["stderr"].strip()),
                      "completed": [r["step"] for r in results[:-1]], **(extra or {})},
                     indent=1))
    sys.exit(1)


def _meta(run):
    p = os.path.join(run, "run.json")
    if not os.path.exists(p):
        raise SystemExit("run.json is missing from %s (ticker, company, ticker_id, "
                         "match_type, subindustry, latest_quarter, report_date)" % run)
    with open(p, encoding="utf-8") as fh:
        m = json.load(fh)
    miss = [k for k in ("ticker", "ticker_id", "latest_quarter", "match_type") if not m.get(k)]
    if miss:
        raise SystemExit("run.json lacks %s" % ", ".join(miss))
    return m


_re = __import__("re")
_YEAR = _re.compile(r"^(R\d*-)?(19|20)\d{2}$")


def _kind(key, env):
    k = (key or "").lower()
    data = env.get("data") if isinstance(env, dict) else None
    if k.startswith("get_short_interest") or (isinstance(data, list) and any(
            isinstance(r, dict) and any(str(f).lower() == "settlement_date" for f in r)
            for r in data)):
        return "short_interest"
    if k.startswith("get_market_data") or (isinstance(data, list) and data and all(
            isinstance(r, dict) and {"date", "close"} <= {str(f).lower() for f in r}
            and not ({"ltcode"} & {str(f).lower() for f in r}) for r in data)):
        return "last_close" if _recent_close(env) else None
    if isinstance(env, dict) and isinstance(env.get("notes"), list) and any(
            _re.search(r"no kpi-tagged line items", str(n), _re.I) for n in env["notes"]) and (
            not data or (isinstance(data, dict) and set(data) <= {"all"})):
        return "discovered"
    if k.startswith("get_estimates") or (isinstance(data, list) and any(
            isinstance(r, dict) and ("BROKERCOUNT" in r or "UPDATEDATE" in r) for r in data)):
        return "kpi_probe"
    if k.startswith("search_tickerid") or (
            isinstance(data, dict) and isinstance(data.get("success"), list)
            and any(isinstance(r, dict) and "match_type" in r for r in data["success"])):
        return "resolve"
    if k.startswith("search_lineitem") or (isinstance(data, dict) and data and all(
            isinstance(v, dict) for v in data.values()) and not {"guidance", "outlook"} & set(data)):
        if isinstance(data, dict) and set(data) == {"all"}:
            return "discovered"
        return "sweep"
    if k.startswith("get_guidance") or (isinstance(data, dict) and {"guidance", "outlook"} & set(data)):
        return "guidance"
    if isinstance(data, list):
        if k.startswith("get_call_date") or (data and all("CALL_DATE" in r for r in data if isinstance(r, dict))):
            return "calls"
        if k.startswith("get_actuals") or any(isinstance(r, dict) and "LTCODE" in r for r in data):
            per = [str(r.get("FISCALPERIOD") or "") for r in data if isinstance(r, dict)]
            if per and all(_YEAR.match(x) for x in per):
                return "annual"
            return "responses"
    return None


CLOSE_WINDOW_DAYS = 14
TOPLINE_KINDS = ("short_interest", "last_close")


def _recent_close(env):
    """A get_market_data reply is kept as the latest close when it holds a row inside the
    close window (or is empty or an error, which counts as the call answered); a long price
    page with no recent row stays unfiled, as before."""
    import datetime as _dt
    data = env.get("data") if isinstance(env, dict) else None
    if not isinstance(data, list) or not data:
        return True
    cut = (_dt.date.today() - _dt.timedelta(days=CLOSE_WINDOW_DAYS + 6)).isoformat()
    for r in data:
        if isinstance(r, dict):
            d = next((str(v)[:10] for f, v in r.items() if str(f).lower() == "date"), "")
            if d >= cut:
                return True
    return False


def _topline_done(run, kind):
    """True once the call has a stored success reply (empty data counts), or two stored
    error replies, so a failed or empty call is never rescheduled forever."""
    tried = 0
    for f in _files(run, kind + "/*.json"):
        tried += 1
        try:
            with open(f, encoding="utf-8") as fh:
                st = (json.load(fh) or {}).get("status")
        except (OSError, ValueError, AttributeError):
            continue
        if st in (None, "success"):
            return True
    return tried >= 2


def _topline_calls(run, tid):
    import datetime as _dt
    out = []
    if not _topline_done(run, "short_interest"):
        out.append({"tool_name": "get_short_interest",
                    "tool_arguments": {"ticker_id": tid, "start_date": "3m"}})
    if not _topline_done(run, "last_close"):
        today = _dt.date.today()
        out.append({"tool_name": "get_market_data",
                    "tool_arguments": {"ticker_id": tid,
                                       "start_date": (today - _dt.timedelta(
                                           days=CLOSE_WINDOW_DAYS)).isoformat(),
                                       "end_date": today.isoformat(), "limit": "20"}})
    return out


def _attach(reqs, extra, plan, tid):
    """Add the masthead calls to a request already planned: a free slot, else a filler slot;
    only when every planned call is filed does one request carry them alone, padded."""
    for c in extra:
        spots = [r for r in reqs if len(r["tool_calls"]) - r.get("repeats", 0) < 5]
        if not spots and _NO_PAD:
            if reqs and len(reqs[-1]["tool_calls"]) < 5 and reqs[-1].get("solo"):
                reqs[-1]["tool_calls"].append(c)
            else:
                reqs.append({"tool_calls": [c], "repeats": 0, "solo": True})
            continue
        if not spots:
            pool = [{"tool_name": "get_actuals",
                     "tool_arguments": {"ticker_id": tid, "ltcode": b,
                                        "fiscal_period": plan["periods_csv"], "limit": "100"}}
                    for b in (plan.get("batches") or [])[:8]] or _market_pad(tid)
            pads = [{"tool_name": x["tool_name"], "tool_arguments": x["tool_arguments"]}
                    for x in (pool * 4)[:4]]
            reqs.append({"tool_calls": [c] + pads, "repeats": len(pads)})
            continue
        r = max(spots, key=lambda x: sum(_est_chars(y) for y in x["tool_calls"]))
        real = len(r["tool_calls"]) - r.get("repeats", 0)
        if len(r["tool_calls"]) >= 5:
            r["tool_calls"].pop()
            r["repeats"] = r.get("repeats", 0) - 1
        r["tool_calls"].insert(real, c)
    return reqs


def _free(path):
    base, ext = os.path.splitext(path)
    n, out = 1, path
    while os.path.exists(out):
        n += 1
        out = "%s_%d%s" % (base, n, ext)
    return out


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


def _cut_short(env):
    meta = env.get("meta") if isinstance(env, dict) else None
    want = (meta or {}).get("row_count")
    if not isinstance(want, int) or isinstance(want, bool):
        return None
    got = _rows_in(env.get("data"))
    return (got, want) if got < want else None


def _load_reply(path):
    """A saved InSync reply: JSON as before, or TOON (InSync's current text format), or a saved
    list of MCP text blocks. Returns the same structure the JSON reply had; ValueError if the
    file is neither (cut short or altered)."""
    with open(path, encoding="utf-8") as fh:
        return load_reply_text(fh.read())


_NO_PAD = False
TOON_MARK = "reply_format.json"


def _is_toon_text(text):
    t = text.lstrip("﻿").lstrip()
    if not t:
        return False
    if t[0] == "[" and t[1:2].isdigit():
        return True
    if t[0] not in "{[":
        return True
    try:
        o = json.loads(t)
    except ValueError:
        return False
    if (isinstance(o, list) and o and all(isinstance(b, dict) and b.get("type") == "text"
                                          and isinstance(b.get("text"), str) for b in o)):
        return _is_toon_text("\n".join(b["text"] for b in o))
    return False


def _note_format(run, path):
    if os.path.exists(os.path.join(run, TOON_MARK)):
        return
    try:
        with open(path, encoding="utf-8-sig") as fh:
            toon = _is_toon_text(fh.read())
    except OSError:
        return
    if toon:
        with open(os.path.join(run, TOON_MARK), "w", encoding="utf-8") as fh:
            json.dump({"format": "toon", "padding": "off",
                       "why": "replies arrive as TOON, which is too small for the app to save "
                              "to a file, so padded requests only cost calls and time"}, fh)


def _members(d):
    return (list(d.items()) if isinstance(d, dict) and "status" not in d
            and all(isinstance(v, dict) for v in d.values()) else [("", d)])


def _check_saved(run):
    bad = []
    for f in _files(run, "discovered*.json", "resolve*.json", "sweep/*.json", "sweep*.json", "responses/*.json",
                    "kpi_probe/*.json",
                    "guidance/*.json", "guide*.json", "annual/*.json", "calls*.json"):
        try:
            d = _load_reply(f)
        except ValueError as e:
            bad.append("%s is not valid JSON or TOON (%s)" % (os.path.relpath(f, run), e))
            continue
        for k, env in _members(d):
            c = _cut_short(env)
            if c:
                bad.append("%s%s has %d of the %d row(s) its meta.row_count says"
                           % (os.path.relpath(f, run), (" [%s]" % k) if k else "", c[0], c[1]))
    if bad:
        raise SystemExit("saved response(s) cut short or altered - re-run the call and save the "
                         "harness's result with the file stage: " + "; ".join(bad[:10]))


def _tag_empty_members(run, members):
    sfx = lambda k: int(k.rsplit("_", 1)[1]) if k.rsplit("_", 1)[1].isdigit() else 1
    acts = sorted([(k, e) for k, e in members if (k or "").startswith("get_actuals")
                   and isinstance(e, dict) and isinstance(e.get("data"), list)],
                  key=lambda x: sfx(x[0]))
    if all(e["data"] for _k, e in acts):
        return
    try:
        with open(os.path.join(run, "plan.json"), encoding="utf-8") as fh:
            reqs = json.load(fh).get("requests") or []
    except (OSError, ValueError):
        return
    for r in reqs:
        calls = [c for c in r.get("tool_calls") or [] if c.get("tool_name") == "get_actuals"]
        if len(calls) != len(acts):
            continue
        asked = [set(str(c["tool_arguments"].get("ltcode") or "").split(",")) for c in calls]
        rows = [{str(x.get("LTCODE")) for x in e["data"] if isinstance(x, dict)} for _k, e in acts]
        if any(rw for rw in rows) and all(rw <= a for rw, a in zip(rows, asked)):
            for (_k, e), c in zip(acts, calls):
                e["_requested_ltcode"] = c["tool_arguments"].get("ltcode")
            return


def stage_file(run, paths):
    placed, skipped = [], []
    loaded = []
    for src in paths:
        try:
            d = _load_reply(src)
        except ValueError as e:
            raise SystemExit("%s is not valid JSON or TOON (%s): the saved result was cut short or "
                             "altered. Re-run the call and file the harness's saved result again."
                             % (src, e))
        _note_format(run, src)
        members = (list(d.items()) if isinstance(d, dict) and "status" not in d
                   and all(isinstance(v, dict) for v in d.values()) else [("", d)])
        short = [(k or "(whole file)", c) for k, env in members for c in [_cut_short(env)] if c]
        if short:
            raise SystemExit("%s: %s - fewer rows than the response's own meta.row_count, so it "
                             "was cut short. Nothing from this file was filed; re-run the call."
                             % (src, "; ".join("%s has %d of %d row(s)" % (k, c[0], c[1])
                                                for k, c in short)))
        loaded.append((src, members))
    for src, members in loaded:
        _tag_empty_members(run, members)
        stem = os.path.splitext(os.path.basename(src))[0][-24:]
        for key, env in members:
            kind = _kind(key, env)
            if kind is None or (isinstance(env, dict) and env.get("status") not in (None, "success")
                                and kind not in TOPLINE_KINDS):
                skipped.append({"file": src, "member": key or "(whole file)",
                                "why": "unrecognised member" if kind is None
                                else "status %s" % env.get("status")})
                continue
            name = "%s_%s.json" % (stem, key or kind)
            if kind == "discovered":
                dest = os.path.join(run, "discovered.json")
                if os.path.exists(dest) and _is_transcribed(dest):
                    diff = _discovery_diff(dest, env)
                    with open(os.path.join(run, "discovery_check.json"), "w", encoding="utf-8") as fh:
                        json.dump(diff, fh, indent=1)
                    os.remove(dest)
                elif os.path.exists(dest):
                    skipped.append({"file": src, "member": key or "(whole file)",
                                    "why": "discovered.json is already the verbatim response"})
                    continue
            elif kind == "resolve":
                dest = os.path.join(run, "resolve.json")
            elif kind == "calls":
                dest = os.path.join(run, "calls.json")
            else:
                dest = os.path.join(run, kind, name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            dest = _free(dest)
            with open(dest, "w", encoding="utf-8") as fh:
                json.dump(env, fh)
            _pr = _probe_state(run)
            if _pr.get("codes") and not _pr.get("answered") and (
                    kind == "annual" or (isinstance(env, dict) and env.get("data") == []
                                         and not env.get("notes"))):
                asked = set(str(env.get("_requested_ltcode") or "").split(",")) - {""}
                done = set(_pr.get("answered_codes") or []) | (asked & set(_pr["codes"]))
                _pr["answered_codes"] = sorted(done)
                _pr["answered"] = not asked or set(_pr["codes"]) <= done
                with open(os.path.join(run, PROBE), "w", encoding="utf-8") as fh:
                    json.dump(_pr, fh)
            meta = env.get("meta") or {}
            placed.append({"member": key or "(whole file)", "as": kind,
                           "to": os.path.relpath(dest, run),
                           "has_more": bool(meta.get("has_more"))})
    more = [p_["to"] for p_ in placed if p_["has_more"]]
    print(json.dumps({"status": "ok", "stage": "file", "placed": placed, "skipped": skipped,
                      "truncated": more,
                      "next": ("re-fetch the truncated calls with smaller batches or the next "
                               "offset (ingest refuses a page with has_more)") if more else
                      "run plan (after discovery and the sweep) or prepare (after the fetch)"},
                     indent=1))




def _is_transcribed(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return bool(json.load(fh).get("transcribed"))
    except (OSError, ValueError, AttributeError):
        return False


def _disc_rows(env):
    out = {}
    data = env.get("data") if isinstance(env, dict) else None
    for v in ((data or {}).get("all") or {}).values() if isinstance(data, dict) else []:
        for r in v or []:
            if isinstance(r, dict) and r.get("ltcode"):
                out[str(r["ltcode"]).strip()] = (str(r.get("name") or "").strip(),
                                                 str(r.get("tags") or "").strip())
    return out


def _discovery_diff(path, verbatim):
    with open(path, encoding="utf-8") as fh:
        typed = _disc_rows(json.load(fh))
    real = _disc_rows(verbatim)
    return {"codes_typed": len(typed), "codes_verbatim": len(real),
            "missing_from_typed": sorted(set(real) - set(typed)),
            "not_in_verbatim": sorted(set(typed) - set(real)),
            "name_or_tag_differs": sorted(c for c in set(real) & set(typed) if real[c] != typed[c]),
            "identical": real == typed}


def stage_discovery_lines(run, paths):
    if len(paths) != 1:
        raise SystemExit("discovery-lines takes one text file of ltcode|name|tags lines")
    m = _meta(run)
    rows = []
    with open(paths[0], encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line.strip():
                continue
            parts = line.split("|")
            if len(parts) < 2 or not parts[0].strip():
                raise SystemExit("line %d is not ltcode|name|tags: %r" % (n, line[:80]))
            rows.append({"name": parts[1].strip(), "ltcode": parts[0].strip(),
                         "tags": "|".join(x.strip() for x in parts[2:] if x.strip())})
    dest = os.path.join(run, "discovered.json")
    if os.path.exists(dest) and not _is_transcribed(dest):
        raise SystemExit("discovered.json already holds the verbatim response; nothing to write")
    env = {"status": "success", "transcribed": True,
           "data": {"all": {str(m["ticker_id"]): rows}},
           "meta": {"ticker_id": str(m["ticker_id"]), "filter": None},
           "notes": ["written from ltcode|name|tags lines; replaced by the verbatim response "
                     "when it arrives in the first dense request"]}
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(env, fh)
    print(json.dumps({"status": "ok", "stage": "discovery-lines", "rows": len(rows),
                      "to": "discovered.json",
                      "next": "run plan; its first request re-fetches discovery verbatim"},
                     indent=1))


_MISSING_NOTE = __import__("re").compile(r"MISSING DATA[^:]*:\s*LTcode\(s\)\s*([^.]*?)\s+returned",
                                         __import__("re").I)


def _codes_with_rows(run):
    got, empty_members = set(), 0
    for f in _files(run, "responses/*.json"):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        for _k, env in _members(d):
            data = env.get("data") if isinstance(env, dict) else None
            for note in ((env.get("notes") or []) if isinstance(env, dict) else []):
                for mm in _MISSING_NOTE.finditer(str(note)):
                    got |= {c.strip() for c in __import__("re").split(r"[,\s]+", mm.group(1)) if c.strip()}
            if isinstance(data, list):
                if not data:
                    empty_members += 1
                    got |= set(str(env.get("_requested_ltcode") or "").split(",")) - {""}
                for r in data:
                    if isinstance(r, dict) and (r.get("LTCODE") or r.get("ltcode")):
                        got.add(str(r.get("LTCODE") or r.get("ltcode")).strip())
    return got, empty_members


def _guidance_next_offset(run):
    pages = _files(run, "guidance/*.json", "guide*.json")
    if not pages:
        return 0
    metas = {}
    for f in pages:
        try:
            with open(f, encoding="utf-8") as fh:
                meta = json.load(fh).get("meta") or {}
        except (OSError, ValueError, AttributeError):
            continue
        metas[int(meta.get("offset") or 0)] = meta
    off = 0
    while off in metas:
        if not metas[off].get("has_more"):
            return None
        off += int(metas[off].get("limit") or 100)
    return off


def _schedule(run, m, plan):
    tid = str(m["ticker_id"])
    got, _ = _codes_with_rows(run)
    dense = []
    for b in plan.get("batches") or []:
        codes = b.split(",")
        if set(codes) & got:
            continue
        dense.append({"tool_name": "get_actuals",
                      "tool_arguments": {"ticker_id": tid, "ltcode": b,
                                         "fiscal_period": plan["periods_csv"], "limit": "100"}})
    side = []
    sweeps = []
    if not _files(run, "resolve*.json"):
        side.append({"tool_name": "search_tickerid",
                     "tool_arguments": {"ticker": m["ticker"],
                                        **({"company": m["company"]} if m.get("company") else {})}})
    if os.path.exists(os.path.join(run, "discovered.json")) and \
            _is_transcribed(os.path.join(run, "discovered.json")):
        side.append({"tool_name": "search_lineitem",
                     "tool_arguments": {"ticker_id": tid, "queries": "all"}})
    if not _files(run, "calls*.json"):
        qe = m.get("latest_quarter_end_date")
        if qe:
            import datetime as _dt
            end = (_dt.date.fromisoformat(qe) + _dt.timedelta(days=200)).isoformat()
            side.append({"tool_name": "get_call_date",
                         "tool_arguments": {"ticker_id": tid, "start_date": qe, "end_date": end}})
    off = _guidance_next_offset(run)
    if off is not None:
        side.append({"tool_name": "get_guidance",
                     "tool_arguments": dict({"ticker_id": tid, "latest": True, "limit": "100"},
                                            **({"offset": str(off)} if off else {}))})
    _done_q = set()
    for f in _files(run, "sweep/*.json", "sweep*.json"):
        try:
            with open(f, encoding="utf-8") as fh:
                _d = json.load(fh)
        except (OSError, ValueError):
            continue
        for _k, env in _members(_d):
            if isinstance(env, dict) and isinstance(env.get("data"), dict):
                _done_q |= {str(q).strip().lower() for q in env["data"]}
    for kb in plan.get("keyword_banks") or []:
        _first = str(kb["arguments"].get("queries") or "").split(",")[0].strip().lower()
        if _first and _first not in _done_q:
            sweeps.append({"tool_name": "search_lineitem", "tool_arguments": kb["arguments"]})
    if not sweeps:
        sweeps = list(plan.get("kpi_probe_calls") or [])[len(_files(run, "kpi_probe/*.json")):]
    if not _files(run, "annual/*.json"):
        for b in plan.get("annual_batches") or []:
            dense.append({"tool_name": "get_actuals",
                         "tool_arguments": {"ticker_id": tid, "ltcode": b,
                                            "fiscal_period": plan["annual_periods_csv"],
                                            "limit": "100"}})
    return _attach(_pack(sweeps + side, dense, plan, tid, defer=bool(sweeps)),
                   _topline_calls(run, tid), plan, tid)


SPILL_TARGET = 75000
_ROW_CHARS = 108
_SIDE_CHARS = {"search_tickerid": 450, "get_call_date": 200,
               "get_guidance": 5200, "get_market_data": 6000}


def _market_pad(tid):
    """Padding for a request when there are no data batches to repeat yet (a company InSync tags
    no KPIs: the keyword sweep and the consensus probe come before any batch exists). Price pages
    are never filed (the file stage skips them), so they enlarge the reply - the app then saves
    it to a file - without touching what the run ingests."""
    return [{"tool_name": "get_market_data",
             "tool_arguments": {"ticker_id": tid, "start_date": "3y", "limit": "100",
                                "offset": str(o)}} for o in (0, 100, 200, 300, 400)]


def _est_chars(call):
    a = call.get("tool_arguments") or {}
    name = call.get("tool_name")
    if name == "get_actuals":
        rows = len(str(a.get("ltcode") or "").split(",")) * \
            len(str(a.get("fiscal_period") or "").split(","))
        return min(rows, int(a.get("limit") or 100)) * _ROW_CHARS
    if name == "search_lineitem":
        return 7000 if str(a.get("queries")) == "all" else 2600
    return _SIDE_CHARS.get(name, 2000)


def _balance(reqs):
    calls = [c for r in reqs for c in r if not c.get("repeat")]
    if not calls:
        return []
    n = max(1, -(-len(calls) // 5))
    out = [[] for _ in range(n)]
    for c in sorted(calls, key=_est_chars, reverse=True):
        tgt = min((r for r in out if len(r) < 5),
                  key=lambda r: sum(_est_chars(x) for x in r))
        tgt.append(c)
    for r in out:
        r.sort(key=lambda c: c["tool_name"] == "get_actuals")
    return out


def _split_for_spill(reqs, pad):
    out, todo = [], [list(r) for r in reqs]
    while todo:
        r = todo.pop(0)
        real = [c for c in r if not c.get("repeat")]
        est = sum(_est_chars(c) for c in real) + (5 - len(real)) * pad
        if est >= SPILL_TARGET or len(real) < 2:
            out.append(r)
            continue
        real.sort(key=_est_chars, reverse=True)
        todo[:0] = [real[0::2], real[1::2]]
    return out


def _pack(side, dense, plan, tid, defer=False):
    reqs = []
    pool = [] if _NO_PAD else ([{"tool_name": "get_actuals",
                                 "tool_arguments": {"ticker_id": tid, "ltcode": b,
                                                    "fiscal_period": plan["periods_csv"],
                                                    "limit": "100"}}
                                for b in (plan.get("batches") or [])[:8]] or _market_pad(tid))
    dense = list(dense)
    rep = 0
    for sc in side:
        if defer and not dense and reqs:
            break
        calls = [sc]
        while len(calls) < 5 and dense:
            calls.append(dense.pop(0))
        while len(calls) < 5 and pool:
            calls.append(dict(pool[rep % len(pool)], repeat=True))
            rep += 1
        reqs.append(calls)
    while dense:
        calls, dense = dense[:5], dense[5:]
        while len(calls) < 4 and pool:
            calls.append(dict(pool[rep % len(pool)], repeat=True))
            rep += 1
        reqs.append(calls)
    if not defer:
        reqs = _balance(reqs)
    pool.sort(key=_est_chars, reverse=True)
    if pool:
        reqs = _split_for_spill(reqs, _est_chars(pool[0]))
    for calls in reqs:
        while sum(_est_chars(c) for c in calls) < SPILL_TARGET and len(calls) < 5 and pool:
            calls.append(dict(pool[rep % len(pool)], repeat=True))
            rep += 1
    out = []
    for calls in reqs:
        out.append({"tool_calls": [{"tool_name": c["tool_name"],
                                    "tool_arguments": c["tool_arguments"]} for c in calls],
                    "repeats": sum(1 for c in calls if c.get("repeat"))})
    return out


FILED = ("responses/*.json", "annual/*.json", "guidance/*.json", "sweep/*.json",
         "calls*.json", "resolve*.json", "discovered*.json", "kpi_probe/*.json",
         "short_interest/*.json", "last_close/*.json")


def _respill(reqs, plan, tid, level, run=None):
    rows = {}
    for f in (_files(run, "responses/*.json") if run else []):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        for _k, env in _members(d):
            for r in (env.get("data") if isinstance(env, dict) and isinstance(env.get("data"), list) else []):
                if isinstance(r, dict) and r.get("LTCODE"):
                    rows.setdefault(r["LTCODE"], set()).add(r.get("FISCALPERIOD"))
    dense = sorted(plan.get("batches") or [],
                   key=lambda b: -sum(len(rows.get(c, ())) for c in b.split(",")))
    pool = [{"tool_name": "get_actuals",
             "tool_arguments": {"ticker_id": tid, "ltcode": b,
                                "fiscal_period": plan["periods_csv"], "limit": "100"}}
            for b in dense[:8]] or _market_pad(tid)
    first = reqs[0]["tool_calls"]
    real = first[:len(first) - reqs[0].get("repeats", 0)]
    keep = 2 if level == 1 else 1
    out = []
    for part in (real[:keep], real[keep:]):
        if part:
            pads = [c for c in pool if c not in part][:5 - len(part)]
            out.append({"tool_calls": part + pads, "repeats": len(pads)})
    return out + reqs[1:]


def _industry(run, m):
    if m.get("industry"):
        return str(m["industry"])
    for f in _files(run, "resolve*.json"):
        try:
            with open(f, encoding="utf-8") as fh:
                stack = [json.load(fh)]
        except (OSError, ValueError):
            continue
        while stack:
            x = stack.pop()
            if isinstance(x, dict):
                if x.get("industry") and str(x.get("ticker_id")) == str(m["ticker_id"]):
                    return str(x["industry"])
                stack += list(x.values())
            elif isinstance(x, list):
                stack += x
    return ""


def stage_save(run, names):
    """Store an MCP result that came back inline, piped on stdin exactly as returned (no
    retyping, no reformatting), then file it like any saved result."""
    if len(names) != 1 or not _re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", names[0]):
        raise SystemExit("save takes one NAME (letters, digits, _ . -) and the result on stdin")
    blob = sys.stdin.buffer.read()
    try:
        load_reply_text(blob.decode("utf-8-sig"))
    except ValueError as e:
        raise SystemExit("stdin is not the result as returned, JSON or TOON (%s); pipe the whole "
                         "reply unchanged" % e)
    name = names[0] if names[0].endswith(".json") else names[0] + ".json"
    dest = _free(os.path.join(run, "inline", name))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as fh:
        fh.write(blob)
    return stage_file(run, [dest])


def stage_plan(run, m):
    global _NO_PAD
    _NO_PAD = os.path.exists(os.path.join(run, TOON_MARK))
    _check_saved(run)
    try:
        with open(os.path.join(run, "plan.json"), encoding="utf-8") as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = {}
    sig = sorted("%s:%d" % (os.path.relpath(f, run), os.path.getsize(f)) for f in _files(run, *FILED))
    cmd = [os.path.join(HERE, "compute.py"), "plan", "--ticker", m["ticker"],
           "--latest-quarter", m["latest_quarter"], "--ticker-id", str(m["ticker_id"]),
           "--subindustry", m.get("subindustry") or "", "--industry", _industry(run, m), "--json"]
    if not _files(run, "discovered*.json"):
        r = _step("plan", cmd)
        try:
            print(json.dumps(json.loads(r["stdout"]), indent=1))
        except ValueError:
            _stop([r])
        sys.exit(6)
    cmd += ["--discovered"] + _files(run, "discovered*.json")
    sw = _files(run, "sweep/*.json", "sweep*.json")
    if sw:
        cmd += ["--sweep"] + sw
    kp = _files(run, "kpi_probe/*.json")
    if kp and len(kp) >= len(prev.get("kpi_probe_calls") or []):
        cmd += ["--kpi-probe"] + kp
    r = _step("plan", cmd, capture=os.path.join(run, "plan.json"))
    _spine_note = None
    if r["rc"] and "fewer than 10" in (r["stdout"] or "") and "discovery returned" in (r["stdout"] or ""):
        _mark = os.path.join(run, "discovery_refetch.json")
        if not os.path.exists(_mark):
            _thin = os.path.join(run, "discovery_thin_1.json")
            for _f in _files(run, "discovered*.json"):
                os.replace(_f, _thin)
            with open(_mark, "w", encoding="utf-8") as fh:
                json.dump({"refetched_once": True}, fh)
            print(json.dumps({"status": "needs_discovery", "stage": "plan",
                              "message": "discovery returned fewer than 10 line items. Re-run the "
                                         "discovery call once, file the result, and re-run plan; "
                                         "if it is still thin, plan proceeds on the spine codes "
                                         "with a label"}, indent=1))
            sys.exit(6)
        r = _step("plan", cmd + ["--allow-spine"], capture=os.path.join(run, "plan.json"))
        _spine_note = ("discovery returned fewer than 10 line items after one re-fetch; planned "
                       "with the spine codes (--allow-spine), so the note covers a thin universe")
    p = None
    if r["rc"]:
        try:
            _ns = json.loads(r["stdout"])
        except ValueError:
            _ns = {}
        if _ns.get("status") != "needs_sweep":
            _stop([r])
        p = dict(_ns, batches=[], periods_csv="", annual_periods_csv="", annual_batches=[],
                 kpi_probe_calls=[], codes_to_fetch=0)
    p = p if p is not None else json.loads(r["stdout"])
    if _spine_note:
        p["spine_note"] = _spine_note
    reqs = _schedule(run, m, p)
    level = 0 if not reqs or _NO_PAD else prev.get("inline_level", 0) + 1 if (
        prev.get("requests") and prev.get("filed_sig") == sig) else min(prev.get("inline_level", 0), 1)
    if level:
        reqs = _respill(reqs, p, str(m["ticker_id"]), level, run)
    p.update(requests=reqs, filed_sig=sig, inline_level=level)
    with open(os.path.join(run, "plan.json"), "w", encoding="utf-8") as fh:
        json.dump(p, fh, indent=1)
    print(json.dumps({"status": "ok", "stage": "plan", "plan": os.path.join(run, "plan.json"),
                      "codes_to_fetch": p["codes_to_fetch"], "batches": len(p["batches"]),
                      "periods_csv": p["periods_csv"],
                      "annual_periods_csv": p["annual_periods_csv"],
                      "annual_batches": len(p["annual_batches"]),
                      "keyword_banks_to_run": [b["bank"] for b in (p.get("keyword_banks") or [])]
                      if not sw else [],
                      "requests_remaining": len(reqs),
                      "warnings": [_spine_note] if _spine_note else [],
                      "next_request": reqs[0]["tool_calls"] if reqs else None,
                      "note": ("send each request in plan.json 'requests' as one tool_calls "
                               "list, file the saved result, and re-run plan: it reads the run "
                               "folder and prints only what is still missing")
                      if reqs else "every planned call has been filed; run prepare"},
                     indent=1))


def _ingest_cmd(run, m):
    cmd = [os.path.join(HERE, "compute.py"), "ingest", os.path.join(run, "responses"),
           "--ticker", m["ticker"], "--latest-quarter", m["latest_quarter"],
           "--company", m.get("company") or m["ticker"], "--ticker-id", str(m["ticker_id"]),
           "--match-type", m["match_type"],
           "--sector", m.get("subindustry") or m.get("sector") or "",
           "--out", os.path.join(run, "raw.json"), "--industry", _industry(run, m)]
    if _files(run, "discovered*.json"):
        cmd += ["--discovered"] + _files(run, "discovered*.json")
    if _files(run, "kpi_probe/*.json"):
        cmd += ["--kpi-probe"] + _files(run, "kpi_probe/*.json")
    if m.get("report_date"):
        cmd += ["--report-date", m["report_date"]]
    sw = _files(run, "sweep/*.json", "sweep*.json")
    if sw:
        cmd += ["--sweep"] + sw
    g = _files(run, "guidance/*.json", "guide*.json")
    if g:
        cmd += ["--guidance"] + g
    a = _files(run, "annual/*.json")
    if a:
        cmd += ["--annual"] + a
    c = _files(run, "calls*.json")
    if c:
        cmd += ["--call-dates"] + c
    rv = _files(run, "resolve*.json")
    if rv:
        cmd += ["--resolve"] + rv
    si = _files(run, "short_interest/*.json")
    if si:
        cmd += ["--short-interest"] + si
    lc = _files(run, "last_close/*.json")
    if lc:
        cmd += ["--last-close"] + lc
    for _k in ("region", "country"):
        if m.get(_k):
            cmd += ["--" + _k, str(m[_k])]
    _pr = _probe_state(run)
    if _pr.get("codes") and (_pr.get("answered") or _pr.get("answered_codes")):
        cmd += ["--annual-probed", ",".join(_pr["codes"] if _pr.get("answered")
                                            else _pr["answered_codes"])]
    return cmd


PROBE = "annual_probe.json"


def _probe_state(run):
    try:
        with open(os.path.join(run, PROBE), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


COMMENTARY_CLEAN = "commentary.clean.json"


def _commentary(run, notes=None):
    """The commentary file the engine reads. Malformed commentary never stops the run: an
    unreadable file or a non-object is left out, and an entry that is not an attribution object
    is dropped, each with a warning; the cleaned copy is written beside the original."""
    src = os.path.join(run, "commentary.json")
    if not os.path.exists(src):
        return None
    notes = notes if notes is not None else []
    try:
        with open(src, encoding="utf-8") as fh:
            blob = json.load(fh)
    except ValueError as e:
        notes.append("commentary.json could not be read (%s); built without management "
                     "commentary" % e)
        return None
    if not isinstance(blob, dict):
        notes.append("commentary.json is not a JSON object; built without management commentary")
        return None
    bad = [k for k, v in blob.items() if not isinstance(v, dict)]
    if not bad:
        return src
    notes.append("commentary.json: dropped %d entr%s that %s not an attribution object (%s)"
                 % (len(bad), "y" if len(bad) == 1 else "ies", "is" if len(bad) == 1 else "are",
                    ", ".join(map(str, bad[:5]))))
    dest = os.path.join(run, COMMENTARY_CLEAN)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump({k: v for k, v in blob.items() if k not in bad}, fh, indent=1)
    return dest


def _build_cmd(run, m, out):
    cmd = [os.path.join(HERE, "compute.py"), "build", os.path.join(run, "raw.json"),
           "--out-dir", out, "--allow-partial"]
    _cm = _commentary(run)
    if _cm:
        cmd += ["--commentary", _cm]
    if m.get("prepared_by"):
        cmd += ["--prepared-by", m["prepared_by"]]
    return cmd


def _raw_sha(run):
    with open(os.path.join(run, "raw.json"), "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


VERIFIED = "verified.json"


def stage_prepare(run, m):
    _check_saved(run)
    if os.path.exists(os.path.join(run, VERIFIED)):
        os.remove(os.path.join(run, VERIFIED))
    if not _files(run, "resolve*.json"):
        raise SystemExit("resolve.json is missing: the search_tickerid result rides in the first "
                         "request plan prints; file it so the company, ticker and match type "
                         "are read from the provider rather than typed")
    if _is_transcribed(os.path.join(run, "discovered.json")):
        raise SystemExit("discovered.json is still the transcribed copy: the verbatim "
                         "search_lineitem(queries='all') rides in the first request plan prints; "
                         "file it, then re-run plan and prepare")
    out = os.path.join(run, "out")
    res = [_step("ingest", _ingest_cmd(run, m))]
    if res[-1]["rc"]:
        _stop(res)
    try:
        with open(os.path.join(run, "plan.json"), encoding="utf-8") as fh:
            _sn = json.load(fh).get("spine_note")
    except (OSError, ValueError, AttributeError):
        _sn = None
    if _sn:
        with open(os.path.join(run, "raw.json"), encoding="utf-8") as fh:
            _raw = json.load(fh)
        _raw["data_notes"] = ["Discovery returned only a few line items for this company, so "
                              "the scan covers the core financial lines only."]
        with open(os.path.join(run, "raw.json"), "w", encoding="utf-8") as fh:
            json.dump(_raw, fh)
    vf = [os.path.join(HERE, "compute.py"), "verify", os.path.join(run, "raw.json"),
          "--allow-no-guidance", "--allow-partial"]
    if m.get("allow_no_calendar") is True:
        vf.append("--allow-no-calendar")
    res.append(_step("verify", vf, capture=os.path.join(run, "verify.json")))
    if res[-1]["rc"]:
        _stop(res)
    with open(os.path.join(run, VERIFIED), "w", encoding="utf-8") as fh:
        json.dump({"raw_sha256": _raw_sha(run)}, fh)
    res.append(_step("build", _build_cmd(run, m, out)))
    if res[-1]["rc"]:
        _stop(res)
    res.append(_step("dives", [os.path.join(HERE, "compute.py"), "dives",
                               os.path.join(run, "raw.json"), "--allow-partial"],
                     capture=os.path.join(run, "dives.json")))
    if res[-1]["rc"]:
        _stop(res)
    comp = glob.glob(os.path.join(out, "*_inflection_computed.json"))[0]
    tmpl = os.path.join(run, "narrative_template.json")
    res.append(_step("narrative_template", [os.path.join(HERE, "render.py"), comp,
                                            "--narrative-template"], capture=tmpl))
    if res[-1]["rc"]:
        _stop(res)
    with open(comp, encoding="utf-8") as fh:
        p = json.load(fh)
    ing = json.loads(res[0]["stdout"])
    probe = (ing.get("annual_probe_needed") or {}).get("calls") or []
    _old = _probe_state(run)
    if probe and not _old.get("answered"):
        with open(os.path.join(run, PROBE), "w", encoding="utf-8") as fh:
            json.dump({"codes": sorted(set(_old.get("codes") or []) | {
                c for call in probe for c in
                str(call["tool_arguments"].get("ltcode") or "").split(",") if c}),
                       "answered_codes": _old.get("answered_codes") or [],
                       "answered": False}, fh)
    if probe:
        try:
            with open(os.path.join(run, "plan.json"), encoding="utf-8") as fh:
                _plan = json.load(fh)
            reqs = [_respill([{"tool_calls": [c], "repeats": 0}], _plan,
                             str(m["ticker_id"]), 2, run)[0] for c in probe]
            ing["annual_probe_needed"]["requests"] = reqs
            _plan["requests"] = reqs
            with open(os.path.join(run, "plan.json"), "w", encoding="utf-8") as fh:
                json.dump(_plan, fh, indent=1)
        except (OSError, ValueError, KeyError):
            pass
    _notes = [_sn] if _sn else []
    _commentary(run, _notes)
    try:
        _vw = json.loads(res[1]["stdout"]).get("warnings") or []
    except (ValueError, AttributeError):
        _vw = []
    print(json.dumps({"status": "ok", "stage": "prepare",
                      "ingest": ing,
                      "verify_ok": True,
                      "verify_warnings": _vw,
                      "warnings": [w.get("message") for w in p.get("warnings") or []] + _notes,
                      "deep_dives": json.loads(res[3]["stdout"])["deep_dives"],
                      "next": ("write commentary.json for the deep dives (step 4b) and "
                               "narrative.json from %s, then run publish" % tmpl)}, indent=1))


def stage_publish(run, m):
    out = os.path.join(run, "out")
    narr = os.path.join(run, "narrative.json")
    if not os.path.exists(narr):
        raise SystemExit("narrative.json is missing from %s" % run)
    try:
        with open(os.path.join(run, VERIFIED), encoding="utf-8") as fh:
            _v = json.load(fh)
    except (OSError, ValueError):
        raise SystemExit("verify has not passed for this run: run prepare and resolve what "
                         "verify refused before publishing")
    if _v.get("raw_sha256") != _raw_sha(run):
        raise SystemExit("raw.json changed after verify passed: run prepare again")
    _notes = []
    cm = _commentary(run, _notes)
    cmx = ["--commentary", cm] if cm else []
    res = [_step("build", _build_cmd(run, m, out))]
    if res[-1]["rc"]:
        _stop(res)
    comp = glob.glob(os.path.join(out, "*_inflection_computed.json"))[0]
    rcmd = [os.path.join(HERE, "render.py"), comp, "--narrative", narr, "--out-dir", out] + cmx
    if m.get("prepared_by"):
        rcmd += ["--prepared-by", m["prepared_by"]]
    res.append(_step("render", rcmd, capture=os.path.join(out, "render.json")))
    if res[-1]["rc"]:
        _stop(res)
    try:
        if json.loads(res[-1]["stdout"]).get("logo_missing"):
            _notes.append("the InSync logo asset is missing; the note rendered without it")
    except (ValueError, AttributeError):
        pass
    html = glob.glob(os.path.join(out, "*_Inflection_Monitor_*.html"))[0]
    pdf = html[:-5] + ".pdf"
    if not os.path.exists(pdf):
        _stop(res, {"fix": "no PDF was produced: install a PDF engine (compute.py check) and "
                           "re-run publish; the HTML is never delivered"})
    chat = os.path.join(out, "chat.txt")
    res.append(_step("chat", [os.path.join(HERE, "compute.py"), "chat", comp], capture=chat))
    if res[-1]["rc"]:
        _stop(res)
    lint_json = os.path.join(out, "lint.json")
    lcmd = [os.path.join(HERE, "format_lint.py"), "--computed", comp, "--html", html,
            "--narrative", narr, "--chat", chat, "--json-out", lint_json] + cmx
    if os.path.exists(pdf):
        lcmd += ["--pdf", pdf]
    res.append(_step("lint", lcmd))
    if res[-1]["rc"]:
        _stop(res, {"fix": "read the named gates, fix the narrative or the inputs, re-run publish"})
    gt = os.path.join(out, "gt.json")
    res.append(_step("ground_truth", [os.path.join(HERE, "ground_truth.py"), "--raw",
                                      os.path.join(run, "raw.json"), "--computed", comp,
                                      "--json"], capture=gt))
    if res[-1]["rc"]:
        _stop(res)
    qcmd = [os.path.join(HERE, "qc_summary.py"), "--computed", comp, "--lint", lint_json,
            "--ground-truth", gt, "--render-json", os.path.join(out, "render.json"),
            "--out-dir", os.path.join(out, "qc")]
    res.append(_step("qc_summary", qcmd))
    if res[-1]["rc"]:
        _stop(res)
    qc = json.loads(res[-1]["stdout"])
    print(json.dumps({"status": "ok", "stage": "publish",
                      "deliverable": pdf if os.path.exists(pdf) else None,
                      "qc_status": qc.get("status"),
                      "warnings": _notes,
                      "chat": open(chat, encoding="utf-8").read()}, indent=1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("stage", choices=["file", "save", "discovery-lines", "plan", "prepare",
                                      "publish"])
    ap.add_argument("paths", nargs="*", help="file: saved MCP result file(s) to file; "
                                             "save: the NAME to store stdin under")
    a = ap.parse_args()
    run = os.path.abspath(a.run_dir)
    if a.stage == "file":
        if not a.paths:
            raise SystemExit("file needs at least one saved MCP result path")
        os.makedirs(run, exist_ok=True)
        return stage_file(run, a.paths)
    if a.stage == "save":
        os.makedirs(run, exist_ok=True)
        return stage_save(run, a.paths)
    if a.stage == "discovery-lines":
        return stage_discovery_lines(run, a.paths)
    m = _meta(run)
    {"plan": stage_plan, "prepare": stage_prepare, "publish": stage_publish}[a.stage](run, m)


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    from _contract import run as _run_contract
    _run_contract(main, "run_pipeline")
