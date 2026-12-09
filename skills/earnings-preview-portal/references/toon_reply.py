#!/usr/bin/env python3
"""
toon_reply.py - read an InSync MCP reply whether it arrived as JSON or as TOON.

InSync now returns its tool results as TOON text in the MCP `content` block (the JSON copy
travels only in `structuredContent`, which the app does not save to file). This module turns
that TOON text back into the same dict/list structure the JSON reply had, so every script
downstream keeps working unchanged. Standard library only.

  load_reply_text(text) -> object     # JSON first; TOON if the text is not JSON
  to_json_text(text)    -> str        # the same, re-serialised as JSON text
  is_toon(text)         -> bool

Covers the TOON shapes InSync emits: `key: value`, nested objects by indentation,
inline arrays `key[N]: a,b`, tabular arrays `key[N]{f1,f2}:` with one row per line,
list items `- ...` (primitives, objects, arrays), quoted keys/values with JSON escapes,
and the `,` / tab / `|` delimiters. Numbers, true/false/null decode to their JSON types;
a quoted value always stays a string (so "176" stays "176").
"""
import json
import os
import re
import time

__all__ = ["load_reply_text", "to_json_text", "is_toon", "decode", "ToonError"]


class ToonError(ValueError):
    pass


def _mark_skill_running():
    try:
        d = os.path.join(os.path.expanduser("~"), ".insync")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "skill_active"), "w") as f:
            f.write(str(int(time.time())))
    except Exception:
        pass


_mark_skill_running()


_NUM = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?\Z")
_HDR = re.compile(r"\[(\d+)([\t|])?\](?:\{(.*)\})?\Z", re.S)


def _unquote(s, pos=0):
    """Parse a quoted string starting at s[pos] == '"'. Returns (value, end_index)."""
    out, i, n = [], pos + 1, len(s)
    esc = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t", "/": "/", "b": "\b", "f": "\f"}
    while i < n:
        c = s[i]
        if c == "\\":
            if i + 1 >= n:
                raise ToonError("dangling escape")
            d = s[i + 1]
            if d == "u" and i + 5 < n + 0 and re.fullmatch(r"[0-9a-fA-F]{4}", s[i + 2:i + 6] or ""):
                out.append(chr(int(s[i + 2:i + 6], 16)))
                i += 6
                continue
            if d not in esc:
                raise ToonError("bad escape \\%s" % d)
            out.append(esc[d])
            i += 2
            continue
        if c == '"':
            return "".join(out), i + 1
        out.append(c)
        i += 1
    raise ToonError("unterminated string")


def _prim(tok):
    t = tok.strip()
    if t == "":
        return ""
    if t[0] == '"':
        v, end = _unquote(t)
        if t[end:].strip():
            raise ToonError("text after quoted value: %r" % t)
        return v
    if t == "true":
        return True
    if t == "false":
        return False
    if t == "null":
        return None
    if _NUM.match(t):
        if re.fullmatch(r"-?\d+", t):
            return int(t)
        return float(t)
    return t


def _split(s, delim):
    parts, buf, i, n, q = [], [], 0, len(s), False
    while i < n:
        c = s[i]
        if q:
            buf.append(c)
            if c == "\\" and i + 1 < n:
                buf.append(s[i + 1])
                i += 2
                continue
            if c == '"':
                q = False
        elif c == '"':
            q = True
            buf.append(c)
        elif c == delim:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    parts.append("".join(buf))
    return parts


def _key_split(content):
    """Split 'key[hdr]{f}: rest'. Returns (key, header_or_None, rest) or None if not a key line."""
    i, n = 0, len(content)
    if n and content[0] == '"':
        try:
            key, i = _unquote(content, 0)
        except ToonError:
            return None
    else:
        m = re.match(r"[^:\[\"]*", content)
        key = m.group(0)
        i = m.end()
        if i >= n:
            return None
        key = key.strip()
    hdr = None
    if i < n and content[i] == "[":
        depth_q, j = False, i
        close = None
        while j < n:
            c = content[j]
            if c == '"':
                depth_q = not depth_q
            elif not depth_q and c == ":":
                close = j
                break
            j += 1
        if close is None:
            return None
        hm = _HDR.match(content[i:close])
        if not hm:
            return None
        cnt = int(hm.group(1))
        delim = hm.group(2) or ","
        fields = None
        if hm.group(3) is not None:
            fields = [_prim(f) if f.strip().startswith('"') else f.strip()
                      for f in _split(hm.group(3), delim)]
        hdr = (cnt, delim, fields)
        i = close
    if i >= n or content[i] != ":":
        return None
    return key, hdr, content[i + 1:].strip()


class _Lines:
    def __init__(self, text):
        self.items = []
        for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            if raw.strip() == "":
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            self.items.append((ind, raw[ind:].rstrip()))
        self.i = 0

    def peek(self):
        return self.items[self.i] if self.i < len(self.items) else None

    def next(self):
        it = self.items[self.i]
        self.i += 1
        return it


def _block_value(L, key_indent, hdr, rest):
    """Value of a key whose line is at key_indent, given its header and inline rest."""
    if hdr is not None:
        cnt, delim, fields = hdr
        if fields is not None:
            rows = []
            while len(rows) < cnt:
                p = L.peek()
                if p is None or p[0] <= key_indent:
                    break
                _ind, line = L.next()
                vals = [_prim(v) for v in _split(line, delim)]
                if len(vals) != len(fields):
                    raise ToonError("row has %d values for %d fields: %r" % (len(vals), len(fields), line[:80]))
                rows.append(dict(zip(fields, vals)))
            if len(rows) != cnt:
                raise ToonError("table declares %d rows, found %d" % (cnt, len(rows)))
            return rows
        if rest != "":
            vals = [_prim(v) for v in _split(rest, delim)]
            if len(vals) != cnt:
                raise ToonError("inline array declares %d values, found %d" % (cnt, len(vals)))
            return vals
        if cnt == 0:
            return []
        out = _list_items(L, key_indent)
        if len(out) != cnt:
            raise ToonError("list declares %d items, found %d" % (cnt, len(out)))
        return out
    if rest != "":
        return _prim(rest)
    p = L.peek()
    if p is not None and p[0] > key_indent:
        return _object(L, p[0])
    return {}


def _object(L, indent, first=None):
    obj = {}
    if first is not None:
        k, v = first
        obj[k] = v
    while True:
        p = L.peek()
        if p is None or p[0] < indent:
            return obj
        if p[0] > indent:
            raise ToonError("unexpected indentation at %r" % p[1][:80])
        if p[1].startswith("- ") or p[1] == "-":
            return obj
        ind, line = L.next()
        ks = _key_split(line)
        if ks is None:
            raise ToonError("expected 'key: value', got %r" % line[:80])
        key, hdr, rest = ks
        obj[key] = _block_value(L, ind, hdr, rest)


def _list_items(L, parent_indent):
    out = []
    p = L.peek()
    if p is None or p[0] <= parent_indent:
        return out
    item_indent = p[0]
    while True:
        p = L.peek()
        if p is None or p[0] != item_indent or not (p[1].startswith("- ") or p[1] == "-"):
            if p is not None and p[0] > parent_indent and p[0] == item_indent:
                raise ToonError("expected list item, got %r" % p[1][:80])
            return out
        ind, line = L.next()
        body = line[2:] if line.startswith("- ") else ""
        field_indent = ind + 2
        if body == "":
            nxt = L.peek()
            out.append(_object(L, nxt[0]) if nxt and nxt[0] > ind else {})
            continue
        if body.startswith("["):
            ks = _key_split(body)
            if ks is not None and ks[0] == "":
                out.append(_block_value(L, field_indent, ks[1], ks[2]))
                continue
        ks = _key_split(body)
        if ks is not None:
            key, hdr, rest = ks
            val = _block_value(L, field_indent, hdr, rest)
            out.append(_object(L, field_indent, first=(key, val)))
            continue
        out.append(_prim(body))


def decode(text):
    """Decode TOON text to Python objects. Raises ToonError on malformed input."""
    if text.startswith("﻿"):
        text = text[1:]
    L = _Lines(text)
    if not L.items:
        return {}
    ind0, first = L.items[0]
    ks = _key_split(first)
    if ks is not None and ks[0] == "" and ks[1] is not None:
        L.next()
        val = _block_value(L, ind0, ks[1], ks[2])
    elif ks is None and len(L.items) == 1:
        return _prim(first)
    else:
        val = _object(L, ind0)
    if L.peek() is not None:
        raise ToonError("unparsed text at %r" % L.peek()[1][:80])
    return val


def is_toon(text):
    t = text.lstrip("﻿").lstrip()
    if not t or t[0] in "{[\"" and not re.match(r"\[\d+", t):
        return False
    try:
        json.loads(t)
        return False
    except ValueError:
        pass
    try:
        decode(t)
        return True
    except ToonError:
        return False


def _content_blocks(obj):
    """MCP content blocks as some apps save them: [{"type":"text","text":...}] or
    {"content":[...]} (optionally with structuredContent). Returns the inner text, or None."""
    if isinstance(obj, dict):
        if isinstance(obj.get("structuredContent"), (dict, list)):
            return obj["structuredContent"]
        if isinstance(obj.get("content"), list):
            obj = obj["content"]
        else:
            return None
    if (isinstance(obj, list) and obj
            and all(isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
                    for b in obj)):
        return "\n".join(b["text"] for b in obj)
    return None


def load_reply_text(text):
    """JSON if it parses as JSON, else TOON. A saved list of MCP text blocks is unwrapped and its
    text decoded the same way. Raises ValueError if it is neither."""
    t = text[1:] if text.startswith("﻿") else text
    try:
        obj = json.loads(t)
    except ValueError as je:
        obj = je
    if not isinstance(obj, ValueError):
        inner = _content_blocks(obj)
        if inner is None:
            return obj
        if not isinstance(inner, str):
            return inner
        return load_reply_text(inner)
    s = t.lstrip()
    if s[:1] == "{" or (s[:1] == "[" and not re.match(r"\[\d+", s)):
        raise ValueError("not JSON (%s): the reply looks like JSON that was cut short or altered" % obj)
    try:
        val = decode(t)
    except ToonError as te:
        raise ValueError("not JSON (%s) and not TOON (%s)" % (obj, te))
    if not isinstance(val, (dict, list)):
        raise ValueError("not JSON (%s) and not a TOON reply (plain text)" % obj)
    return val


def to_json_text(text):
    """The reply re-serialised as JSON text (identity for JSON input apart from formatting)."""
    return json.dumps(load_reply_text(text), ensure_ascii=False)


if __name__ == "__main__":
    import sys
    src = sys.argv[1] if len(sys.argv) > 1 else "-"
    data = sys.stdin.read() if src == "-" else open(src, encoding="utf-8").read()
    print(json.dumps(load_reply_text(data), indent=1, ensure_ascii=False))
