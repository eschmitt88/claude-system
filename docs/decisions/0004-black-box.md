---
kind: decision
slug: black-box
date: "2026-12-24"
status: accepted
builds_on: 0001-schedule-aware-headroom
---

# 0004 — A black box for hard stops and DNS trouble

## Context

The box was powered off by hand while web pages would not load on one
machine. Afterwards there was no way to say whether name resolution had
been healthy in that hour: nothing was measuring it. Nothing reported the
outage either, and the journal's tail is only as recent as its last sync.
An earlier pair of silent freezes left the same gap.

## Decision

One user-level service, `claude-blackbox`, does three things.

- **Records.** Every 10 s, one fsynced JSON line: temperatures, memory,
  pressure, load, GPU, and three probes that separate "the resolver is
  silent", "the resolver cannot reach its upstreams" and "no internet".
- **Pages.** Once after a boot that followed a stop without a shutdown;
  once when a network fault has lasted a minute, once when it clears. If
  the notification server's name does not resolve, it is looked up over
  HTTPS at a literal address, because broken DNS is the case that matters.
- **Pings out.** With `HEARTBEAT_URL` set in `~/.claude/.env`, an outside
  monitor hears from the box every minute and raises the alarm when it does
  not. Nothing on the box can report that the box is off.

It is a loop, not a timer: starting Python every 10 s costs more than
staying resident, and 0002's objection was to a scheduler daemon, not to a
sampler.

## Limits

- It never restarts anything. The resolver is a system service.
- A page about the internet being down can only arrive after it is back.
- The upstream probe asks for one real name with a 60 s lifetime. Random
  labels would beat the cache more surely but look like DNS tunnelling to a
  network monitor. An upstream fault can show up to a minute late.
- Probes are single queries. They will show a resolver that is down, not
  one that drops part of a burst.
