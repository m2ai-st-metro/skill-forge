#!/usr/bin/env python3
"""Stop hook: nag about /model-router dispatches this session left without an outcome.

The model-router skill logs every dispatch to ~/logs/model-router/routes.jsonl and is
supposed to log a matching outcome when the work returns. Outcome logging is manual, and
it fails exactly when it matters most: on 2026-08-13 the single worst dispatch of the
session went unlogged because the session was busy cleaning up the damage it caused. A
review loop built on that log would read a sample biased toward clean.

This hook closes the gap at the only moment it can: session end.

Scope guard (war-game failure mode 5): nags ONLY about routes carrying this session's id.
Without that it would nag every session about other sessions' ancient routes, hit nag
fatigue, and get ignored or removed. Routes older than the script's staleness window are
already excluded upstream by `log-route.mjs pending`, which reports them as abandoned.

No Orphan Loops declaration:
  owner: Matthew
  sink:  stderr at session end, plus the routes.jsonl gap it names
  kill:  advisory only, never blocks, always exits 0. If this fires with zero pending
         routes for 20 consecutive sessions it has no job and should be removed.

Always exits 0 (advisory), and fails silent on any error: a broken nag must never be the
reason a session cannot end.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

LOG_FILE = Path.home() / "logs" / "model-router" / "routes.jsonl"
SCRIPT = Path.home() / ".claude" / "skills" / "model-router" / "scripts" / "log-route.mjs"
TIMEOUT_SECONDS = 10


def main() -> int:
    # Nothing to do if the router has never run on this machine.
    if not LOG_FILE.is_file() or not SCRIPT.is_file():
        return 0

    session_id = ""
    try:
        raw = sys.stdin.read()
        if raw.strip():
            session_id = (json.loads(raw) or {}).get("session_id", "") or ""
    except Exception:
        # Malformed or absent stdin is not an error worth surfacing.
        return 0

    # Without a session id we cannot scope the nag, and an unscoped nag is the failure
    # mode this hook was designed to avoid. Stay silent rather than nag broadly.
    if not session_id:
        return 0

    try:
        proc = subprocess.run(
            ["node", str(SCRIPT), "pending", "--session", session_id, "--json"],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            return 0
        pending = (json.loads(proc.stdout) or {}).get("pending", [])
    except Exception:
        return 0

    if not pending:
        return 0

    lines = [
        "",
        f"[model-router] {len(pending)} dispatch(es) from this session have no logged outcome.",
        "  The review loop reads this log. An unlogged route biases it toward clean.",
    ]
    for route in pending:
        rid = route.get("id", "?")
        tier = route.get("tier", "?")
        task = (route.get("task") or "")[:70]
        lines.append(f"    {rid}  tier={tier}  {task}")
    lines.append(
        "  Log with: node ~/.claude/skills/model-router/scripts/log-route.mjs "
        "outcome --id <id> --result clean|needed-rework|escalated-tier"
    )
    lines.append("")
    print("\n".join(lines), file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Advisory hooks never block a session from ending.
        sys.exit(0)
