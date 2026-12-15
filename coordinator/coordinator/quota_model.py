"""Estimators of Anthropic's weekly used-%, for the shadow comparison.

Each one sees the same history, an `Interval` per reading: the hours and
the server-priced spend since the previous reading (or since the weekly
reset, when the % is known to be 0), and the % then reported. Each answers
predict(interval) -> (mean, sd or None) before it is told the answer with
learn(interval). Nothing here feeds the live verdict; quota_shadow.py runs
them side by side. Write-up: docs/evaluations/2026-12-15-quota-estimator.md

The candidate is KalmanEstimator. Hidden state:
    U  true used-%                         (0 at the reset)
    k  %-points per server-priced dollar   (the inverse ceiling; drifts)
    b  %-points per hour from spend this server cannot see (drifts, >= 0)
Between readings U grows by k*spend + b*hours. "Unseen" means the laptop,
phone and Claude apps, and also anything here that leaves no transcript.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

# What a printed "16%" says about the true value. The same moment read 16
# through /usage and 0.15 through the stream event (twice on 2026-12-15),
# so the rounding direction is unclear: allow for round-up and nearest.
READ_LO, READ_HI = -1.0, 0.5
_READ_MID = (READ_LO + READ_HI) / 2

# Starting guess for k: the static ceiling, held loosely.
K0 = 100 / 1276.0


@dataclass
class Interval:
    hours: float
    spend: float              # server-priced $ in the interval
    pct: Optional[float]      # the reading that ended it
    fresh: bool               # starts at a weekly reset, not at a reading


def _phi(z: float) -> float:
    return math.exp(-z * z / 2) / math.sqrt(2 * math.pi)


def _cdf(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


class _Last:
    """Shared bookkeeping: the last printed %, 0 after a reset."""
    last = 0.0

    def base(self, iv: Interval) -> float:
        return 0.0 if iv.fresh else self.last


class FixedCeiling(_Last):
    """Today's estimator: last reading + spend / ceiling, where the ceiling
    is the median of the last 3 finished windows (readings of 20%+)."""

    def __init__(self, k0: float = K0):
        self.k0, self.done, self.cur = k0, [], None
        self.spend = 0.0

    def predict(self, iv):
        done = sorted((self.done + [self.cur] if iv.fresh and self.cur else self.done)[-3:])
        n = len(done)
        k = 1 / ((done[(n - 1) // 2] + done[n // 2]) / 2) if n else self.k0
        return self.base(iv) + k * iv.spend, None

    def learn(self, iv):
        if iv.fresh:
            if self.cur:
                self.done.append(self.cur)
            self.cur, self.spend = None, 0.0
        self.spend += iv.spend
        if iv.pct >= 20 and self.spend > 0:
            self.cur = self.spend / iv.pct
        self.last = iv.pct


class Slope(_Last):
    """Last reading + the average slope over about the last 24 h."""

    def __init__(self, hours: float = 24.0):
        self.window, self.past = hours, []

    def predict(self, iv):
        h = d = 0.0
        for hours, rise in reversed(self.past):
            h, d = h + hours, d + rise
            if h >= self.window:
                break
        return self.base(iv) + (d / h if h else 0.0) * iv.hours, None

    def learn(self, iv):
        self.past = (self.past + [(iv.hours, iv.pct - self.base(iv))])[-200:]
        self.last = iv.pct


class Ratio(_Last):
    """Last reading + spend * (exponentially weighted %-per-dollar)."""

    def __init__(self, k0: float = K0, half_life_h: float = 72.0, prior_spend: float = 50.0):
        self.hl, self.d, self.s = half_life_h, k0 * prior_spend, prior_spend

    def predict(self, iv):
        return self.base(iv) + self.d / self.s * iv.spend, None

    def learn(self, iv):
        w = 0.5 ** (iv.hours / self.hl)
        self.d = w * self.d + max(0.0, iv.pct - self.base(iv))
        self.s = w * self.s + iv.spend
        self.last = iv.pct


class Regression(_Last):
    """Last reading + k*spend + b*hours; k and b by ridge least squares with
    exponential forgetting. The filter without its uncertainty."""

    def __init__(self, k0: float = K0, b0: float = 0.1, half_life_h: float = 168.0):
        self.hl = half_life_h
        # Prior as pseudo-observations: precision 1/sd^2 around (k0, b0).
        self.prior = (1 / 0.04 ** 2, 1 / 0.15 ** 2, k0, b0)
        self.a = [0.0, 0.0, 0.0, 0.0, 0.0]   # ss, sh, hh, sd, hd

    def _fit(self):
        pk, pb, k0, b0 = self.prior
        ss, sh, hh, sd, hd = self.a
        ss, hh, sd, hd = ss + pk, hh + pb, sd + pk * k0, hd + pb * b0
        det = ss * hh - sh * sh
        k, b = (sd * hh - hd * sh) / det, (hd * ss - sd * sh) / det
        if b < 0:
            k, b = sd / ss, 0.0
        elif k < 0:
            k, b = 0.0, hd / hh
        return k, b

    def predict(self, iv):
        k, b = self._fit()
        return self.base(iv) + k * iv.spend + b * iv.hours, None

    def learn(self, iv):
        w = 0.5 ** (iv.hours / self.hl)
        v = 1 / (0.4 + 0.1 * iv.hours)      # rounding, then burstiness
        y, s, h = iv.pct - self.base(iv), iv.spend, iv.hours
        self.a = [w * a + v * x for a, x in zip(self.a, (s * s, s * h, h * h, s * y, h * y))]
        self.last = iv.pct


class KalmanEstimator:
    """The state-space model above. The reading is an interval, so the
    update conditions the predicted U on lying inside it (first two moments
    of the truncated normal) and carries the correction to k and b."""

    # Set by judgement before scoring, not tuned: there are too few readings
    # to tune on. Per square-root day: k drifts 5%, b drifts 0.1 %/h.
    K_DRIFT, B_DRIFT = 0.05, 0.10
    MIX = 0.25      # k varies this much (relative) with the model mix
    BURST = 0.10    # unseen spend is lumpy: %^2 of variance per hour

    def __init__(self, k0: float = K0, k_sd: float = 0.04, b0: float = 0.1, b_sd: float = 0.15):
        self.x = [0.0, k0, b0]
        self.p = [[0.0, 0.0, 0.0], [0.0, k_sd ** 2, 0.0], [0.0, 0.0, b_sd ** 2]]

    def _ahead(self, iv):
        (u, k, b), p, s, h = self.x, [r[:] for r in self.p], iv.spend, iv.hours
        if iv.fresh:
            u = 0.0
            p[0] = [0.0, 0.0, 0.0]
            p[1][0] = p[2][0] = 0.0
        # F = [[1, s, h], [0, 1, 0], [0, 0, 1]]
        row = [p[0][j] + s * p[1][j] + h * p[2][j] for j in range(3)]
        var = row[0] + s * row[1] + h * row[2]
        qb = self.B_DRIFT ** 2 / 24
        var += (self.MIX * k * s) ** 2 + self.BURST * h + qb * h ** 3 / 3
        p[0] = [var, row[1], row[2] + qb * h * h / 2]
        p[1][0], p[2][0] = p[0][1], p[0][2]
        p[1][1] += (self.K_DRIFT * k) ** 2 * h / 24
        p[2][2] += qb * h
        return [u + k * s + b * h, k, b], p

    def predict(self, iv):
        """Of the printed %: the model's U shifted by the mean rounding."""
        x, p = self._ahead(iv)
        return x[0] - _READ_MID, math.sqrt(p[0][0] + (READ_HI - READ_LO) ** 2 / 12)

    def prob_over(self, line: float, iv: Interval) -> float:
        """P(true used-% > line) at the end of `iv`, with no new reading."""
        x, p = self._ahead(iv)
        sd = math.sqrt(p[0][0])
        return 1 - _cdf((line - x[0]) / sd) if sd > 0 else float(x[0] > line)

    def learn(self, iv):
        x, p = self._ahead(iv)
        s2 = p[0][0] + 0.01
        sd = math.sqrt(s2)
        if not iv.fresh and x[0] - iv.pct > max(5.0, 4 * sd):
            # Far below the prediction: quota was reset or granted mid-week.
            self.x = [iv.pct + _READ_MID, x[1], x[2]]
            self.p = [[0.2, 0.0, 0.0], [0.0, p[1][1], 0.0], [0.0, 0.0, p[2][2]]]
            return
        a, b = (iv.pct + READ_LO - x[0]) / sd, (iv.pct + READ_HI - x[0]) / sd
        mass = _cdf(b) - _cdf(a)
        if mass > 1e-6:
            m = (_phi(a) - _phi(b)) / mass
            mean, var = x[0] + sd * m, s2 * (1 + (a * _phi(a) - b * _phi(b)) / mass - m * m)
        else:                                # a surprise: plain Gaussian update
            r = (READ_HI - READ_LO) ** 2 / 12
            mean = x[0] + s2 / (s2 + r) * (iv.pct + _READ_MID - x[0])
            var = s2 * r / (s2 + r)
        g = [p[i][0] / s2 for i in range(3)]
        self.x = [x[i] + g[i] * (mean - x[0]) for i in range(3)]
        self.p = [[p[i][j] - g[i] * g[j] * (s2 - var) for j in range(3)] for i in range(3)]
        self.x[1], self.x[2] = max(self.x[1], 0.005), max(self.x[2], 0.0)


ESTIMATORS = {
    "fixed": FixedCeiling,
    "slope": Slope,
    "ratio": Ratio,
    "regression": Regression,
    "kalman": KalmanEstimator,
}


def joined(intervals: list[Interval]) -> Interval:
    """Consecutive intervals as one gap with no readings in between. Only
    the part since the last reset counts once a reset falls inside."""
    for i in range(len(intervals) - 1, -1, -1):
        if intervals[i].fresh:
            intervals = intervals[i:]
            break
    return Interval(sum(i.hours for i in intervals), sum(i.spend for i in intervals),
                    intervals[-1].pct, intervals[0].fresh)
