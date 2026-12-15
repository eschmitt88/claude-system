"""Shadow run of the quota estimators (quota_model.py) on the hourly timer.

Just before each reading, usage_reading.py calls before(): every estimator,
plus the live one, predicts the % about to be reported. after() appends
prediction and answer to SHADOW_LOG. Nothing reads that log except
score(); the live verdict does not use any of this.

There is no saved model state: each run replays the log, so a changed
estimator can be re-scored on the whole history. Predictions already in the
log stay as they were made.

  claude-coordinator-shadow score      the comparison so far
  claude-coordinator-shadow backfill   seed an empty log from old readings
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from datetime import datetime, timezone
from typing import Optional

from . import calibrate, ccusage, quota_model, ratelimits, transcripts
from .quota_model import Interval

SHADOW_LOG = ratelimits.STATE_DIR / "quota-shadow.ndjson"   # holds $: never in git
WEEK_S = 7 * 86400
HORIZONS_H = (6, 24, 72)


def rows() -> list[dict]:
    try:
        lines = SHADOW_LOG.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("pct") is not None:
            out.append(r)
    return out


def _append(row: dict) -> None:
    with open(SHADOW_LOG, "a", opener=lambda p, f: os.open(p, f, 0o600)) as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def _interval(row: dict) -> Interval:
    return Interval(row["hours"], row["spend"], row.get("pct"), row["fresh"])


def _fable_interval(row: dict) -> Interval:
    return Interval(row["hours"], row["spend_fable"], row.get("pct_fable"), row["fresh"])


def _trained(history: list[dict]) -> tuple[dict, quota_model.KalmanEstimator]:
    """Every estimator after the history, and a separate filter for Fable's
    own weekly limit (it has its own %, and only Fable spend moves it)."""
    ests = {n: cls() for n, cls in quota_model.ESTIMATORS.items()}
    fable = quota_model.KalmanEstimator(k0=0.1, k_sd=0.1)
    for r in history:
        for e in ests.values():
            e.learn(_interval(r))
        if r.get("pct_fable") is not None:
            fable.learn(_fable_interval(r))
    return ests, fable


def _spent(t0: float, t1: float) -> tuple[float, float]:
    _, recs = transcripts.scan(datetime.fromtimestamp(t0, timezone.utc),
                               datetime.fromtimestamp(t1, timezone.utc))
    return (sum(r.cost_usd for r in recs),
            sum(r.cost_usd for r in recs if "fable" in r.model or "mythos" in r.model))


def _since(prev: dict, now: float) -> dict:
    """The interval from the previous reading, or the last reset, to now."""
    t0, fresh = prev["t"], False
    reset = prev["resets_at"]
    while reset <= now:
        t0, fresh, reset = reset, True, reset + WEEK_S
    spend, fable = _spent(t0, now)
    return {"t": int(now), "t0": int(t0), "fresh": fresh, "hours": (now - t0) / 3600,
            "spend": round(spend, 4), "spend_fable": round(fable, 4)}


def _predictions(history: list[dict], row: dict) -> dict:
    ests, fable = _trained(history)
    iv = _interval(row)
    pred = {}
    for name, e in ests.items():
        mean, sd = e.predict(iv)
        pred[name] = round(mean, 3)
        if sd is not None:
            pred[name + "_sd"] = round(sd, 3)
    if any(r.get("pct_fable") is not None for r in history):
        mean, sd = fable.predict(_fable_interval(row))
        pred.update(fable=round(mean, 3), fable_sd=round(sd, 3))
    return pred


def before(now: Optional[float] = None) -> Optional[dict]:
    """Predict the reading about to be taken. None until the log is seeded."""
    history = rows()
    if not history:
        return None
    row = _since(history[-1], now or time.time())
    row["pred"] = _predictions(history, row)
    live = ccusage._observed("seven_day")
    if live is not None:
        row["pred"]["live"] = round(live["pct"], 3)
    return row


def after(row: dict, pct: float, resets_at: int, scoped: dict) -> None:
    """Log the answer next to the predictions."""
    row.update(pct=pct, resets_at=resets_at, pct_fable=scoped.get("Fable"))
    _append(row)


def backfill() -> int:
    """Seed an empty log from ratelimits.LOG_FILE. Predictions here are made
    by today's code in time order, not logged at the time, so score() keeps
    them apart. Readings under 5 minutes apart are merged."""
    if rows():
        print(f"{SHADOW_LOG} already has rows; nothing done")
        return 1
    readings = [r for r in ratelimits.observations() if r["window"] == "seven_day"]
    merged = [r for r, nxt in zip(readings, readings[1:] + [None])
              if nxt is None or nxt["resets_at"] != r["resets_at"]
              or nxt["observed_at"] - r["observed_at"] >= 300]
    cal = calibrate.load()["seven_day"]
    out: list[dict] = []
    for i, r in enumerate(merged):
        start = r["resets_at"] - WEEK_S
        fresh = not out or out[-1]["resets_at"] != r["resets_at"]
        t0 = start if fresh else out[-1]["t"]
        spend, fable = _spent(t0, r["observed_at"])
        # Transcripts are deleted with age; calibrate.py kept the window's
        # total up to its last reading, so it fits only a window's sole one.
        sole = fresh and (i + 1 == len(merged) or merged[i + 1]["resets_at"] != r["resets_at"])
        kept = (cal.get(str(r["resets_at"])) or {}).get("cost_usd") or 0
        if sole and spend < 0.5 * kept:
            spend = kept
        row = {"t": r["observed_at"], "t0": t0, "fresh": fresh, "hours": (r["observed_at"] - t0) / 3600,
               "spend": round(spend, 4), "spend_fable": round(fable, 4), "backfill": True}
        row["pred"] = _predictions(out, row)
        row.update(pct=r["used_pct"], resets_at=r["resets_at"], pct_fable=(r.get("scoped") or {}).get("Fable"))
        out.append(row)
    for row in out:
        _append(row)
    print(f"{len(out)} rows written to {SHADOW_LOG}")
    return 0


def _summary(errors: list[float]) -> str:
    n = len(errors)
    mae = sum(map(abs, errors)) / n
    return f"n={n:<4} mean abs err {mae:5.2f}  rmse {math.sqrt(sum(e * e for e in errors) / n):5.2f}  bias {sum(errors) / n:+5.2f}"


def one_step(history: list[dict]) -> dict[str, list[float]]:
    """{estimator: [prediction - reading]} from the logged predictions."""
    out: dict[str, list[float]] = {}
    for r in history:
        for name, p in r["pred"].items():
            if name.endswith("_sd") or name == "fable":
                continue
            out.setdefault(name, []).append(p - r["pct"])
    return out


def ahead(history: list[dict], hours: float) -> tuple[dict[str, list[float]], list[float]]:
    """Errors if readings had stopped for about `hours` after each row,
    server spend still known: estimators frozen there, scored on the first
    later reading at least that far on (and at most half as far again).
    Also the filter's standardised errors. Starting points overlap."""
    errs: dict[str, list[float]] = {n: [] for n in quota_model.ESTIMATORS}
    zs: list[float] = []
    ivs = [_interval(r) for r in history]
    ests = {n: cls() for n, cls in quota_model.ESTIMATORS.items()}
    for i in range(len(history) - 1):
        for e in ests.values():
            e.learn(ivs[i])
        for j in range(i + 1, len(history)):
            gap = (history[j]["t"] - history[i]["t"]) / 3600
            if gap < hours:
                continue
            if gap <= 1.5 * hours:
                iv = quota_model.joined(ivs[i + 1:j + 1])
                for n, e in ests.items():
                    mean, sd = e.predict(iv)
                    errs[n].append(mean - iv.pct)
                    if sd is not None:
                        zs.append((iv.pct - mean) / sd)
            break
    return errs, zs


def _coverage(zs: list[float]) -> str:
    parts = [f"{want}%: {100 * sum(abs(z) <= lim for z in zs) / len(zs):.0f}%"
             for want, lim in ((50, 0.674), (80, 1.282), (95, 1.960))]
    return f"filter spread, share of readings inside its band ({', '.join(parts)}; n={len(zs)})"


def score() -> str:
    history = rows()
    logged = [r for r in history if not r.get("backfill")]
    old = [r for r in history if r.get("backfill")]
    out = [f"{len(logged)} shadow readings, {len(old)} backfilled"]
    for title, part in (("one step ahead, logged before the reading", logged),
                        ("backfilled, in time order (gaps of 0.5 h to 6 days)", old)):
        if not part:
            continue
        out.append(f"\n{title}")
        for n, e in sorted(one_step(part).items(), key=lambda kv: sum(map(abs, kv[1])) / len(kv[1])):
            out.append(f"  {n:<11}{_summary(e)}")
        zs = [(r["pct"] - r["pred"]["kalman"]) / r["pred"]["kalman_sd"] for r in part if "kalman" in r["pred"]]
        if zs:
            out.append("  " + _coverage(zs))
    for h in HORIZONS_H:
        errs, zs = ahead(history, h)
        if not zs:
            out.append(f"\nif readings stopped for {h} h: no data yet")
            continue
        out.append(f"\nif readings stopped for {h} h (overlapping starts)")
        for n, e in sorted(errs.items(), key=lambda kv: sum(map(abs, kv[1]))):
            out.append(f"  {n:<11}{_summary(e)}")
        out.append("  " + _coverage(zs))
    if history:
        ests, _ = _trained(history)
        k = ests["kalman"]
        sd = [math.sqrt(k.p[i][i]) for i in range(3)]
        out.append(f"\nfilter now: {k.x[0]:.1f}% used (sd {sd[0]:.1f}); unseen spend {24 * k.x[2]:.1f} %/day "
                   f"(sd {24 * sd[2]:.1f}); ceiling ${100 / k.x[1]:,.0f} of server spend (k sd {100 * sd[1] / k.x[1]:.0f}%)")
        if sd[1] and sd[2]:
            out.append(f"correlation between the two rates: {k.p[1][2] / sd[1] / sd[2]:+.2f} (near -1 = cannot be told apart)")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="Shadow comparison of quota estimators.")
    ap.add_argument("command", choices=["score", "backfill"], nargs="?", default="score")
    if ap.parse_args().command == "backfill":
        return backfill()
    print(score())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
