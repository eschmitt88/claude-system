"""Tests for the price table, the quota estimators and the shadow log.

Run:  ~/claude-system/coordinator/.venv/bin/python scripts/tests/test_quota_model.py
Synthetic data in a temporary state directory; never calls claude.
"""
from __future__ import annotations

import json
import math
import os
import random
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["CLAUDE_STATE_DIR"] = _TMP.name
os.environ["CLAUDE_PROJECTS_DIR"] = _TMP.name
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator"))

from coordinator import quota_model, quota_shadow, ratelimits, transcripts, usage_reading  # noqa: E402
from coordinator.quota_model import Interval, KalmanEstimator  # noqa: E402


def _cost(model, **usage):
    u = transcripts.Usage()
    transcripts._record({"message": {"model": model, "usage": usage}}, u)
    return u.cost_usd, u.unpriced_tokens


def test_point_releases_have_their_own_price():
    reads = {"cache_read_input_tokens": 1_000_000}
    assert _cost("claude-fable-5-2", **reads) == (0.20, 0)
    assert _cost("claude-fable-5-1", **reads) == (0.25, 0)
    assert _cost("claude-fable-5", **reads) == (1.00, 0)
    assert _cost("claude-sonnet-5-5", **reads) == (0.10, 0)
    assert _cost("claude-opus-5-6", **reads) == (0.20, 0)
    assert _cost("claude-sonnet-5-6", **reads) == (0.10, 0)
    assert _cost("claude-sonnet-5", **reads) == (0.20, 0)
    assert _cost("claude-opus-4-1-20250805", output_tokens=1_000_000) == (75.0, 0)
    assert _cost("claude-opus-4-8", output_tokens=1_000_000) == (25.0, 0)


def test_haiku_is_priced_by_prompt_length():
    short, unpriced = _cost("claude-haiku-5-5", input_tokens=100_000)
    assert math.isclose(short, 0.01) and unpriced == 0
    long, _ = _cost("claude-haiku-5-5", input_tokens=1, cache_read_input_tokens=200_000)
    assert math.isclose(long, (1 * 0.5 + 200_000 * 0.05) / 1e6)


def _week(est, k, b, hours=168, spend=lambda h: 0.0, unseen=None, fresh=True):
    """Feed hourly whole-% readings (rounded up) from a known truth."""
    u = 0.0
    for h in range(hours):
        s = spend(h)
        u += k * s + (b if unseen is None else unseen(h))
        est.learn(Interval(1.0, s, math.ceil(u), fresh and h == 0))
    return u


def test_filter_separates_the_two_rates_when_spend_varies():
    est = KalmanEstimator()
    # Busy a third of the day, idle otherwise: the idle hours identify b.
    u = _week(est, k=0.06, b=0.2, hours=120, spend=lambda h: 12.0 if h % 24 < 8 else 0.0)
    assert abs(est.x[0] - u) < 1.0
    assert abs(est.x[1] - 0.06) < 0.02
    assert abs(est.x[2] - 0.2) < 0.1


def test_filter_admits_it_cannot_separate_them_when_spend_is_steady():
    varied, steady = KalmanEstimator(), KalmanEstimator()
    _week(varied, 0.06, 0.2, 72, spend=lambda h: 12.0 if h % 24 < 8 else 0.0)
    _week(steady, 0.06, 0.2, 72, spend=lambda h: 4.0)
    corr = lambda e: e.p[1][2] / math.sqrt(e.p[1][1] * e.p[2][2])
    assert corr(steady) < -0.6 and corr(steady) < corr(varied)
    assert steady.p[1][1] > varied.p[1][1]


def test_spread_widens_without_readings_and_probability_follows():
    est = KalmanEstimator()
    _week(est, 0.06, 0.2, 48, spend=lambda h: 3.0)
    sds = [est.predict(Interval(h, 3.0 * h, None, False))[1] for h in (1, 6, 24, 72)]
    assert sds == sorted(sds) and sds[0] < 1.0 < sds[2]
    mean = est.predict(Interval(24, 72.0, None, False))[0]
    iv = Interval(24, 72.0, None, False)
    assert est.prob_over(mean - 15, iv) > 0.5 > est.prob_over(mean + 15, iv) > 0


def test_weekly_reset_and_midweek_grant():
    est = KalmanEstimator()
    _week(est, 0.06, 0.2, 100, spend=lambda h: 3.0)
    k = est.x[1]
    assert est.predict(Interval(0.5, 0.0, None, True))[0] < 1.0    # state back to 0
    est.learn(Interval(1.0, 0.0, 2, False))                        # fell mid-week
    assert 1.0 <= est.x[0] <= 2.5 and abs(est.x[1] - k) < 1e-9     # rates kept


def test_whole_percent_readings_do_not_add_false_precision():
    est = KalmanEstimator()
    for h in range(30):
        est.learn(Interval(1.0, 0.0, 10, h == 0))
    assert 0.2 < math.sqrt(est.p[0][0]) < 0.6    # somewhere in 9..10.5, not "10.00"


def test_joined_gap_keeps_only_the_part_after_a_reset():
    iv = quota_model.joined([Interval(5, 50, 90, False), Interval(1, 2, 1, True), Interval(2, 3, 4, False)])
    assert iv == Interval(3, 5, 4, True)


def test_estimators_agree_on_the_interface():
    for cls in quota_model.ESTIMATORS.values():
        est = cls()
        assert math.isfinite(est.predict(Interval(1, 1, None, True))[0])
        est.learn(Interval(10, 100, 8, True))
        assert est.predict(Interval(0, 0, None, False))[0] >= 7.9


def _seed(t, resets_at, pct):
    quota_shadow._append({"t": t, "t0": resets_at - quota_shadow.WEEK_S, "fresh": True, "hours": 10.0,
                          "spend": 50.0, "spend_fable": 5.0, "pct": pct, "pct_fable": pct,
                          "resets_at": resets_at, "pred": {}, "backfill": True})


def test_shadow_logs_prediction_before_reading():
    quota_shadow.SHADOW_LOG.unlink(missing_ok=True)
    now = 1_800_000_000
    reset = now + 3 * 86400
    assert quota_shadow.before(now) is None             # not seeded: stays out of the way
    _seed(now - 3600, reset, 10)
    real, quota_shadow._spent = quota_shadow._spent, lambda t0, t1: (8.0, 0.0)
    try:
        row = quota_shadow.before(now)
        assert row["hours"] == 1.0 and row["spend"] == 8.0 and not row["fresh"]
        assert {"fixed", "slope", "ratio", "regression", "kalman", "kalman_sd", "fable"} <= set(row["pred"])
        quota_shadow.after(row, 11, reset, {"Fable": 12})
        later = quota_shadow.before(reset + 1800)       # across the weekly reset
        assert later["fresh"] and later["hours"] == 0.5 and later["pred"]["kalman"] < 3
    finally:
        quota_shadow._spent = real
    logged = [r for r in quota_shadow.rows() if not r.get("backfill")]
    assert len(logged) == 1 and logged[0]["pct"] == 11 and logged[0]["pct_fable"] == 12
    assert "1 shadow readings" in quota_shadow.score()
    assert oct(quota_shadow.SHADOW_LOG.stat().st_mode & 0o777) == "0o600"


def test_backfill_uses_the_kept_total_only_for_a_windows_sole_reading():
    for f in (quota_shadow.SHADOW_LOG, ratelimits.LOG_FILE, ratelimits.STATE_FILE):
        f.unlink(missing_ok=True)
    w1 = 1_790_000_400
    w2 = w1 + quota_shadow.WEEK_S
    for reset, t, pct in ((w1, w1 - 9000, 62), (w2, w1 + 80000, 12), (w2, w1 + 500000, 56)):
        ratelimits.record("seven_day", pct, reset, t, "usage")
    kept = {"seven_day": {str(w1): {"cost_usd": 1000.0}, str(w2): {"cost_usd": 700.0}}}
    saved = quota_shadow._spent, quota_shadow.calibrate.load
    quota_shadow._spent, quota_shadow.calibrate.load = (lambda t0, t1: (60.0, 0.0)), (lambda: kept)
    try:
        assert quota_shadow.backfill() == 0
    finally:
        quota_shadow._spent, quota_shadow.calibrate.load = saved
    assert [r["spend"] for r in quota_shadow.rows()] == [1000.0, 60.0, 60.0]


def test_shadow_failure_never_costs_the_reading():
    for f in (ratelimits.STATE_FILE, ratelimits.LOG_FILE):
        f.unlink(missing_ok=True)

    def boom(*a):
        raise RuntimeError("broken model")
    report = {"usage_report": {"rate_limits": {"limits": [
        {"kind": "weekly_all", "percent": 13, "resets_at": "2026-12-21T21:00:00+00:00"}]}}}
    saved = usage_reading.fetch, quota_shadow.before
    usage_reading.fetch, quota_shadow.before = (lambda: json.dumps(report)), boom
    try:
        assert usage_reading.read() == 0
    finally:
        usage_reading.fetch, quota_shadow.before = saved
    assert ratelimits.latest("seven_day")["used_pct"] == 13


def test_filter_band_is_honest_on_its_own_kind_of_data():
    """Lumpy unseen spend, whole-% readings: 80% bands should hold roughly 80%."""
    rng, inside, n = random.Random(1), 0, 0
    for _ in range(20):
        est, u = KalmanEstimator(), 0.0
        for h in range(96):
            s = rng.choice((0, 0, 5, 20))
            u += 0.07 * s * rng.uniform(0.7, 1.3) + (rng.random() < 0.2) * rng.uniform(0, 2)
            iv = Interval(1.0, s, math.ceil(u), h == 0)
            if h > 24:
                mean, sd = est.predict(iv)
                inside, n = inside + (abs(iv.pct - mean) <= 1.282 * sd), n + 1
            est.learn(iv)
    assert 0.70 < inside / n < 0.97, inside / n


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"ok   {fn.__name__}")
    print(f"{len(fns)} passed")
