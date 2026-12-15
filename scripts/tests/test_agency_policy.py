"""Tests for the weekly-quota lines and the checker-failure alert.

Run:  ~/claude-system/coordinator/.venv/bin/python scripts/tests/test_agency_policy.py
Uses a temporary state directory and a fake `curl`; sends nothing.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["CLAUDE_STATE_DIR"] = _TMP.name
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator"))

from coordinator import agency, ratelimits  # noqa: E402

IDLE = {"cpu_percent": 1.0, "ram_percent": 1.0, "gpu_util_pct": 0.0, "disk_free_gb": 500.0}


def _verdict(pct, day, observed=None, age_min=5, **hw):
    """Verdict `day` days into the week at an estimated `pct`."""
    start = datetime.now(timezone.utc) - timedelta(days=day)
    weekly = {"tokens": int(pct * 10), "max20x_limit_tokens": 1000, "pct_vs_max20x_limit": pct,
              "observed_pct": pct if observed is None else observed, "observation_age_min": age_min,
              "window_start": start.isoformat(), "window_end": (start + timedelta(days=7)).isoformat()}
    return agency.verdict(weekly=weekly, hw={**IDLE, **hw})


def test_lines():
    # day 0: slow 60, hold 80; day 3.25 (half way up): 80 and 90.
    assert [_verdict(p, 0)["verdict"] for p in (59, 61, 79, 81)] == ["go", "slow", "slow", "hold"]
    assert [_verdict(p, 3.25)["verdict"] for p in (79, 81, 89, 91)] == ["go", "slow", "slow", "hold"]


def test_last_12_hours_have_no_pacing_but_stop_at_100():
    assert _verdict(99, 6.3)["verdict"] == "slow"      # 17 h left: lines at 98.8 and 99.4
    for day in (6.5, 6.75, 6.99):
        last = _verdict(99, day)
        assert last["verdict"] == "go" and last["suggested_session_tokens"] > 0
        assert _verdict(100, day)["verdict"] == "hold"
        assert _verdict(104, day, observed=98)["verdict"] == "hold"   # our own estimate counts too
    assert _verdict(99, 6.75, disk_free_gb=5.0)["verdict"] == "hold"
    assert _verdict(99, 6.75, cpu_percent=90.0)["verdict"] == "slow"


def test_trigger_probability():
    # At 0.5 the rule is the median estimate, however old the reading.
    for observed in (None, 50.0):
        assert _verdict(79, 0, observed)["verdict"] == "slow"
        assert _verdict(81, 0, observed)["verdict"] == "hold"
    agency.TRIGGER_P = 0.10
    try:
        assert _verdict(75, 0)["verdict"] == "slow"                # just read: certain
        assert _verdict(75, 0, observed=20.0)["verdict"] == "hold" # mostly guessed
    finally:
        agency.TRIGGER_P = 0.50


def test_stale_reading_lowers_the_trigger_until_a_fresh_one():
    assert (agency.TRIGGER_P, agency.STALE_TRIGGER_P, ratelimits.STALE_AFTER_H) == (0.50, 0.20, 6.0)
    near_hold, near_slow = dict(pct=72, day=0, observed=20.0), dict(pct=55, day=0, observed=20.0)
    for age_min, want in ((30, ["slow", "go"]), (360, ["slow", "go"]), (361, ["hold", "slow"]), (30, ["slow", "go"])):
        got = [_verdict(**case, age_min=age_min) for case in (near_hold, near_slow)]
        assert [v["verdict"] for v in got] == want, age_min
        for v in got:
            assert any("stale trigger applies" in r for r in v["reasons"]) == (age_min > 360)


def test_stale_trigger_goes_by_the_newest_readings_age():
    """With no reading in this window yet, the last one before the reset counts."""
    start = datetime.now(timezone.utc) - timedelta(minutes=20)
    weekly = {"tokens": 10, "max20x_limit_tokens": 1000, "pct_vs_max20x_limit": 1.0, "observed_pct": None,
              "window_start": start.isoformat(), "window_end": (start + timedelta(days=7)).isoformat()}
    real = ratelimits.age_hours
    try:
        for age, trigger in ((0.5, 0.50), (7.0, 0.20), (None, 0.20)):
            ratelimits.age_hours = lambda window, age=age: age
            assert agency.verdict(weekly=weekly, hw=IDLE)["weekly"]["trigger_p"] == trigger
    finally:
        ratelimits.age_hours = real


def test_quota_lines_for_the_dashboard():
    none = agency.quota_lines(None)
    assert none["hold_line"] is None and none["note"] is None
    weekly = {"tokens": 10, "max20x_limit_tokens": 100, "pct_vs_max20x_limit": 10.0, "observed_pct": 10.0,
              "observation_age_min": 600, "window_start": "2026-12-14T21:00:00+00:00",
              "window_end": "2026-12-21T21:00:00+00:00"}
    got = agency.quota_lines(weekly)
    assert got["hold_line"] >= 80 and got["slow_line"] >= 60 and "10h stale" in got["note"]


def test_checker_failure_is_go_and_alerts_once_per_streak():
    tmp = Path(tempfile.mkdtemp(dir=_TMP.name))
    (tmp / "curl").write_text(f"#!/bin/sh\necho x >> {tmp}/pushes\n")
    checker = tmp / "checker"
    for f in (tmp / "curl", checker):
        f.touch(); f.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "NTFY_TOPIC": "test",
           "CLAUDE_STATE_DIR": str(tmp / "state"), "AGENCY_CHECKER": str(checker), "AGENCY_TIMEOUT_S": "1"}

    def run(body):
        checker.write_text("#!/bin/sh\n" + body)
        return subprocess.run(["bash", str(ROOT / "claude/lib/agency-verdict.sh")], env=env,
                              capture_output=True, text=True, check=True).stdout.strip()

    pushes = lambda: (tmp / "pushes").read_text().count("x") if (tmp / "pushes").exists() else 0
    good = """echo '{"verdict": "hold", "weekly": {}}'"""
    assert run(good) == "hold" and pushes() == 0
    for bad in ("exit 1", "echo Traceback", "sleep 5", "echo '{}'"):
        assert run(bad) == "unknown" and pushes() == 1
    # A streak that outlives the day still sends nothing more.
    (tmp / "state/alert-agency-checker").write_text("2000-01-01")
    assert run("exit 1") == "unknown" and pushes() == 1
    assert run(good) == "hold"
    assert run("exit 1") == "unknown" and pushes() == 2   # a new streak
    # Another streak the same day stays quiet, but is not forgotten.
    assert run(good) == "hold"
    assert run("exit 1") == "unknown" and pushes() == 2
    (tmp / "state/alert-agency-checker").write_text("2000-01-01")
    assert run("exit 1") == "unknown" and pushes() == 3
    assert run("exit 1") == "unknown" and pushes() == 3


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"ok   {fn.__name__}")
    print(f"{len(fns)} passed")
