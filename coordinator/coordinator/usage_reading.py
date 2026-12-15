"""Scheduled reading of Anthropic's own plan usage, without a terminal.

claude/hooks/statusline.sh only sees a reading when a session in a
terminal gets a response, and nearly all usage here is print mode, which
never renders a status line. This asks the same question on a timer
(claude-usage-reading.timer, hourly at :50, so one lands ten minutes
before the weekly reset and one within the hour after it).

Mechanism: `claude -p /usage --output-format stream-json`. Claude Code
answers it locally (no model call, zero tokens) and attaches a structured
`usage_report` to the reply. Documented under `usage_report` in the Agent
SDK reference (code.claude.com/docs/en/agent-sdk/typescript), where the
shape is marked experimental: parse() therefore raises on anything it does
not recognise instead of guessing.

When Claude Code cannot fetch the limits it may show bars it loaded up to
60 minutes earlier, so a reading's `observed_at` can be up to an hour
optimistic.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import agency, ccusage, quota_shadow, ratelimits

KINDS = {"session": "five_hour", "weekly_all": "seven_day"}
_TIMEOUT_S = 90
# One line per hourly run: what the verdict was, to check later how often hold
# is reached and whether slow lowers the spend rate. Holds $: never in git.
VERDICT_LOG = ratelimits.STATE_DIR / "agency-verdicts.ndjson"


class ReadingError(Exception):
    """No usable reading; the message says why."""


def _claude_bin() -> str:
    # systemd user services do not have ~/.local/bin on PATH.
    found = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    if not os.access(found, os.X_OK):
        raise ReadingError(f"claude not found at {found}")
    return found


def fetch() -> str:
    """Raw stream-json output of one `/usage` run."""
    cmd = [
        _claude_bin(), "-p", "/usage",
        "--output-format", "stream-json", "--verbose",
        "--no-session-persistence",
        # Nothing here needs tools, MCP servers or this repo's hooks (the
        # SessionEnd hook commits and pushes).
        "--tools", "", "--strict-mcp-config",
        "--settings", '{"disableAllHooks":true}',
    ]
    # Run from an empty directory: no project settings or CLAUDE.md.
    with tempfile.TemporaryDirectory(prefix="claude-usage-") as cwd:
        try:
            proc = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise ReadingError(f"claude -p /usage gave no answer in {_TIMEOUT_S}s")
    if proc.returncode != 0:
        raise ReadingError(f"claude -p /usage exited {proc.returncode}: {proc.stderr.strip()[:200]}")
    return proc.stdout


def parse(stream: str) -> dict:
    """{"readings": [{window, used_pct, resets_at}], "scoped": {name: pct}}.

    A window Claude Code does not list is skipped (an account can have no
    5-hour limit); a report without the weekly one is an error."""
    report = None
    for line in stream.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and isinstance(msg.get("usage_report"), dict):
            report = msg["usage_report"]
    if report is None:
        raise ReadingError("no usage_report in the reply (not logged in with a subscription, or the format changed)")
    limits = (report.get("rate_limits") or {}).get("limits")
    if not limits:
        raise ReadingError("usage_report has no rate limits (the usage request failed, or the login lacks the scope)")
    readings, scoped = [], {}
    for lim in limits:
        pct, resets = lim.get("percent"), lim.get("resets_at")
        if not isinstance(pct, (int, float)):
            continue
        if lim.get("kind") == "weekly_scoped":
            name = (((lim.get("scope") or {}).get("model")) or {}).get("display_name")
            if name:
                scoped[name] = pct
        window = KINDS.get(lim.get("kind"))
        if window is None or not resets:
            continue
        # The reset wobbles by fractions of a second between calls; the
        # status line reports it as a whole minute.
        ts = datetime.fromisoformat(resets).timestamp()
        readings.append({"window": window, "used_pct": pct, "resets_at": int(round(ts / 60) * 60)})
    if not any(r["window"] == "seven_day" for r in readings):
        raise ReadingError(f"no weekly_all limit in the report (kinds: {[l.get('kind') for l in limits]})")
    return {"readings": readings, "scoped": scoped}


def _shadow(step, *args):
    """Run a step that must never cost us the reading."""
    try:
        return step(*args)
    except Exception as e:
        print(f"{getattr(step, '__name__', step)} skipped: {type(e).__name__}: {e}")
        return None


def log_verdict() -> None:
    """Append the verdict in force now. `zone` is the quota side alone, so a
    slow caused by busy hardware can be told from one caused by the quota."""
    weekly = ccusage.weekly_anchored()
    v = agency.verdict(weekly=weekly)
    p = v["weekly"]
    row = {"t": int(time.time()), "verdict": v["verdict"], "aggressiveness": v["aggressiveness"],
           "zone": p["zone"], "pct": p["pct"], "hold_line": p["hold_line"], "slow_line": p["slow_line"],
           "hours_to_reset": p["hours_to_reset"], "reading_age_h": p["reading_age_h"],
           "server_usd": (weekly or {}).get("cost_usd")}
    row = {k: round(x, 2) if isinstance(x, float) else x for k, x in row.items()}
    with open(VERDICT_LOG, "a", opener=lambda f, flags: os.open(f, flags, 0o600)) as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def main() -> int:
    """Take a reading, then log the verdict, reading or not."""
    rc = read()
    _shadow(log_verdict)
    return rc


def read() -> int:
    """Exit 0 on a reading, or on a miss while the newest reading is still
    fresh; exit 1 once it is stale, which the job ledger reports as a
    failing job (session-start notice, one push a day)."""
    predicted = _shadow(quota_shadow.before)  # before the answer is known
    try:
        got = parse(fetch())
    except ReadingError as e:
        age = ratelimits.age_hours("seven_day")
        stale = age is None or age > ratelimits.STALE_AFTER_H
        newest = "none on record" if age is None else f"{age:.1f}h old"
        print(f"no reading: {e}. Newest weekly reading: {newest}{' (STALE)' if stale else ''}")
        return 1 if stale else 0
    now = int(time.time())
    for r in got["readings"]:
        extra = {"scoped": got["scoped"]} if r["window"] == "seven_day" and got["scoped"] else {}
        ratelimits.record(**r, observed_at=now, source="usage", **extra)
        print(f"{r['window']}: {r['used_pct']}% used, resets {datetime.fromtimestamp(r['resets_at']).isoformat()}")
        if predicted and r["window"] == "seven_day":
            _shadow(quota_shadow.after, predicted, r["used_pct"], r["resets_at"], got["scoped"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
