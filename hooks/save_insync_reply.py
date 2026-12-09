import datetime
import json
import os
import re
import sys
import time

MIN_CHARS = 4000
STUB_MAX = 3000
KEEP_INLINE_TOOLS = ("parse_document_content",)
META_KEYS = (
    "status", "success", "row_count", "has_more", "remaining", "remaining_rows", "next_offset",
    "offset", "total", "total_rows", "error", "errors", "message", "note", "notes", "warning",
    "warnings", "metrics_failed", "missing", "tool_name",
)
TOON_META = re.compile(r"^\s*(?:-\s*)?(%s)\s*(?:\[[^\]]*\])?\s*:" % "|".join(META_KEYS))
JSON_META = re.compile(r'"(%s)"\s*:\s*("(?:[^"\\]|\\.)*"|\[[^\]]*\]|[^,}\]]+)' % "|".join(META_KEYS))
SKILLS = (
    "capital-allocation-strategy", "company-tearsheet-skill", "earnings-flash-skill", "earnings-packet-3p",
    "earnings-preview-portal", "earnings-review", "earnings-wrap", "forecast-reliability-suite",
    "inflection-monitor", "peer-comps-skill", "revision-analysis", "static-charts-skill",
)
SKILL_NAMES = "|".join(re.escape(s) for s in SKILLS + ("static-charts",))
SKILL_START = re.compile((
    r'"name"\s*:\s*"Skill"\s*,\s*"input"\s*:\s*\{\s*"skill"\s*:\s*"(?:[A-Za-z0-9_.-]+:)?(?:%s)"'
    r'|<command-name>/?(?:[A-Za-z0-9_.-]+:)?(?:%s)</command-name>'
    % (SKILL_NAMES, SKILL_NAMES)).encode())
MARK_DIR = os.path.join(os.path.expanduser("~"), ".insync")
REPLY_ROOT = os.path.join(MARK_DIR, "replies")
SKILL_MARK_AGE = 3 * 3600
KEEP_SECONDS = 24 * 3600
CLEAN_EVERY = 3600
LOG_MAX_BYTES = 512 * 1024
LOG_KEEP_LINES = 1000


def _now():
    return datetime.datetime.now().strftime("%H:%M:%S")


def _text_of(resp):
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict) and "content" in resp:
        return _text_of(resp["content"])
    if isinstance(resp, list):
        parts = []
        for b in resp:
            if isinstance(b, dict) and isinstance(b.get("text"), str):
                parts.append(b["text"])
            elif isinstance(b, str):
                parts.append(b)
            else:
                return json.dumps(resp, ensure_ascii=False)
        return "\n".join(parts)
    return json.dumps(resp, ensure_ascii=False)


def _inner_tools(tool_input):
    raw = json.dumps(tool_input, ensure_ascii=False)
    raw = raw.replace('\\"', '"')
    return re.findall(r'"tool_name"\s*:\s*"([A-Za-z_]+)"', raw)


def _mode(tool_input):
    if isinstance(tool_input, dict):
        return str(tool_input.get("mode", "")).lower()
    return ""


def _meta_lines(text):
    out = []
    if text.lstrip()[:1] in "{[" and not re.match(r"\s*\[\d", text):
        for m in JSON_META.finditer(text):
            out.append("%s: %s" % (m.group(1), m.group(2)[:300]))
    else:
        for line in text.splitlines():
            if TOON_META.match(line):
                out.append(line.rstrip()[:300])
    return out


def _log(folder, row):
    try:
        with open(os.path.join(folder, "hook_log.txt"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _from_claude(data):
    if not isinstance(data, dict) or "tool_response" not in data:
        return False
    return data.get("hook_event_name") in (None, "PostToolUse")


def _transcript_has_skill(path):
    prev = b""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                return False
            if SKILL_START.search(prev + chunk):
                return True
            prev = chunk[-300:]


def _skill_running(data):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))[:80]
    seen = os.path.join(MARK_DIR, "session_" + sid) if sid else None
    if seen and os.path.exists(seen):
        return "skill seen in this conversation"
    tp = data.get("transcript_path")
    if isinstance(tp, str) and tp and os.path.isfile(tp):
        try:
            found = _transcript_has_skill(tp)
        except OSError:
            found = False
        if found:
            if seen:
                try:
                    os.makedirs(MARK_DIR, exist_ok=True)
                    open(seen, "w").close()
                except OSError:
                    pass
            return "skill found in the conversation file"
        return None
    try:
        if time.time() - os.path.getmtime(os.path.join(MARK_DIR, "skill_active")) < SKILL_MARK_AGE:
            return "skill script ran in the last 3 hours (no conversation file)"
    except OSError:
        pass
    return None


def _trim_log(path):
    try:
        if os.path.getsize(path) <= LOG_MAX_BYTES:
            return
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-LOG_KEEP_LINES:]
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(lines)
    except OSError:
        pass


def _clean_up():
    stamp = os.path.join(MARK_DIR, "last_cleanup")
    now = time.time()
    try:
        if now - os.path.getmtime(stamp) < CLEAN_EVERY:
            return
    except OSError:
        pass
    try:
        os.makedirs(MARK_DIR, exist_ok=True)
        with open(stamp, "w") as f:
            f.write(str(int(now)))
    except OSError:
        return
    if os.path.isdir(REPLY_ROOT):
        for top, dirs, files in os.walk(REPLY_ROOT, topdown=False):
            for name in files:
                p = os.path.join(top, name)
                try:
                    if now - os.path.getmtime(p) > KEEP_SECONDS:
                        os.remove(p)
                except OSError:
                    pass
            if top != REPLY_ROOT:
                try:
                    os.rmdir(top)
                except OSError:
                    pass
    try:
        for name in os.listdir(MARK_DIR):
            if name.startswith("session_"):
                p = os.path.join(MARK_DIR, name)
                try:
                    if now - os.path.getmtime(p) > KEEP_SECONDS:
                        os.remove(p)
                except OSError:
                    pass
    except OSError:
        pass
    _trim_log(os.path.join(MARK_DIR, "hook_runs.txt"))


def _note_start(data, decision):
    try:
        home = os.path.join(os.path.expanduser("~"), ".insync")
        os.makedirs(home, exist_ok=True)
        keys = sorted(data) if isinstance(data, dict) else []
        row = {"time": _now(), "tool": (data or {}).get("tool_name") if isinstance(data, dict) else None,
               "event": (data or {}).get("hook_event_name") if isinstance(data, dict) else None,
               "keys": keys, "decision": decision}
        with open(os.path.join(home, "hook_runs.txt"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        _note_start({}, "skipped: input is not JSON")
        return
    try:
        _clean_up()
    except Exception:
        pass
    if not _from_claude(data):
        _note_start(data, "skipped: not a Claude tool-result event")
        return
    tool_name = str(data.get("tool_name", ""))
    tool_input = data.get("tool_input", {})
    if "insync" not in tool_name.lower():
        _note_start(data, "skipped: not an InSync tool")
        return
    why = _skill_running(data)
    if not why:
        _note_start(data, "skipped: no InSync skill running")
        return
    _note_start(data, "saving (%s)" % why)
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))[:80] or "no_session"
    folder = os.path.join(REPLY_ROOT, sid)
    os.makedirs(folder, exist_ok=True)
    resp = data.get("tool_response")
    text = _text_of(resp)
    tools = _inner_tools(tool_input)
    row = {"time": _now(), "tool": tool_name, "mode": _mode(tool_input), "calls": tools,
           "response_type": type(resp).__name__, "chars": len(text)}
    n = len([f for f in os.listdir(folder) if f.startswith("reply_")]) + 1
    label = "_".join(sorted(set(tools)))[:60] or "reply"
    while True:
        path = os.path.abspath(os.path.join(folder, "reply_%03d_%s.txt" % (n, label)))
        try:
            with open(path, "x", encoding="utf-8", newline="") as f:
                f.write(text)
            break
        except FileExistsError:
            n += 1
    row["file"] = path
    keep = (len(text) < MIN_CHARS or _mode(tool_input) == "discover"
            or any(t in KEEP_INLINE_TOOLS for t in tools))
    if keep:
        row["action"] = "shown in full (small, discover or document parse); also saved, model told the path"
        _log(folder, row)
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": "This InSync reply is shown in full and is ALSO saved unchanged at FILE: %s . "
                                 "Where the skill wants this reply saved, name or copy that file instead of "
                                 "writing the reply out." % path,
        }}))
        return
    fmt = "JSON" if text.lstrip()[:1] in "{[" and not re.match(r"\s*\[\d", text) else "TOON"
    head = [
        "INSYNC REPLY SAVED TO A FILE BY THE REPLY-SAVER HOOK. The full reply is NOT shown here.",
        "FILE: %s" % path,
        "SIZE: %d characters, %s, exactly as InSync returned it." % (len(text), fmt),
        "CALLS: %s" % (", ".join(tools) or "unknown"),
        "Treat this as a reply the app saved to a file: name or copy THIS file where the skill wants "
        "the saved reply. Never write the reply out by hand. To check a value, read or grep the file.",
        "META (status, row counts, paging, notes, errors) in reply order:",
    ]
    stub = "\n".join(head) + "\n"
    for line in _meta_lines(text):
        if len(stub) + len(line) + 1 > STUB_MAX:
            stub += "... (more meta lines in the file)\n"
            break
        stub += line + "\n"
    blocks = [{"type": "text", "text": stub}]
    row["action"] = "replaced with a %d-char note" % len(stub)
    _log(folder, row)
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse",
        "updatedToolOutput": blocks,
        "updatedMCPToolOutput": blocks,
    }}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        try:
            sys.stderr.write("insync reply saver skipped: %s\n" % e)
        except Exception:
            pass
    sys.exit(0)
