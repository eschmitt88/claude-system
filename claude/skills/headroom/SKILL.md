---
name: headroom
description: Sub-second, read-only snapshot of Claude quota (5h and weekly), hardware (CPU/RAM/GPU/disk), the box schedule and the agency verdict. Run before any non-trivial compute or token spend.
---

# headroom

```bash
~/claude-system/coordinator/.venv/bin/claude-coordinator-status [--json]
```

- **Claude quota**, 5h and weekly. The basis is Anthropic's own %, read
  hourly by `claude-usage-reading.timer` (and by the status line of any
  terminal session); the display is that reading plus spend since, read
  from the session transcripts. Past 6h without a reading the anchor line
  says `stale` and the verdict headline says how old the estimate is. An
  account with no 5-hour limit gets no 5h reading, and the 5h % is then
  only a rough `ccusage` figure.
  Ceilings calibrate themselves from logged readings (bonus weeks
  included). With no reading in the window it falls back to the calibrated
  ceiling, then to `ccusage` against the static `QUOTA_*` values in
  `~/.claude/.env`.
- **Hardware**: the latest 30-second sample from `claude-hw-poller.timer`.
- **Scheduled jobs**: the box-schedule brief. `/jobs` has the detail.
- **Agency verdict**: GO / SLOW / HOLD with reasons and a suggested session
  budget. The weekly % is held against a hold line (80% at the weekly reset)
  and a slow line (60%), both rising to 100% at day 6.5 and flat after; at
  100% it always holds. A line counts as crossed at a 50% chance of being over
  it, or 20% while the newest reading is over 6h old (the reasons say so).
  Low disk also holds, and busy hardware slows. It drives `agency: max` repos
  (`~/claude-system/claude/rules/agency.md`).

If something looks wrong: "no samples yet" means the poller timer is down
(`systemctl --user enable --now claude-hw-poller.timer`); a stale or
missing quota reading means `claude-usage-reading.service` is failing (its
journal says why; run `claude-coordinator-usage` by hand to retry).
