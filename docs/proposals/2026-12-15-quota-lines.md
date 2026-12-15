---
kind: proposal
slug: quota-lines
date: "2026-12-15"
status: proposed
builds_on: 0003-scheduled-quota-readings
---

# Weekly-quota lines that rise to the reset

**Status: draft for Eric. Nothing here is applied; today's 75/90 rule is
still live.** The change is ready as a patch (see "Applying it").

## The rule

Let t be days since the weekly reset (0 to 7), and y the % of the weekly
budget spent.

| | at t = 0 | at t = 7 | formula |
|---|---|---|---|
| hold line | 80% | 100% | 80 + 20·t/7 |
| slow line | 60% | 100% | 60 + 40·t/7 |

- Over the hold line: hold. Between the lines: slow. Under the slow line: go.
- A line counts as crossed when the probability that true spend is over it
  reaches **50%** (`TRIGGER_P`, one number to tune).
- **In the last 12 hours the weekly quota restricts nothing.**
- Spending most of the budget early in the week is fine by design.

**Assumption to correct if wrong:** the 12-hour lift covers the weekly-quota
lines only. The low-disk hold and the busy-hardware slow stay as they are.

## How the uncertainty is modelled

True % = Anthropic's last reading + (our spend estimate since it ÷ an
uncertain ceiling). Only the second part is uncertain, so the spread is near
zero just after a reading, grows with spend since then, and is widest when
the week has no reading.

The ceiling's spread is 0.31 on a log scale, about ±30%. It comes from **four
points**, one per weekly window, comparing the ceiling we would have assumed
with the one Anthropic's figure implied. With four points the 95% range for
that spread is 0.19 to 0.89, and the points shifted together over time, so
they are not independent draws. Treat any probability from it as rough.

**At 50% this is simply the best estimate against the lines. It adds no
safety margin.** With a fresh reading that is harmless. With a stale or
missing one, the estimate is as likely to be low as high, and the rule does
not get more careful.

## Back-test

### At the real readings

"Our estimate" is what we would have said just before the reading arrived.

| When (UTC) | Day | Anthropic | Our estimate | Hold / slow line | Today's rule | Proposed |
|---|---|---|---|---|---|---|
| 11-10 18:54 | 0.9 | 11% | 12.4% | 83 / 65 | go | go |
| 11-15 21:31 | 6.0 | 56% | 59.5% | 97 / 94 | go | go |
| 11-20 04:32 | 3.3 | 5% | 6.8% | 89 / 79 | go | go |
| 12-12 01:12 | 4.2 | 27% | 17.9% | 92 / 84 | go | go |
| 12-15 14:14 | 0.7 | 13% | 9.1% | 82 / 64 | go | go |

Every reading was far below every line, so none separates the rules.

### The one week that does: 2–9 November

Nearly all of that week's spend came in its first two days. There was no
reading, so these are our estimates at the time:

| Day | Estimate | Hold / slow line | Today's rule | Proposed |
|---|---|---|---|---|
| 1.0 | 44% | 83 / 66 | go | go |
| 1.5 | 70% | 84 / 69 | go | slow |
| 2.0 | 85% | 86 / 71 | slow | slow |
| 3.0 | 87% | 89 / 77 | slow | slow |
| 4.0 | 88% | 91 / 83 | slow | slow |
| 5.0 | 88% | 94 / 89 | slow | go |
| 6.0 | 88% | 97 / 94 | slow | go |

Over the week, today's rule gives 38 h go and 130 h slow. The proposed rule
gives 86 h go, 78 h slow and 4 h hold. It slows sooner in the burst and lets
go two days before the end, while today's rule stays slow to the reset. In
the other weeks since 10-26 both say go throughout.

### Trigger level, and why the hourly reading matters more

Stress test: the same November spend, against the smaller ceiling that
December's readings imply, while we still believed the old one. The table
shows the **true** % when the rule first holds:

| Rule | No readings | Hourly readings |
|---|---|---|
| Today's (90% fixed) | never holds | 90% |
| Trigger 5% | 71% | 83% |
| Trigger 20% | 92% | 84% |
| **Trigger 50% (proposed)** | **120%, already out** | **84%** |
| Trigger 95% | never holds | 84% |

With hourly readings, now running, the trigger level moves the result by a
point. It matters only when readings stop. Without readings, 95% would wait
until our estimate reached about 1.7 times the line. The cautious levels
would have held for about 125 hours of the November week, and no limit was
hit that week.

The costs are not symmetric. Running out stops interactive work until the
reset, or moves it onto paid usage credits. An early hold only delays
unattended jobs and may leave quota unused.

**Option to accept or reject:** keep 50%, but use 20% while the newest
reading is over 6 hours old. That covers the one case where 50% is risky.
It is not in the patch.

## If most of the budget goes early

Say spend reaches the hold line on day 0, at 80%.

- The hold line then releases 20/7 = **2.9% of the budget per day**; the slow
  line rises 5.7% per day.
- The reserve above the hold line is 20% on day 0, 10% at mid-week and 1.4%
  when the last 12 hours begin.
- Hold stops only jobs that check the verdict; interactive sessions keep
  running and draw on the same pool. Since mid-November, sessions started
  from the projects root, the closest proxy for interactive use, averaged
  about 2% of the budget per day. That fits, and leaves jobs about 1% a day.
- A heavy interactive day does not fit: one busy hour has used up to 10%.

## The last 12 hours

- **The 5-hour limit.** This account currently reports none: the last 5-hour
  reading is from 10-25, and `/usage` lists only weekly limits. Press reports
  say Anthropic dropped it for verified top-tier accounts around 10-30; I
  could not confirm that on an official page. So nothing but the weekly limit
  itself would throttle the last 12 hours. If the 5-hour limit returns, it
  would cap each window, and unattended jobs could use up a window Eric
  wanted. The verdict does not look at it, today or in the patch.
- **Paid usage credits.** They are switched on for this account. With the
  lines lifted, jobs that run past 100% could spend real money instead of
  stopping. Either switch credits off, or still hold at 100% in the last 12
  hours. The patch does neither, because the instruction was to lift the
  restriction entirely.
- **The Fable weekly limit** is separate. It is now logged but not used here;
  it could run out first.

## When the checker itself breaks

Today a crashed checker becomes `unknown` and jobs carry on, silently. The
2026-12-14 audit suggested treating that as hold. **Eric decided otherwise,
deliberately: a faulty checker must not block his work, so a crash stays a
go.** What changes is that it gets loud:

- One helper, `claude/lib/agency-verdict.sh`, runs the checker for the
  nightly curate sweep, the Dota check-in, math-daily and `/digest`.
- On a crash, a hang (2 minutes) or an answer without a verdict, it returns
  `unknown` and sends one alert through the existing `claude_alert` path.
- One alert per failure streak, shared by all callers, reset by the next good
  answer. A failed push is not retried.

`/digest` had the same gap: its instructions said only what to do on `hold`.
The other skills that follow `agency.md` get the fix with it.

## Applying it

```sh
cd ~/claude-system
git apply --index docs/proposals/2026-12-15-quota-lines.patch
for t in agency_policy usage_reading jobs; do coordinator/.venv/bin/python scripts/tests/test_$t.py; done
docs/proposals/2026-12-15-quota-lines-callers.sh --apply \
  ~/.claude/schedule/research-curate-sweep.sh \
  /mnt/projects/math-daily/tools/daily.sh \
  "$DOTA_OPS_REPO/tools/ops-checkin/checkin.sh"   # the private Dota repo; set the path first
systemctl --user restart claude-dashboard.service
```

Then commit the three repos by path. Without `--apply` the last script only
shows its diffs. The lines, trigger, spread and 12 hours are constants at
the top of `coordinator/coordinator/agency.py`.

## For Eric to decide

1. Apply the lines, trigger and 12-hour lift as drafted?
2. Does the 12-hour lift leave the disk and hardware rules alone, as assumed?
3. In those 12 hours, stop at 100%, or let paid credits cover the rest?
4. Use a 20% trigger while readings are stale, or 50% always?
