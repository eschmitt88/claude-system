"""Tests for the scheduled quota reading and the staleness marker.

Run:  ~/claude-system/coordinator/.venv/bin/python scripts/tests/test_usage_reading.py
Uses a temporary state directory; never calls claude.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["CLAUDE_STATE_DIR"] = _TMP.name
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator"))

from coordinator import agency, ratelimits, usage_reading  # noqa: E402

RESET = int(time.time()) // 3600 * 3600 + 3 * 86400
HW = {"cpu_percent": 1.0, "ram_percent": 1.0, "gpu_util_pct": 0.0, "disk_free_gb": 500.0}


def _reset():
    for f in (ratelimits.STATE_FILE, ratelimits.LOG_FILE):
        f.unlink(missing_ok=True)


def _stream(limits):
    """The shape `claude -p /usage` printed on 2.1.346 (2026-12-15)."""
    lines = [{"type": "system", "subtype": "init"},
             {"type": "assistant", "usage_report": {"rate_limits": limits and {"limits": limits}}},
             {"type": "result", "subtype": "success"}]
    return "\n".join(json.dumps(x) for x in lines)


WEEKLY = {"kind": "weekly_all", "group": "weekly", "percent": 13,
          "resets_at": "2026-12-21T21:00:00.892827+00:00", "scope": None}
SCOPED = {"kind": "weekly_scoped", "group": "weekly", "percent": 14, "resets_at": "2026-12-21T21:00:00.893018+00:00",
          "scope": {"model": {"display_name": "Fable"}, "surface": None}}
SESSION = {"kind": "session", "group": "session", "percent": 40, "resets_at": "2026-12-15T16:59:59.900000+00:00"}


def _raises(stream):
    try:
        usage_reading.parse(stream)
    except usage_reading.ReadingError:
        return True
    return False


def test_parse():
    got = usage_reading.parse(_stream([WEEKLY, SCOPED]))
    assert got["readings"] == [{"window": "seven_day", "used_pct": 13, "resets_at": 1797886800}]
    assert got["scoped"] == {"Fable": 14}
    got = usage_reading.parse(_stream([SESSION, WEEKLY]))
    assert [r["window"] for r in got["readings"]] == ["five_hour", "seven_day"]
    assert got["readings"][0]["resets_at"] % 60 == 0  # 16:59:59.9 → 17:00


def test_parse_refuses_to_guess():
    assert _raises("")
    assert _raises("not json")
    assert _raises(_stream(None))          # the usage request failed
    assert _raises(_stream([SCOPED]))      # no overall weekly limit


def test_record_logs_unchanged_readings_and_keeps_newest():
    _reset()
    assert ratelimits.record("seven_day", 13, RESET, 1000, "usage")
    assert ratelimits.record("seven_day", 13, RESET, 2000, "usage", scoped={"Fable": 14})
    assert not ratelimits.record("seven_day", 12, RESET, 1500, "usage")  # older: logged, not stored
    assert ratelimits.latest("seven_day")["observed_at"] == 2000
    obs = list(ratelimits.observations())
    assert [o["observed_at"] for o in obs] == [1000, 2000, 1500]
    assert obs[1]["scoped"] == {"Fable": 14}
    assert oct(ratelimits.LOG_FILE.stat().st_mode & 0o777) == "0o600"


def test_status_line_hook_shares_the_state():
    """The hook reads what the timer wrote: newer wins, whoever wrote it."""
    _reset()
    ratelimits.record("seven_day", 13, RESET, 1000, "usage")
    transcript = Path(_TMP.name) / "t.jsonl"
    transcript.write_text("")

    def render(pct, mtime):
        os.utime(transcript, (mtime, mtime))
        payload = {"session_id": "s", "transcript_path": str(transcript),
                   "rate_limits": {"seven_day": {"used_percentage": pct, "resets_at": RESET}}}
        subprocess.run(["bash", str(ROOT / "claude/hooks/statusline.sh")], input=json.dumps(payload),
                       text=True, check=True, capture_output=True, env={**os.environ})

    render(12, 500)
    assert ratelimits.latest("seven_day")["used_pct"] == 13
    render(15, 2000)
    assert ratelimits.latest("seven_day")["used_pct"] == 15
    ratelimits.record("seven_day", 16, RESET, 3000, "usage")
    assert ratelimits.latest("seven_day")["used_pct"] == 16


def test_main_fails_only_when_stale():
    _reset()
    fetch, usage_reading.fetch = usage_reading.fetch, lambda: "garbage"
    try:
        assert usage_reading.read() == 1   # nothing on record
        now = int(time.time())
        ratelimits.record("seven_day", 13, RESET, now - 3600, "usage")
        assert usage_reading.read() == 0   # a miss, but still fresh
        _reset()
        ratelimits.record("seven_day", 13, RESET, now - int((ratelimits.STALE_AFTER_H + 1) * 3600), "usage")
        assert usage_reading.read() == 1
        usage_reading.fetch = lambda: _stream([WEEKLY])
        assert usage_reading.read() == 0
        assert ratelimits.age_hours("seven_day") < 0.1
    finally:
        usage_reading.fetch = fetch


def test_verdict_is_logged_even_when_the_reading_fails():
    _reset()
    saved = usage_reading.fetch, usage_reading.ccusage.weekly_anchored
    usage_reading.fetch = lambda: "garbage"
    usage_reading.ccusage.weekly_anchored = lambda: _weekly(observed_pct=10.0, observation_age_min=30, cost_usd=1.234)
    try:
        usage_reading.main()
        usage_reading.ccusage.weekly_anchored = lambda: 1 / 0
        usage_reading.main()                            # a broken verdict is skipped, not fatal
    finally:
        usage_reading.fetch, usage_reading.ccusage.weekly_anchored = saved
    rows = [json.loads(x) for x in usage_reading.VERDICT_LOG.read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["pct"] == 10.0 and rows[0]["zone"] == "go" and rows[0]["server_usd"] == 1.23
    assert rows[0]["hold_line"] >= 80 and rows[0]["slow_line"] >= 60 and rows[0]["t"] > 0


def _weekly(**kw):
    return {"tokens": 10, "max20x_limit_tokens": 100, "pct_vs_max20x_limit": 10.0,
            "window_start": "2026-12-14T21:00:00+00:00", "window_end": "2026-12-21T21:00:00+00:00", **kw}


def test_verdict_says_when_the_estimate_is_stale():
    _reset()
    fresh = agency.verdict(weekly=_weekly(observed_pct=10.0, observation_age_min=30), hw=HW)
    assert "stale" not in fresh["headline"] and fresh["weekly"]["reading_stale"] is False
    old = agency.verdict(weekly=_weekly(observed_pct=10.0, observation_age_min=14 * 60), hw=HW)
    assert "estimate is 14h stale" in old["headline"] and old["weekly"]["reading_stale"] is True
    none = agency.verdict(weekly=_weekly(observed_pct=None), hw=HW)
    assert "no Anthropic reading this week (none on record)" in none["headline"]
    ratelimits.record("seven_day", 27, RESET, int(time.time()) - 85 * 3600, "usage")
    assert "newest is 85h old" in agency.verdict(weekly=_weekly(observed_pct=None), hw=HW)["headline"]
    # A marker only: the verdict itself does not move.
    assert fresh["verdict"] == old["verdict"] == none["verdict"] == "go"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"ok   {fn.__name__}")
    print(f"{len(fns)} passed")
