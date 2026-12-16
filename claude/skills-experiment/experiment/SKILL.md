---
name: experiment
description: /experiment [idea | proposal] tests an idea and records it so later sessions can trust the result. --chain N or --until <key:op:value> keeps going unattended under the budget.yaml ceilings, with each idea tested by a fresh subagent.
respects:
  - ~/claude-system/claude/rules/evaluation.md
  - ~/claude-system/claude/rules/agency.md
---

# experiment

**First, Read every file listed under `respects:` in the frontmatter.** Framework rules load no other way.

Test an idea and leave a record the next session can trust. The method is
yours. With no argument, pick the most useful open question from recent
Diagnostics, `NOTES.md` and `concepts/`.

## What each experiment leaves behind

- A folder from `/new-experiment`, with the hypothesis written before the run.
- `metrics.json`, and the README's `## Diagnostics` block filled in. The
  block is defined in the experiment template; `/lint`, the SessionEnd hook
  and the dashboard parse it. A failed idea is recorded as plainly as a good
  one.
- README `status:` set to `done` or `abandoned`, with `result:`. This is the
  only field that says whether an experiment ran. One left `running` blocks
  the project's auto-push.
- A line in `_meta/log.md`, then a commit by path and a push.

## Ideas not tested yet

Choosing what to test follows the Confirmation principle (`agency.md`). An
idea that has to wait goes in
`experiments/_proposals/YYYY-MM-DD-<slug>.md`: flat frontmatter with
`kind: proposal`, `slug`, `date`, `status: proposed`, `hypothesis`,
`expected_metric`, `reads` and `risks`, then a short case for it. Once its
experiment exists, move the file to `_proposals/_done/` and add
`experiment: <folder>`.

## Unattended (`--chain`, `--until`)

- An idea is tested by a fresh subagent that did not come up with it, because
  whoever had the idea leans toward it.
- The subagent runs on `models.implementer` from `budget.yaml`, and reads
  `evaluation.md` and the project's rules itself.
- Before each experiment, get the verdict (`agency.md`) and run the ceilings
  check. Stop when it says `halt`, and log what tripped:

  ```bash
  ~/claude-system/coordinator/.venv/bin/python \
    ~/claude-system/scripts/chain_budget.py --root <project> \
    --chain-start <ISO> [--until <key:op:value>]... \
    --experiments-completed <n> --consecutive-no-improvement <n> \
    [--metric-value <x>]
  ```

  A gain within seed noise counts as no improvement; otherwise that ceiling
  never fires.
