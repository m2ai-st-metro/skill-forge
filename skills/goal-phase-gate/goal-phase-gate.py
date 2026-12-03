#!/usr/bin/env python3
"""goal-phase-gate.py: keep a goal's phase checklist honest, and keep production work out of
the goal's main thread.

STANDS ALONE: goal-scoped. No existing Stop hook owns checklist state (no-permission-stops.py
polices phrasing, ts-stop-check.py polices TS checks, check-uncommitted.sh polices git).
DELETE-CONDITION: GOAL-CHECKLIST.md Phase 5 "status: done" for the Quillmere goal
(~/content/m2ai/2026-11-05-museum-of-moving-types/GOAL-PLAN.md). Then cold-archive this file,
remove its settings.json entries, and delete ~/.claude/state/goal-phase-gate.json.

Armed only for session ids listed in ~/.claude/state/goal-phase-gate.json:
  {"sessions": ["<session_id>"], "checklist": "<path>", "checker": "<path to goal-check.py>"}
Any other session: no-op (exit 0, no output).

Stop: runs goal-check.evaluate() on the active phase and blocks when a tick disagrees with its
check, a complete phase is not closed out, or a side session is done but unverified. Unticked
plus failing is pending work and never blocks. After 3 consecutive blocks in one session it lets
the stop through with a warning, so a broken check cannot trap the session.

PreToolUse (Bash, browser navigate): denies production commands in the main thread
(hyperframes render/preview, ffmpeg encodes, generate-vo, ssh m2ai-demo, Flow navigation).
ffprobe and ffmpeg analysis (-f null, single-frame extraction) stay allowed.

Fail-open: an internal error exits 0 and appends to ~/.claude/logs/goal-phase-gate.log.
Self-test: goal-phase-gate.py --selftest
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import traceback

HOME = os.path.expanduser("~")
STATE = os.path.join(HOME, ".claude/state/goal-phase-gate.json")
COUNTER_DIR = os.path.join(HOME, ".claude/state/goal-phase-gate.blocks")
LOG = os.path.join(HOME, ".claude/logs/goal-phase-gate.log")
DEFAULT_CHECKER = os.path.join(HOME, "content/m2ai/2026-11-05-museum-of-moving-types/tools/goal-check.py")
MAX_CONSECUTIVE_BLOCKS = 3

SIDE_MSG = (
    "goal-phase-gate: production work does not run in the goal's main thread. "
    "Write a brief in sidework/ and start a side session (GOAL-PLAN.md, Side sessions)."
)


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg))
    except Exception:
        pass


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return None


def load_checker(path):
    spec = importlib.util.spec_from_file_location("goal_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- PreToolUse -------------------------------------------------------------------------

def bash_denied(cmd):
    if re.search(r"\bhyperframes\s+(render|preview)\b", cmd):
        return True
    if re.search(r"generate-vo", cmd):
        return True
    if re.search(r"\bssh\s+(-\S+\s+)*(\S+@)?m2ai-demo\b", cmd):
        return True
    for seg in re.split(r"&&|\|\||;|\|", cmd):
        # ffmpeg in command position only, so `grep ffmpeg notes.md` is not a production command
        if re.match(r"^\s*(?:(?:nice|nohup|time)\s+|timeout\s+\S+\s+)*(?:\S*/)?ffmpeg\b", seg):
            analysis = re.search(r"-f\s+null\b", seg) or re.search(r"-(frames:v|vframes)\s+1\b", seg)
            if not analysis:
                return True
    return False


def url_denied(url):
    return bool(re.search(r"(^|//|\.)(flow\.google\.com|labs\.google)(/|$)", url or ""))


def pre_tool(data):
    name = data.get("tool_name", "")
    ti = data.get("tool_input") or {}
    denied = False
    if name == "Bash":
        denied = bash_denied(ti.get("command", ""))
    elif name.endswith("navigate") or name.endswith("tabs_create_mcp"):
        denied = url_denied(ti.get("url", ""))
    if denied:
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": SIDE_MSG,
            }
        }
    return None


# ---- Stop -------------------------------------------------------------------------------

def _counter_path(sid):
    return os.path.join(COUNTER_DIR, re.sub(r"[^A-Za-z0-9_-]", "_", sid))


def stop(data, state):
    checker = load_checker(state.get("checker", DEFAULT_CHECKER))
    report = checker.evaluate(state["checklist"])
    v = checker.violations(report)
    cpath = _counter_path(data.get("session_id", "x"))
    if not v:
        try:
            os.remove(cpath)
        except FileNotFoundError:
            pass
        return None
    os.makedirs(COUNTER_DIR, exist_ok=True)
    n = 0
    try:
        n = int(open(cpath).read().strip() or 0)
    except Exception:
        pass
    n += 1
    open(cpath, "w").write(str(n))
    if n > MAX_CONSECUTIVE_BLOCKS:
        log("released after %d blocks: %s" % (n - 1, v))
        os.remove(cpath)
        return {"systemMessage": "goal-phase-gate: still %d checklist violation(s) after %d blocks; stop allowed. Fix GOAL-CHECKLIST.md: %s" % (len(v), MAX_CONSECUTIVE_BLOCKS, "; ".join(v))}
    reason = (
        "goal-phase-gate: GOAL-CHECKLIST.md disagrees with the live checks (phase %s). "
        "Update the checklist (tick only what passes; close the phase when complete) before stopping:\n- %s"
        % (report["phase"], "\n- ".join(v))
    )
    return {"decision": "block", "reason": reason}


# ---- Self-test --------------------------------------------------------------------------

FIXTURE = """# fixture
active_phase: 1

## Phase 1: Fixture
status: %(status)s
- [%(a)s] item A | check: cmd:%(a_cmd)s
- [%(b)s] item B | check: cmd:%(b_cmd)s
- [%(c)s] item C | check: manual

## Side sessions
| # | Name / id | Phase | Work | Resource held | Status | Artifact verified |
|---|---|---|---|---|---|---|
| 1 | s1 | 1 | x | none | %(side)s | %(ver)s |
"""


def selftest():
    checker = load_checker(DEFAULT_CHECKER)
    cases = [
        # name, fixture values, expected violation substrings (empty = clean)
        ("clean pending", dict(status="active", a="x", a_cmd="true", b=" ", b_cmd="false", c=" ", side="active", ver="no"), []),
        ("stale tick", dict(status="active", a=" ", a_cmd="true", b=" ", b_cmd="false", c=" ", side="active", ver="no"), ["STALE"]),
        ("false tick", dict(status="active", a="x", a_cmd="false", b=" ", b_cmd="false", c=" ", side="active", ver="no"), ["FALSE TICK"]),
        ("complete not closed", dict(status="active", a="x", a_cmd="true", b="x", b_cmd="true", c="x", side="archived", ver="yes"), ["not closed"]),
        ("done not advanced", dict(status="done", a="x", a_cmd="true", b="x", b_cmd="true", c="x", side="archived", ver="yes"), ["not advanced"]),
        ("side unverified", dict(status="active", a="x", a_cmd="true", b=" ", b_cmd="false", c=" ", side="done", ver="no"), ["not verified"]),
    ]
    fails = 0
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "GOAL-CHECKLIST.md")
        for name, vals, expect in cases:
            open(p, "w").write(FIXTURE % vals)
            v = checker.violations(checker.evaluate(p))
            ok = (not expect and not v) or (expect and all(any(e in x for x in v) for e in expect) and len(v) == len(expect))
            print("%-20s %s  %s" % (name, "ok" if ok else "FAIL", v))
            fails += 0 if ok else 1
        # Regression 2026-11-08: side:closed passed vacuously when the phase had no side rows.
        open(p, "w").write("active_phase: 1\n\n## Phase 1: F\nstatus: active\n- [x] closed | check: side:closed\n")
        v = checker.violations(checker.evaluate(p))
        ok = any("FALSE TICK" in x for x in v)
        print("%-20s %s  %s" % ("side with no rows", "ok" if ok else "FAIL", v))
        fails += 0 if ok else 1
    pre = [
        ("npx hyperframes render --out x.mp4", True),
        ("ffmpeg -i a.mp4 -c:v libx264 b.mp4", True),
        ("ffmpeg -i a.mp4 -af ebur128 -f null -", False),
        ("ffmpeg -ss 3 -i a.mp4 -frames:v 1 f.png", False),
        ("ffprobe -v error a.mp4", False),
        ("node tools/vo/generate-vo.mjs --only b08a", True),
        ("ssh m2ai-demo dir", True),
        ("ssh gaming-pc dir", False),
        ("git status && ffmpeg -y -i a.mov out.mp4", True),
        ("grep -n ffmpeg AAR.md", False),
        ("timeout 60 /usr/bin/ffmpeg -i a.mov out.mp4", True),
    ]
    for cmd, want in pre:
        got = bash_denied(cmd)
        ok = got == want
        print("%-45s deny=%-5s %s" % (cmd[:45], got, "ok" if ok else "FAIL"))
        fails += 0 if ok else 1
    for url, want in [("https://flow.google.com/project/x", True), ("https://labs.google/fx/tools/flow", True), ("https://memyselfplusai.com/videos", False)]:
        ok = url_denied(url) == want
        print("%-45s deny=%-5s %s" % (url, url_denied(url), "ok" if ok else "FAIL"))
        fails += 0 if ok else 1
    print("selftest: %s" % ("PASS" if not fails else "%d FAIL" % fails))
    return 1 if fails else 0


def main():
    if "--selftest" in sys.argv:
        return selftest()
    raw = sys.stdin.read()
    try:
        data = json.loads(raw or "{}")
        state = load_state()
        if not state or data.get("session_id") not in state.get("sessions", []):
            return 0
        event = data.get("hook_event_name", "")
        out = pre_tool(data) if event == "PreToolUse" else stop(data, state) if event == "Stop" else None
        if out:
            print(json.dumps(out))
    except Exception:
        log("internal error, failing open:\n" + traceback.format_exc())
    return 0


if __name__ == "__main__":
    sys.exit(main())
