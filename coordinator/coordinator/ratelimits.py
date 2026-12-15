"""Ground-truth plan usage: Anthropic's own utilisation for the 5-hour and
7-day windows, from two writers that share STATE_FILE, LOG_FILE and a lock:

- usage_reading.py, hourly on a timer. Logs every reading, changed or not,
  with `"source": "usage"`.
- claude/hooks/statusline.sh, after each response in a terminal session.
  Logs changes only. Print mode (claude -p, scheduled jobs, the SSH bridge,
  Remote Control sessions) never renders a status line.

STATE_FILE keeps the newest reading per window. Each record:

    {"used_pct": 41.0, "resets_at": <epoch s>, "observed_at": <epoch s>,
     "session_id": "..."}

From the status line, `observed_at` is the mtime of the session's
transcript, i.e. roughly its last API response — not when the line
re-rendered, so an idle session does not overwrite a newer reading. From
/usage it is the time of the call.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

STATE_DIR = Path(os.environ.get("CLAUDE_STATE_DIR") or Path.home() / ".claude" / "state")
STATE_FILE = STATE_DIR / "rate-limits.json"
LOG_FILE = STATE_DIR / "rate-limits.ndjson"

LOCK_FILE = STATE_DIR / "rate-limits.lock"  # shared with statusline.sh (flock)

# Readings arrive hourly; past this many hours several in a row are missing
# and the % is mostly our own estimate. Past it the estimate is marked stale,
# the reading job starts failing, and agency.py uses STALE_TRIGGER_P.
STALE_AFTER_H = 6.0

WINDOWS = {"five_hour": timedelta(hours=5), "seven_day": timedelta(days=7)}


def _valid(rec) -> bool:
    return (
        isinstance(rec, dict)
        and isinstance(rec.get("used_pct"), (int, float))
        and isinstance(rec.get("resets_at"), (int, float))
        and isinstance(rec.get("observed_at"), (int, float))
    )


def latest(window: str) -> Optional[dict]:
    """Newest stored reading for `five_hour` / `seven_day`, or None."""
    try:
        rec = json.loads(STATE_FILE.read_text()).get(window)
    except (OSError, ValueError, AttributeError):
        return None
    return rec if _valid(rec) else None


def age_hours(window: str, now: Optional[float] = None) -> Optional[float]:
    """Hours since the newest reading, even one from a past window, or None."""
    rec = latest(window)
    if rec is None:
        return None
    return max(0.0, ((now or time.time()) - rec["observed_at"]) / 3600)


def record(window: str, used_pct: float, resets_at: int, observed_at: int,
           source: str, **extra) -> bool:
    """Log a reading, and make it the stored one unless a newer exists.
    Returns whether it was stored. Same order as statusline.sh: log first,
    then swap the state file."""
    rec = {"used_pct": used_pct, "resets_at": resets_at,
           "observed_at": observed_at, "session_id": None, "source": source}
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    opener = lambda p, flags: os.open(p, flags, 0o600)
    with open(LOCK_FILE, "w", opener=opener) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(LOG_FILE, "a", opener=opener) as fh:
            fh.write(json.dumps({"ts": int(time.time()), "window": window, **rec, **extra},
                                separators=(",", ":")) + "\n")
        prev = latest(window)
        if prev is not None and prev["observed_at"] > observed_at:
            return False
        try:
            state = json.loads(STATE_FILE.read_text())
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        state.update({window: rec, "updated_at": int(time.time())})
        tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
        with open(tmp, "w", opener=opener) as fh:
            fh.write(json.dumps(state, separators=(",", ":")))
        tmp.replace(STATE_FILE)
    return True


def observations() -> Iterator[dict]:
    """Every logged reading (each has a `window` key), oldest first."""
    try:
        fh = LOG_FILE.open()
    except OSError:
        return
    with fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if _valid(rec) and rec.get("window") in WINDOWS:
                yield rec


def current_window(window: str, now: Optional[datetime] = None):
    """(start, end, anchor) for the window containing `now`, from the last
    known resets_at — rolled forward by whole periods if that reset has
    already passed (no session has reported since). anchor is the stored
    reading when it belongs to this window, else None. Returns None when
    no reading was ever stored. The 5h window only exists while a session
    is active, so it is never rolled forward."""
    rec = latest(window)
    if rec is None:
        return None
    now = now or datetime.now(timezone.utc)
    period = WINDOWS[window]
    end = datetime.fromtimestamp(rec["resets_at"], timezone.utc)
    if end <= now:
        if window == "five_hour":
            return None
        while end <= now:
            end += period
    start = end - period
    anchor = rec if rec["resets_at"] == end.timestamp() else None
    return start, end, anchor
