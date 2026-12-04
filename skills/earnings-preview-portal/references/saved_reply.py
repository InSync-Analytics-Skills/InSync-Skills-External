"""Read one saved InSync reply (JSON or TOON, exactly as returned) and refuse a file cut short.

load_reply_file(path) returns the same structure the JSON reply had. It stops with a plain
"re-run the call" message when the file cannot be read, is neither JSON nor TOON, or holds fewer
rows than its own meta.row_count says.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from toon_reply import load_reply_text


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


def _members(d):
    if isinstance(d, list):
        out = []
        for x in d:
            out.extend(_members(x))
        return out
    if isinstance(d, dict) and "meta" not in d and "status" not in d and d \
            and all(isinstance(v, (dict, list)) for v in d.values()):
        out = []
        for v in d.values():
            out.extend(_members(v))
        return out
    return [d] if isinstance(d, dict) else []


def cut_short(reply):
    """(rows found, rows meta.row_count says) for the first block that is short, else None."""
    for env in _members(reply):
        meta = env.get("meta")
        want = meta.get("row_count") if isinstance(meta, dict) else None
        if not isinstance(want, int) or isinstance(want, bool):
            continue
        got = _rows_in(env.get("data"))
        if got < want:
            return got, want
    return None


def check_reply(reply, label):
    c = cut_short(reply)
    if c:
        raise SystemExit("%s holds %d of the %d row(s) its meta.row_count says, so it was cut "
                         "short. Re-run the call and save the reply exactly as returned."
                         % (label, c[0], c[1]))
    return reply


def load_reply_text_checked(text, label):
    try:
        reply = load_reply_text(text)
    except ValueError as e:
        raise SystemExit("%s is neither JSON nor TOON (%s), so it was cut or altered. Re-run the "
                         "call and save the reply exactly as returned." % (label, e))
    return check_reply(reply, label)


def load_reply_file(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
    except OSError as e:
        raise SystemExit("%s: the saved reply cannot be read (%s). Save the reply exactly as "
                         "returned and name that file." % (path, e))
    return load_reply_text_checked(text, path)
