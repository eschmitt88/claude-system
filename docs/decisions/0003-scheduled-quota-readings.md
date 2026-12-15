---
kind: decision
slug: scheduled-quota-readings
date: "2026-12-15"
status: accepted
builds_on: 0001-schedule-aware-headroom
---

# 0003 — Read the quota on a timer, not from the status line

## Context

The agency verdict needs Anthropic's own weekly %. Its only source was the
status-line hook, which logged 8 lines from five sessions in seven weeks.
The hook was not dropping readings. It had almost nothing to read:

- A status line renders only in a terminal. Tested on Claude Code 2.1.346:
  in print mode (`claude -p`) the configured command is never run, even
  after a response. Scheduled jobs and bridge jobs are print mode, and so
  is the process behind each Remote Control session.
- From 2026-10-25 to 12-15 the transcripts hold about 37,600 assistant
  records from print-mode or untagged sessions and 28 from terminal ones.
  No transcript carries a VS Code extension entry point.
- The long-lived terminal sessions were open but idle: three sessions
  account for those 28 records. `rate_limits` appears only after a
  session's first response, so a resumed, unused session reports nothing.
  They were killed by the OOM killer on 12-10 and not restored.

Driving the hook with synthetic payloads lost no changed reading for good.
When the lock is busy for 2 s it skips one, and the next render logs it.

## Decision

`claude-usage-reading.timer` runs `claude-coordinator-usage` hourly at :50.
It calls `claude -p /usage --output-format stream-json` and writes the
structured `usage_report` into the same state file and log, under the same
lock. `/usage` is answered locally: zero tokens, about a second.

Sending `/usage` as a prompt and receiving `usage_report` is documented in
the [Agent SDK reference](https://code.claude.com/docs/en/agent-sdk/typescript).
It is the unmodified CLI with its own login; nothing here touches
credentials or an undocumented endpoint.

- **Every reading is logged**, changed or not, so a gap in the log means a
  missed reading.
- **The shape is marked experimental**, so the parser refuses anything it
  does not recognise.
- **Staleness is visible.** After 6 h without a reading the verdict
  headline says "estimate is N h stale", or that there is no reading this
  week. The unit starts failing at the same age, which the job ledger
  reports. Since 2026-12-15 a stale reading also lowers the
  verdict's trigger ([quota lines](../proposals/2026-12-15-quota-lines.md)).

## Not chosen

- `rate_limit_event` in stream-json: needs a paid model call per reading,
  and the overall % sits in a field the docs do not list.
- Calling the usage endpoint with the stored login token, scraping
  claude.ai, or driving a fake terminal: undocumented, and unnecessary.

## Limits

- The % is an integer.
- If the fetch fails, Claude Code may show bars up to 60 minutes old, so a
  reading can be that much older than its timestamp.
- The per-model weekly limit is logged under `scoped` but does not feed the
  verdict.
- `calibrate --force` refits old windows from transcripts still on disk.
  Where those are gone, the refitted ceiling is far too low; don't use it
  on windows older than the transcript retention.
