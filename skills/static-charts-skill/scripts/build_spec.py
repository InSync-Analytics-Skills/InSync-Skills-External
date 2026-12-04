#!/usr/bin/env python3
"""Turn raw InSync MCP rows into a chart spec — without retyping numbers.

This is the bridge between data collection and drawing. The agent passes the
reply file the app saved (or, last option, the inline reply block written to a file
exactly as returned); this script reads it, JSON or TOON, and reshapes it. The
agent never types or converts a figure, which is the only way to guarantee the
chart shows what the database actually said.

    python build_spec.py --raw reply.json --map map.json --out spec.json
    python build_spec.py --raw page1.txt page2.txt --map map.json --out spec.json
    python render_chart.py --spec spec.json --out-dir charts/

`map.json` describes where the numbers live, for example:

{
  "chart_type": "revenue_trend",
  "company": {"name": "Example Software Co", "ticker": "EXSW", "sector": "Software"},
  "source": "InSync MCP",
  "rows_path": "data.rows",
  "period_field": "fiscal_period",
  "series": [
    {"name": "Revenue", "value_field": "value", "where": {"metric": "SALES"},
     "kind": "bar", "unit": "usd_mn"},
    {"name": "YoY growth", "kind": "line", "axis": "right",
     "derive": {"op": "yoy", "of": "Revenue"}}
  ]
}

Everything in `map.json` other than `rows_path`, `period_field`, `value_field`
and `where` is copied straight through to the chart spec.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import re
from typing import Any, Dict, Iterable, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from insync_charts import SpecError, validate
from toon_reply import load_reply_text


def dig(obj: Any, path: Optional[str]) -> Any:
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list):
            cur = next((d.get(part) for d in cur
                        if isinstance(d, dict) and part in d), None)
        else:
            return None
    return cur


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


def _rows_in(data: Any) -> int:
    t = _tree_rows(data)
    if t is not None:
        return t
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        inner = [v for v in data.values() if isinstance(v, (list, dict))]
        return sum(_rows_in(v) for v in inner) if inner else 1
    return 0


def reply_checks(obj: Any, where: str = "reply"):
    short: List[str] = []
    more: List[str] = []
    if isinstance(obj, dict):
        meta = obj.get("meta")
        if isinstance(meta, dict) and "data" in obj:
            want = meta.get("row_count")
            if isinstance(want, int) and not isinstance(want, bool):
                got = _rows_in(obj.get("data"))
                if got < want:
                    short.append(f"{where} has {got} of the {want} row(s) its meta.row_count says")
            if meta.get("has_more") is True:
                more.append(where)
        for k, v in obj.items():
            if k != "meta" and isinstance(v, (dict, list)):
                s2, m2 = reply_checks(v, f"{where}.{k}")
                short += s2
                more += m2
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, (dict, list)):
                s2, m2 = reply_checks(v, f"{where}[{i}]")
                short += s2
                more += m2
    return short, more


def load_raw(path: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = load_reply_text(fh.read())
    except ValueError as e:
        raise SpecError(f"{path} is neither JSON nor TOON ({e}): the saved reply was cut "
                        "short or altered. Re-run the call and pass the reply file "
                        "unchanged.")
    short, _more = reply_checks(payload, os.path.basename(path))
    if short:
        raise SpecError("; ".join(short) + ". The saved reply was cut short; re-run the "
                        "call and pass the reply file unchanged. Nothing was built.")
    return payload


def find_rows(payload: Any, rows_path: Optional[str]) -> List[Dict[str, Any]]:
    if rows_path:
        rows = dig(payload, rows_path)
        if not isinstance(rows, list):
            raise SpecError(f"rows_path '{rows_path}' did not resolve to a list")
        return [r for r in rows if isinstance(r, dict)]
    best: List[Dict[str, Any]] = []
    stack = [payload]
    while stack:
        cur = stack.pop()
        if isinstance(cur, list):
            dicts = [x for x in cur if isinstance(x, dict)]
            if len(dicts) > len(best):
                best = dicts
            stack.extend(x for x in cur if isinstance(x, (list, dict)))
        elif isinstance(cur, dict):
            stack.extend(cur.values())
    if not best:
        raise SpecError("no list of records found in the raw payload; set 'rows_path'")
    return best


def matches(row: Dict[str, Any], where: Dict[str, Any]) -> bool:
    for k, want in (where or {}).items():
        got = row.get(k)
        if isinstance(want, list):
            if got not in want:
                return False
        elif str(got) != str(want):
            return False
    return True


def clean_key(value: Any, strip: List[str]) -> str:
    s = str(value)
    for p in strip:
        if s.startswith(p):
            s = s[len(p):]
    return s


_DATE_KEYS = ("DATE", "date", "QUARTERENDDATE", "quarter_end_date", "UPDATEDATE", "update_date")


def ordered_periods(rows: Iterable[Dict[str, Any]], field: str,
                    explicit: Optional[List[str]], strip: List[str]) -> List[str]:
    if explicit:
        return [str(p) for p in explicit]
    seen: List[str] = []
    when: Dict[str, str] = {}
    for r in rows:
        p = r.get(field)
        if p is None:
            continue
        p = clean_key(p, strip)
        if p not in seen:
            seen.append(p)
        d = p[:10] if re.match(r"\d{4}-\d{2}-\d{2}", p) else next((str(r[k])[:10] for k in _DATE_KEYS if r.get(k)), None)
        if d and p not in when:
            when[p] = d
    if seen and all(p in when for p in seen):
        seen.sort(key=lambda p: when[p])
    return seen


def build(raw: Any, mapping: Dict[str, Any]) -> Dict[str, Any]:
    return build_from_rows(find_rows(raw, mapping.get("rows_path")), mapping)


def build_from_rows(rows: List[Dict[str, Any]], mapping: Dict[str, Any]) -> Dict[str, Any]:
    period_field = mapping.get("period_field")
    category_field = mapping.get("category_field")
    key_field = period_field or category_field
    if not key_field:
        raise SpecError("map needs 'period_field' (time series) or "
                        "'category_field' (peer / bridge charts)")

    strip = [str(p) for p in (mapping.get("period_strip") or ["R-"])]
    keys = ordered_periods(rows, key_field,
                           mapping.get("periods") or mapping.get("categories"), strip)

    spec: Dict[str, Any] = {k: v for k, v in mapping.items()
                            if k not in {"rows_path", "period_field", "category_field",
                                         "series", "matrix_from", "period_strip"}}
    if period_field:
        spec["periods"] = keys
    else:
        spec["categories"] = keys

    out_series = []
    for sm in mapping.get("series", []):
        sm = dict(sm)
        vf = sm.pop("value_field", None)
        where = sm.pop("where", None)
        if vf:
            lookup: Dict[str, Any] = {}
            for r in rows:
                if where and not matches(r, where):
                    continue
                k = clean_key(r.get(key_field), strip)
                if k in lookup:
                    continue
                lookup[k] = r.get(vf)
            sm["values"] = [lookup.get(k) for k in keys]
        elif "values" not in sm and not sm.get("derive"):
            raise SpecError(f"series '{sm.get('name')}' needs 'value_field', "
                            f"explicit 'values', or a 'derive' block")
        out_series.append(sm)
    spec["series"] = out_series

    mf = mapping.get("matrix_from")
    if mf:
        rlab = ordered_periods(rows, mf["row_field"], mf.get("row_labels"), strip)
        clab = ordered_periods(rows, mf["col_field"], mf.get("col_labels"), strip)
        cell = {(str(r.get(mf["row_field"])), str(r.get(mf["col_field"]))):
                r.get(mf["value_field"]) for r in rows}
        spec["row_labels"] = rlab
        spec["col_labels"] = clab
        spec["matrix"] = [[cell.get((rl, cl)) for cl in clab] for rl in rlab]
        spec.pop("series", None) if not out_series else None

    return spec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", required=True, nargs="+",
                    help="saved InSync reply file(s), JSON or TOON, passed unchanged; "
                         "several files (e.g. pages) are read in the order given")
    ap.add_argument("--map", required=True, help="JSON file describing the mapping")
    ap.add_argument("--out", help="write the spec here (default: stdout)")
    ap.add_argument("--no-validate", action="store_true")
    args = ap.parse_args(argv)

    with open(args.map, "r", encoding="utf-8") as fh:
        mapping = json.load(fh)

    paged: List[str] = []
    try:
        rows: List[Dict[str, Any]] = []
        for path in args.raw:
            raw = load_raw(path)
            paged = reply_checks(raw, os.path.basename(path))[1]
            rows += find_rows(raw, mapping.get("rows_path"))
        spec = build_from_rows(rows, mapping)
    except SpecError as e:
        print(json.dumps({"ok": False, "error": str(e)}), file=sys.stderr)
        return 2

    if not args.no_validate:
        v = validate(spec)
        if not v["ok"]:
            print(json.dumps({"ok": False, "error": v["error"], "spec": spec},
                             indent=2), file=sys.stderr)
            return 1
        filled = sum(1 for s in spec.get("series", [])
                     for x in s.get("values", []) if x is not None)
        print(json.dumps({"ok": True, "chart_type": spec.get("chart_type"),
                          "x_values": len(spec.get("periods") or spec.get("categories") or []),
                          "series": len(spec.get("series", [])),
                          "data_points": filled,
                          "warnings": v["warnings"] + [
                              f"{w}: meta.has_more is true; fetch the next page and pass "
                              "it as another --raw file" for w in paged]}), file=sys.stderr)

    text = json.dumps(spec, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
