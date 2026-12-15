#!/usr/bin/env bash
# Second half of the quota-lines proposal: point scheduled scripts outside
# this repo at claude/lib/agency-verdict.sh, so a broken checker alerts.
#
#   2026-12-15-quota-lines-callers.sh FILE...          show the diffs
#   2026-12-15-quota-lines-callers.sh --apply FILE...  write them
#
# Each FILE must contain the two-line snippet below exactly once.
set -euo pipefail
apply=0; [ "${1:-}" = --apply ] && { apply=1; shift; }
for f in "$@"; do
  new="$(mktemp)"
  python3 - "$f" > "$new" <<'PY'
import sys
old = '''verdict=$("$HOME/claude-system/coordinator/.venv/bin/claude-coordinator-agency" --json 2>/dev/null \\
  | grep -o '"verdict": *"[a-z]*"' | cut -d'"' -f4 || echo unknown)
'''
new = '''# `unknown` = broken checker: carry on (the helper alerts once per streak).
verdict=$(bash "$HOME/claude-system/claude/lib/agency-verdict.sh")
'''
s = open(sys.argv[1]).read()
if s.count(old) != 1:
    sys.exit(f"{sys.argv[1]}: snippet found {s.count(old)} times, expected 1")
sys.stdout.write(s.replace(old, new))
PY
  diff -u "$f" "$new" || true
  bash -n "$new"
  [ "$apply" = 0 ] || cat "$new" > "$f"   # keeps mode and inode
  rm -f "$new"
done
