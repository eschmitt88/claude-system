---
kind: proposal
slug: quota-lines
date: "2026-12-15"
status: accepted
applied: "2026-12-15"
builds_on: 0003-scheduled-quota-readings
revised: "2026-12-15"
---

# Weekly-quota lines that rise to day 6.5

**Status: accepted by Eric and applied on 2026-12-15.** Where the text says
"today's rule", it means the fixed 75/90 rule this replaced. The
stale-reading fallback was accepted and switched on the same day. This version reaches 100% at day 6.5 and always holds at 100%. The first
version lifted the quota entirely in the last 12 hours. The back-test
uses corrected prices (see [the estimator
evaluation](../evaluations/2026-12-15-quota-estimator.md)).

## Intent

**Slow does the pacing; hold should be rare.** In Eric's words: "generally, we
don't wanna hit a hold ... hopefully the slow is effective enough". Frequent
holds would mean the slow line, or what jobs do when told to go slow, needs
changing.

To check that later, each hourly run of `claude-usage-reading.timer` logs the
time, verdict, quota zone, estimated %, both lines and server spend to
`~/.claude/state/agency-verdicts.ndjson`. No analysis exists yet.

## The rule

Let t be days since the weekly reset, and y the % of the weekly budget spent.

| | t = 0 | t = 3.25 | t = 6.5 to 7 | formula |
|---|---|---|---|---|
| hold line | 80% | 90% | 100% | 80 + 20·min(1, t/6.5) |
| slow line | 60% | 80% | 100% | 60 + 40·min(1, t/6.5) |

- At or over the hold line: hold. Between the lines: slow. Under the slow
  line: go.
- **In the last 12 hours there is no pacing, but 100% still holds**, so no new
  unattended job starts on paid usage credits.
- A line counts as crossed when the probability that true spend is over it
  reaches **50%** (`TRIGGER_P`, one number to tune), or **20%** while the
  newest Anthropic reading is over 6 hours old (`STALE_TRIGGER_P`).
- The low-disk hold and the busy-hardware slow are unchanged.
- Spending most of the budget early in the week is fine by design.

**Running jobs are never interrupted by this rule.** Hold only stops new
unattended work: jobs check the verdict when they start, and some again before
their next unit of work. A job already running can carry past 100% onto paid
usage credits. **That is Eric's deliberate choice (2026-12-15): credits stay
on**, because "we don't wanna stop jobs ... we don't wanna interrupt stuff".

## How the uncertainty is modelled

True % = Anthropic's last reading + (our spend estimate since it ÷ an
uncertain ceiling). Only the second part is uncertain, so the spread is near
zero just after a reading and widest when the week has no reading.

The ceiling's spread is set by hand at 0.35 on a log scale, about ±35%. It
comes from **four points**, one per weekly window, at corrected prices. With
four points the 95% range is 0.21 to 1.0, so treat any probability as rough.

**At 50% this is simply the best estimate against the lines. It adds no
safety margin**, however wide the spread. That is harmless with a fresh
reading. With a stale one the estimate is as likely to be low as high, and
lately it has been low, because it cannot see spend outside this server.

## Back-test

### At the real readings

"Estimate" is what today's method gives just before the reading, at corrected
prices.

| When (UTC) | Day | Anthropic | Estimate | Hold / slow line | Today's rule | Proposed |
|---|---|---|---|---|---|---|
| 11-10 18:56 | 0.9 | 12% | 12% | 83 / 66 | go | go |
| 11-15 21:31 | 6.0 | 56% | 39% | 99 / 97 | go | go |
| 11-20 04:32 | 3.3 | 5% | 8% | 90 / 80 | go | go |
| 12-12 01:12 | 4.2 | 27% | 21% | 93 / 86 | go | go |
| 12-15 14:19 | 0.7 | 13% | 12% | 82 / 64 | go | go |

Every reading was far below every line, so none separates the rules.

### The one week that does: 2–9 November

Nearly all of that week's spend came in its first two days. There was no
reading, so these are our estimates at the time:

| Day | Estimate | Hold / slow line | Today's rule | Proposed |
|---|---|---|---|---|
| 1.0 | 44% | 83 / 66 | go | go |
| 1.5 | 70% | 85 / 69 | go | slow |
| 2.0 | 85% | 86 / 72 | slow | slow |
| 3.0 | 87% | 89 / 78 | slow | slow |
| 4.0 | 88% | 92 / 85 | slow | slow |
| 5.0 | 88% | 95 / 91 | slow | go |
| 6.0 | 88% | 98 / 97 | slow | go |

Today's rule gives 38 h go and 130 h slow. The proposed rule gives 96 h go
and 72 h slow, with no hold. It slows sooner in the burst and lets go more
than two days before the reset. In the other weeks since 10-26 both say go
throughout.

### Trigger level, and why the hourly reading matters more

Stress test: the same November spend, if the true ceiling were 30% lower than
we believed. The table shows the **true** % when the rule first holds:

| Rule | No readings | Hourly readings |
|---|---|---|
| Today's (90% fixed) | never holds | 90% |
| Trigger 5% | 66% | 83% |
| Trigger 20% | 89% | 84% |
| **Trigger 50% (proposed)** | **never holds** | **84%** |
| Trigger 95% | never holds | 84% |

With hourly readings, now running, the trigger level moves the result by a
point. It matters only when readings stop. The cautious levels would have
held for about 140 hours of the November week, and no limit was hit that week.

## If the readings stop

The adaptive estimator does not make a fallback unnecessary. Its spread does
widen by itself, but at a 50% trigger the spread has no effect: the rule
compares the middle of the estimate with the line. Two ways to be more careful:

- **Simple fallback (switched on 2026-12-15):** trigger at 20% while the newest reading
  is over 6 hours old, 50% otherwise. It needs no trust in any model.
- **Later, if the estimator earns it:** one trigger of 20% all the time. With
  fresh readings the spread is so small that this costs under a point; with
  stale ones it tightens gradually.

The two numbers are `STALE_TRIGGER_P` in `coordinator/agency.py` and
`STALE_AFTER_H` in `coordinator/ratelimits.py`. The second also sets when the
estimate is marked stale and when the reading job starts failing. The verdict's
reasons say when the stale trigger applies.

**Limit of the fallback.** It adds caution only for this server's spend since
the last reading. While readings are down it does not notice use elsewhere: with
the server idle, an old reading is still taken at face value.

## If most of the budget goes early

Say spend reaches the hold line on day 0, at 80%.

- The hold line then releases 20/6.5 = **3.1% of the budget per day**; the
  slow line rises 6.2% per day.
- The reserve above the hold line is 20% on day 0, 10% at day 3.25 and nothing
  from day 6.5.
- Hold stops only jobs that check the verdict. Interactive use keeps drawing
  on the same pool, including use off this server, which looks like 5 to 8%
  of the budget per day this week. **At that rate the 20% reserve lasts two
  and a half to four days**, so a week spent early could lock Eric out before the reset.
  The first version of this draft counted only use on this server, about 2% a
  day, and was too optimistic.

## The last 12 hours

- **Paid usage credits** stay on, and a running job may use them; see "The
  rule".
- **The 5-hour limit.** This account currently reports none: the last 5-hour
  reading is from 10-25, and `/usage` lists only weekly limits. If it returns,
  it would cap each window, and unattended jobs could use up a window Eric
  wanted. The verdict does not look at it, today or in the patch.
- **The Fable weekly limit** is separate, and slightly ahead of the main one
  today. It should get its own state and stop only jobs that use Fable; see
  the evaluation. Not in the patch.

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
  answer. A failed push is not retried. A second streak on the same day alerts
  the next day, if the checker is still broken then.

`/digest` had the same gap: its instructions said only what to do on `hold`.
The other skills that follow `agency.md` get the fix with it.

## Applying it

Done on 2026-12-15 with these steps. The patch is kept as the record of what
was reviewed; the fallback constant and the same-day alert rule were added on
top.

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
shows its diffs. The lines, trigger and spread are constants at the top of
`coordinator/coordinator/agency.py`.

## Decisions

1. The lines, the 50% trigger and the 100% stop: **accepted 2026-12-15.**
2. The simple fallback, a 20% trigger when the newest reading is over 6 hours
   old: **accepted and switched on 2026-12-15**, to be changed if it causes
   problems.
3. Paid usage credits: **they stay on (2026-12-15).** Running jobs are not
   interrupted, and may carry past 100% onto credits.
