---
kind: decision
slug: interrupted-work
date: "2026-12-24"
status: accepted
builds_on: 0004-black-box
---

# 0005 — After a hard stop, tell each project what was cut short

## Context

A hard power-off cut three jobs. Every one was then recorded as `done`,
because the ledger closes a run when its unit is gone. Two had been damaged
in ways that restarting makes worse:

- A trainer renamed a checkpoint into place 50 s before the stop. The rename
  reached the disk and the data did not: the newest checkpoint was empty.
  Its runner resumed from it three times, failed, and stopped the queue.
- A scanner's bookmark had moved past two rows that were never written. A
  plain restart would have skipped them without a word.

The sessions that own those jobs had no way to know.

## Decision

- **Report.** After an unclean stop, `claude-blackbox` runs
  `claude/lib/interrupted.py scan` once. It writes `interrupted.json` and
  `interrupted.md`: jobs running at the last sample, files written in the
  last 15 minutes that are empty or end in zero bytes, and git locks.
- **Notice.** SessionStart prints a few lines from it: what was cut short in
  this project, or that nothing was found, and where the report is.
- **It ends.** A project acknowledges it (`interrupted.py ack`), or a week
  passes. An acknowledgement does not carry over to a later stop.
- **It only reports.** The project's own session restarts and repairs; it
  knows what a valid checkpoint looks like. This does not.
- **Ledger.** A run last seen before the current boot is closed as
  `interrupted`, ended when last seen. It is neither a success to learn a
  footprint from nor a failure to alert on.

## Limits

- The file check knows two kinds of damage. A file cut at a clean line, or a
  bookmark ahead of its data, looks fine to it; the report says to compare.
- Jobs the ledger does not track are not listed.
- It reads files owned by this user, under the projects volume.
