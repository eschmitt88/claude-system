---
kind: evaluation
slug: quota-estimator
date: "2026-12-15"
status: shadow
builds_on: 0003-scheduled-quota-readings
---

# An adaptive quota estimator, against simpler ones

**Result so far: the adaptive filter is not better, so nothing is switched.**
Over gaps of a day or more, today's fixed-ceiling method had about 40% less
error. Over gaps of an hour or less all methods tie, because readings are
whole percents. There are 13 readings in seven weeks, five of them after long
gaps. That is enough to reject a switch today, not to pick a winner.

The useful results came from getting there: a wrong price table, now fixed,
and good evidence of spend this server cannot see.

## The price table was wrong

`PRICING_PER_MTOK` matches on model-name prefix, so a model without a row
silently takes an older model's price. Checked against the [published
prices](https://platform.claude.com/docs/en/about-claude/pricing) on
2026-12-15:

| Model | Was priced as | Effect |
|---|---|---|
| Fable 5.2 | Fable 5 | cache reads 5x too dear, everything else 1.25x |
| Sonnet 5.5 | Sonnet 5 | cache reads 2x too dear |
| Haiku 5.5 | nothing | 64 responses unpriced; also needs its long-prompt price |
| Opus 4.0 and 4.1 | later Opus 4 | 3x too cheap; not used since October |

Fixed, with tests. Fable 5.2 was most of the spend from 10 to 15 November, so
that window's ceiling had been overstated by about half. Windows since
November were refitted. This does change the live estimate, as a bug fix.

## Did the ceiling drop by a third in December?

Probably not. Nothing in the data needs it to have moved.

Take October's rate of quota per unit of server spend, measured at 62% used,
and hold it constant:

| Interval | Server spend explains | Anthropic reported | Left over, per day |
|---|---|---|---|
| 19–25 Oct | 62 | 62 (sets the rate) | – |
| 9–10 Nov | 13 | 12 | none |
| 10–15 Nov | 27 | 44 | 3–4% |
| 16–20 Nov | 7 | 5 | none |
| 7–12 Dec | 18 | 27 | 2% |
| 14–15 Dec | 9 | 16 | 7–8% |

- **A low ceiling is ruled out for November.** At the rate December's raw
  figures imply, the week of 2–9 November would have reached 123%, yet no
  limit was hit.
- **10–15 November is ambiguous.** That spend was 92% Fable. Either there was
  unseen spend, or the quota charges Fable about 1.75 times its list price.
- December's gap is not explained by Fable on this server: there was little.

## Spend this server cannot see

"Unseen" means the laptop, phone and Claude apps, plus anything here that
leaves no transcript.

- **Direct evidence, no model needed.** Between 14:19 and 19:50 UTC today,
  Fable's own weekly limit rose from 13% to 17%. This server logged no Fable
  use in that time.
- **Fable's limit this week is mostly unseen use.** This server's biggest
  Fable week fitted inside the limit. At that rate, its Fable use this week is
  at most 4 of the 17 points, if the limit has not changed.
- **Overall, unseen use is 5 to 8% of the weekly budget per day this week**,
  or 5 to 8 of the 16 points so far. The low end uses the highest rate the
  November week allows, the high end October's rate. The filter says 6%, give
  or take 3.
- **It comes in bursts.** It was near zero in two earlier intervals. Today's
  rate should not be projected over a whole week.

## The estimators

All start from the last reading, or from 0 at the weekly reset, and see the
spend and hours since.

| Name | Predicts |
|---|---|
| fixed | spend ÷ median ceiling of the last three weeks (today's rule) |
| slope | average rise per hour over the last day |
| ratio | spend × recent quota-per-spend, 72 h half-life |
| regression | spend × k + hours × b, ridge least squares with forgetting |
| kalman | the same k and b as drifting hidden states, with a spread |

In the filter a reading is an interval, not a point. `/usage` printed 13 and
16 when the stream event said 0.12 and 0.15, so the rounding direction is
unclear; "16%" is taken as 15 to 16.5. The reset sets the state to 0, and a
mid-week grant restarts it. The drift and noise settings were chosen before
scoring and not tuned afterwards: tuning on this little data would only fit
the noise.

## Scores

Each prediction uses only earlier readings, but was computed today. Mean
absolute error, in points of weekly quota:

| Estimator | 5 long gaps (17–123 h) | 7 short gaps (0.5–1 h) |
|---|---|---|
| **fixed** | **5.5** | 0.41 |
| ratio | 5.7 | 0.41 |
| regression | 7.6 | 0.42 |
| kalman | 9.3 | 0.42 |
| slope | 13.2 | 0.50 |

The long gaps one by one:

| Gap | Reported | fixed | regression | kalman (± 1 sd) |
|---|---|---|---|---|
| 22 h | 12 | 12 | 12 | 13 ± 7 |
| 123 h | 56 | 39 | 43 | 39 ± 29 |
| 80 h | 5 | 8 | 21 | 21 ± 15 |
| 100 h | 27 | 21 | 23 | 17 ± 18 |
| 17 h | 13 | 12 | 9 | 10 ± 4 |

- **Why the filter loses.** It carried November's unseen burst into the next
  week, which had none. That one gap is most of the difference.
- **Two parameters, no filter.** The plain regression also beats the filter,
  and loses to both one-parameter methods.
- **If readings stopped for 6 or 24 hours:** no data yet. For 72 hours there
  are two overlapping cases, which show nothing.
- **Spread.** All 12 readings fell within 1.3 sd, and the five long-gap ones
  within 1.1. So the spread is not too narrow, and may be too wide. From now
  it grows from 0.7 points at 1 hour to 1.3 at 6, about 4 at 24 and 12 at 72.

## What can be told apart

- **Hours with no server spend** identify the unseen rate directly. Nights and
  weekends will supply them.
- **Steady server spend** cannot be separated from a steady unseen rate. The
  filter reports this as a correlation between the two, now −0.63.
- **Unseen use that follows Eric's working day** also rises with server spend.
  The estimator would count it as a dearer server, and only idle hours would
  correct it.
- **Time of day and weekday:** no support yet. One slowly varying rate is
  already more than the long gaps reward. Look again after four weeks.
- **A dearer Fable and unseen Fable use** look the same until a week has heavy
  Fable use here with little elsewhere.

## Does it replace the stale-reading fallback?

No. The filter's spread widens by itself, but the proposed 50% trigger ignores
the spread. A simple "20% when the newest reading is over 6 hours old" is the
more robust choice until the filter has earned trust. After that, one constant
trigger of about 20% on the filter's own probability could replace both.

## Fable's own limit

Give it its own state, and keep it out of the main one. Fable spend still
counts in the main %, since the overall limit includes it. The separate state
should stop only jobs that ask for Fable: the scheduled jobs run Opus and
Sonnet, and an exhausted Fable limit should not hold them. The shadow log
already tracks it with a second filter.

## What runs in shadow

`claude-usage-reading.timer` now has every estimator, and the live one, log a
prediction just before each hourly reading. The log is private, since it holds
spend. A failure there cannot cost the reading. The live verdict reads none of
it.

```sh
claude-coordinator-shadow score
```

The rows for the first 13 readings are backfilled and scored separately. The
first two live rows were discarded: a backfill bug had seeded them wrongly.

**When to judge: after four full weekly windows, at the reset on 18 January
2027.** Hourly scores will not decide it, because all methods tie there. Day-long
gaps will, and they arrive at about seven independent ones a week. A first look
after two weeks can drop an estimator that is clearly bad.

Switch only if, for 24-hour gaps, the challenger:

1. has at least 20% less error than the fixed ceiling,
2. wins in at least three of the four weeks, and
3. (for the filter) has 70 to 90% of readings inside its 80% band.

If the regression does as well as the filter, take the regression.
