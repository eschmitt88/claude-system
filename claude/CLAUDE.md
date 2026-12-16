# Global instructions

## This machine

- Projects: `~/projects/research/<slug>` (`~/projects` is `/mnt/projects`,
  4 TB). Datasets, checkpoints, caches and virtualenvs go there, **never**
  elsewhere in `~/`, the OS drive.
- Tools of record: `git`, `dvc` for data and models, `uv`, `quarto`.

## Git: commit and push without asking

In every repo. This **overrides** the Claude Code default of waiting to be
asked and branching first.

- Commit at logical checkpoints on the working branch, and push.
- **Stage by path**, never `git add -A` or `commit -a`: scheduled jobs and
  other sessions leave these repos dirty.
- Never commit secrets, large artifacts or broken work. Flag a risky change
  instead.

## Records

- Durable facts go in tracked Markdown with flat YAML frontmatter, not
  auto-memory. `raw/` is immutable.
- End a work session with `/wrap`. Binding decisions go in
  `docs/decisions/NNNN-<slug>.md`.
- Destructive runs happen in a worktree under `.worktrees/`.

## Shared box

`J=~/claude-system/coordinator/.venv/bin/claude-coordinator-jobs`

- GPU or multi-core run over ~15 min: ask
  `$J window --gpu-gb G --ram-gb R --hours H` first. Over ~30 min: launch with
  `$J run --name <slug> --gpu-gb G --hours H --log <file> -- <cmd>`
  (`python -u`, or the log stays silent).
- New scheduled job: `$J slot`. Fixed a failing one: `$J ack <unit>`.
- A diverging or hung run must not burn hours: watch it, stop it, log why.

## Read when relevant

- `~/claude-system/claude/rules/evaluation.md` before designing or judging an
  evaluation; `agency.md` there before an autonomous run.
- `~/projects/research/intent-briefing/docs/writing-guide.md` before writing a
  skill, rule or scheduled prompt.
