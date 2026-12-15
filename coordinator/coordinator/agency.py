"""Resource-aware agency verdict — how aggressively an autonomous loop
should spend *right now*.

Combines two signals:

1. **Weekly quota against two rising lines.** The quota resets, so unused
   tokens are wasted ("use it or lose it"). The % spent is compared with a
   hold line and a slow line that both rise to 100% twelve hours before
   the reset; from there only 100% itself holds.
2. **Live hardware headroom.** CPU / RAM / GPU utilization and free disk
   from the latest poller sample. Below ~50% utilization there is room to
   run more work concurrently.

Returns a GO / SLOW / HOLD verdict plus the numbers behind it, so skills
in `agency: max` repos (and `/headroom`) can decide whether to proceed
without a human gate. Pure read path — no writes.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Optional

from . import ccusage, ratelimits
from .readers import latest_hardware_sample

# A scheduled GPU job starting within this many minutes is "imminent": GPU
# work longer than that should wait or expect to share VRAM.
IMMINENT_MIN = 45.0

# A resource at/above this utilization is "busy" (user pref: be aggressive
# below ~50% utilization).
BUSY_PCT = 50.0
GPU_BUSY_PCT = 50.0
# Never run the tree dry — hold autonomous work if free disk drops below this.
MIN_DISK_FREE_GB = 25.0
# Weekly-quota lines: % of the weekly budget at the start of the window,
# rising linearly to 100% at LINES_TOP_DAY and flat from there to the reset
# on day 7. Over the hold line = hold, between = slow, under the slow line =
# go. So the last 12 hours have no pacing, but 100% still holds: unattended
# work must stop at the cap, not run on to paid usage credits.
HOLD_START = 80.0
SLOW_START = 60.0
LINES_TOP_DAY = 6.5
# A line counts as crossed when P(true % is over it) reaches this. 0.5 is
# the median estimate against the line, with no safety margin; lower is
# more cautious when the newest reading is old.
TRIGGER_P = 0.50
# The trigger for both lines while Anthropic's newest reading is older than
# ratelimits.STALE_AFTER_H, or there is none. The next fresh reading brings
# TRIGGER_P back.
STALE_TRIGGER_P = 0.20
# Spread (log scale) of the true weekly ceiling around our estimate of it:
# RMS of four out-of-sample errors, so itself known only to about 0.21-1.0.
CEILING_SIGMA = 0.35


def _pace(weekly: Optional[dict]) -> dict:
    """Reset-anchored pacing numbers from the weekly ccusage window."""
    out = {
        "pct": None, "used": None, "limit": None, "remaining": None,
        "hours_to_reset": None, "slack_frac": None,
        "hold_line": None, "slow_line": None, "trigger_p": None, "zone": None,
    }
    if not weekly or not weekly.get("max20x_limit_tokens"):
        return out
    limit = weekly["max20x_limit_tokens"]
    used = weekly.get("tokens", 0)
    out["limit"] = limit
    out["used"] = used
    # Prefer the producer's % (observed/blended when available); it and
    # used/limit agree by construction except for tiny early-window %.
    pct = weekly.get("pct_vs_max20x_limit")
    out["pct"] = pct if pct is not None else 100.0 * used / limit
    out["remaining"] = max(0, int(limit * (1 - out["pct"] / 100)))
    elapsed = 0.0  # window bounds unreadable: the week's strictest lines
    try:
        start = datetime.fromisoformat(weekly["window_start"])
        end = datetime.fromisoformat(weekly["window_end"])
        now = datetime.now(start.tzinfo)
        total = (end - start).total_seconds()
        out["hours_to_reset"] = max(0.0, (end - now).total_seconds() / 3600)
        if total > 0:
            elapsed = max(0.0, min(1.0, (now - start).total_seconds() / total))
            # Steady-spend target by now vs spent; >0 = behind pace.
            out["slack_frac"] = elapsed - out["pct"] / 100
    except (ValueError, KeyError, TypeError):
        pass
    out.update(_zone(out["pct"], weekly, elapsed))
    return out


def _p_over(line: float, observed: float, since: float) -> float:
    """P(true % > line), given Anthropic's last reading and our estimate of
    the % spent since it. Only `since` is uncertain: it was divided by an
    estimated ceiling, off by a lognormal factor. No reading this week:
    observed = 0 and everything is `since`."""
    if observed >= line:
        return 1.0
    if since <= 0:
        return 0.0
    z = math.log(since / (line - observed)) / CEILING_SIGMA
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _zone(pct: float, weekly: dict, elapsed: float) -> dict:
    """Which side of the two lines the week is on, `elapsed` (0..1) into it."""
    rise = min(1.0, elapsed * 7 / LINES_TOP_DAY)
    hold, slow = (a + (100.0 - a) * rise for a in (HOLD_START, SLOW_START))
    observed = weekly.get("observed_pct") or 0.0
    p_hold, p_slow = (_p_over(x, observed, pct - observed) for x in (hold, slow))
    trigger = STALE_TRIGGER_P if _reading(weekly)["reading_stale"] else TRIGGER_P
    zone = "hold" if p_hold >= trigger else "slow" if p_slow >= trigger else "go"
    return {"hold_line": hold, "slow_line": slow, "p_over_hold": round(p_hold, 3),
            "p_over_slow": round(p_slow, 3), "trigger_p": trigger, "zone": zone}


def _reading(weekly: Optional[dict]) -> dict:
    """How much of the weekly % is Anthropic's figure: its age, whether that
    is stale, and a note to show when it is. Stale selects STALE_TRIGGER_P."""
    out = {"reading_age_h": None, "reading_stale": None, "note": None}
    if not weekly:
        return out
    if weekly.get("observed_pct") is not None:
        age = (weekly.get("observation_age_min") or 0) / 60
        out.update(reading_age_h=age, reading_stale=age > ratelimits.STALE_AFTER_H)
        if out["reading_stale"]:
            out["note"] = f"estimate is {age:.0f}h stale"
        return out
    age = ratelimits.age_hours("seven_day")
    out.update(reading_age_h=age, reading_stale=age is None or age > ratelimits.STALE_AFTER_H)
    if not out["reading_stale"]:    # just after the weekly reset: the next one is due
        return out
    newest = "none on record" if age is None else f"newest is {age:.0f}h old"
    out["note"] = f"estimate has no Anthropic reading this week ({newest})"
    return out


def quota_lines(weekly: Optional[dict]) -> dict:
    """Today's lines and the staleness note, for the dashboard's quota card."""
    p = _pace(weekly)
    return {"hold_line": p["hold_line"], "slow_line": p["slow_line"],
            "zone": p["zone"], "note": _reading(weekly)["note"]}


def verdict(weekly: Optional[dict] = None, block: Optional[dict] = None,
            hw: Optional[dict] = None) -> dict:
    """Compute the agency verdict. Args can be injected to avoid re-running
    ccusage (e.g. /headroom passes the values it already fetched)."""
    if weekly is None:
        weekly = ccusage.weekly_anchored()
    if hw is None:
        hw = latest_hardware_sample() or {}

    p = _pace(weekly)
    reading = _reading(weekly)
    note = reading.pop("note")
    p.update(reading)
    reasons: list[str] = []
    if note:
        reasons.append(f"{note} — the weekly % is our guess from local spend; "
                       "check `systemctl --user status claude-usage-reading.timer`")

    # ---- token room ----
    if p["pct"] is None:
        token_room = "unknown"
        reasons.append("token usage unknown (ccusage unavailable) — pacing conservatively")
    else:
        token_room = {"hold": "blocked", "slow": "tight", "go": "ample"}[p["zone"]]
        lines = f"hold line {p['hold_line']:.0f}%, slow line {p['slow_line']:.0f}%"
        reasons.append({
            "hold": f"{p['pct']:.0f}% of weekly budget spent, over today's hold line ({lines})",
            "slow": f"{p['pct']:.0f}% of weekly budget spent, between today's lines ({lines})",
            "go": f"{p['pct']:.0f}% of weekly budget spent, under today's lines ({lines})",
        }[p["zone"]])
        if p["reading_stale"]:
            reasons.append(
                f"stale trigger applies: a line counts as crossed at a {p['trigger_p']:.0%} chance of being over it, "
                f"not {TRIGGER_P:.0%}, until a fresh reading arrives")

    # ---- hardware room ----
    cpu = hw.get("cpu_percent")
    ram = hw.get("ram_percent")
    gpu = hw.get("gpu_util_pct")
    disk_free = hw.get("disk_free_gb")
    gpu_free = gpu is None or gpu < GPU_BUSY_PCT
    busy = [n for n, v in (("CPU", cpu), ("RAM", ram), ("GPU", gpu))
            if v is not None and v >= BUSY_PCT]
    if disk_free is not None and disk_free < MIN_DISK_FREE_GB:
        hw_room = "blocked"
        reasons.append(f"only {disk_free:.0f}GB disk free (< {MIN_DISK_FREE_GB:.0f}GB) — hold")
    elif busy:
        hw_room = "busy"
        reasons.append(f"{', '.join(busy)} ≥ {BUSY_PCT:.0f}% utilized — share the box, go gently")
    else:
        hw_room = "free"
        reasons.append("CPU/RAM/GPU below 50% — resources idle")

    # ---- schedule awareness (advisory; never changes the verdict letter) ----
    schedule = _schedule_context(hw)
    if schedule.get("running"):
        names = ", ".join(r["unit"] for r in schedule["running"][:3])
        reasons.append(f"tracked job(s) running now: {names} — their footprint is already in the numbers above")
    nxt = schedule.get("next_gpu")
    if nxt and nxt["starts_in_min"] <= IMMINENT_MIN:
        reasons.append(
            f"{nxt['unit']} starts in ~{nxt['starts_in_min']:.0f} min (VRAM ~{nxt['vram_gb']:.1f} GB, "
            f"~{nxt['duration_min']:.0f} min) — keep new GPU work short or start after ~{nxt['ends_at_hm']} UTC"
        )
    elif nxt:
        reasons.append(f"GPU quiet until {nxt['starts_at_hm']} UTC ({nxt['starts_in_min'] / 60:.1f}h) — {nxt['unit']} next")

    # ---- combine ----
    if token_room == "blocked" or hw_room == "blocked":
        v, agg = "hold", "none"
    elif token_room == "ample" and hw_room == "free":
        v, agg = "go", "high"
    elif token_room == "tight" or hw_room == "busy":
        v, agg = "slow", "low"
    else:
        v, agg = "slow", "normal"

    # Advisory soft budget for this session: the room under the slow line.
    # None when unknown.
    suggested = None
    if p["remaining"] is not None:
        suggested = max(0, int((p["slow_line"] - p["pct"]) / 100 * p["limit"]))

    pieces = []
    if p["pct"] is not None:
        pieces.append(f"{p['pct']:.0f}% weekly used")
    if note:
        pieces.append(note)
    if p["hours_to_reset"] is not None:
        pieces.append(f"{p['hours_to_reset']:.0f}h to reset")
    pieces.append("resources idle" if hw_room == "free" else f"resources {hw_room}")
    headline = f"{v.upper()} ({agg}) — " + ", ".join(pieces)

    return {
        "verdict": v,
        "aggressiveness": agg,
        "headline": headline,
        "reasons": reasons,
        "weekly": p,
        "hardware": {
            "cpu_pct": cpu, "ram_pct": ram, "gpu_pct": gpu,
            "gpu_free": gpu_free, "disk_free_gb": disk_free,
            "gpu_free_until": (schedule.get("next_gpu") or {}).get("starts_at"),
        },
        "schedule": schedule,
        "suggested_session_tokens": suggested,
    }


def _schedule_context(hw: Optional[dict]) -> dict:
    """Running tracked jobs + the next scheduled GPU job, from the job
    ledger. Pure sqlite reads; empty dict if the ledger is unavailable."""
    try:
        from . import jobs
        now = jobs._now()
        wins = jobs.forecast(48, now=now)
    except Exception:
        return {}
    running = [{"unit": w.unit, "since": jobs._iso(w.start), "expected_end": jobs._iso(w.end),
                "vram_gb": w.footprint.vram_gb, "ram_gb": w.footprint.ram_gb}
               for w in wins if w.kind == "running"]
    gpu_wins = [w for w in wins if w.kind != "running" and "gpu" in w.footprint.klass and w.start > now]
    nxt = None
    if gpu_wins:
        w = min(gpu_wins, key=lambda w: w.start)
        nxt = {"unit": w.unit, "starts_at": jobs._iso(w.start), "starts_at_hm": w.start.strftime("%H:%M"),
               "ends_at": jobs._iso(w.end), "ends_at_hm": w.end.strftime("%H:%M"),
               "starts_in_min": (w.start - now).total_seconds() / 60,
               "duration_min": (w.end - w.start).total_seconds() / 60,
               "vram_gb": w.footprint.vram_gb, "ram_gb": w.footprint.ram_gb}
    return {"running": running, "next_gpu": nxt}
