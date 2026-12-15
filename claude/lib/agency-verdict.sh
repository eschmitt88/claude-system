#!/usr/bin/env bash
# agency-verdict.sh [--json] — the agency verdict for unattended callers.
#
# Prints go | slow | hold, or `unknown` when the checker crashed, hung or
# answered nonsense (with --json: the checker's JSON, or a stub with
# "verdict": "unknown"). Always exits 0. Callers stop only on `hold`:
# carrying on when the checker is broken is the owner's deliberate choice
# (2026-12-15), so a faulty checker never blocks work. It must not go
# unnoticed either, so the first failure of a streak sends one claude_alert;
# the marker file clears at the next good answer. claude_alert sends at most
# one push per key per day, so a second streak on the same day waits, unmarked,
# and alerts the next day if the checker is still broken.
set -u
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/claude-chain.sh"
checker="${AGENCY_CHECKER:-$HOME/claude-system/coordinator/.venv/bin/claude-coordinator-agency}"
state="${CLAUDE_STATE_DIR:-$HOME/.claude/state}"
marker="$state/agency-checker-failing"

out="$(timeout "${AGENCY_TIMEOUT_S:-120}" "$checker" --json 2>/dev/null)" || out=""
verdict="$(printf '%s' "$out" | jq -r '.verdict // empty' 2>/dev/null)" || verdict=""
case "$verdict" in
  go|slow|hold) rm -f "$marker" ;;
  *)
    verdict=unknown
    out='{"verdict": "unknown", "aggressiveness": "normal", "reasons": ["the agency checker failed; carrying on as go"]}'
    if [ ! -e "$marker" ] && [ "$(cat "$state/alert-agency-checker" 2>/dev/null)" != "$(date +%F)" ]; then
      mkdir -p "$state" && date -Is > "$marker"
      claude_alert agency-checker "Agency checker is broken" \
        "The quota and hardware check returned no verdict. Scheduled Claude runs carry on without it. Run claude-coordinator-agency on the box to see the error. No further alert until it has recovered."
    fi ;;
esac
if [ "${1:-}" = --json ]; then printf '%s\n' "$out"; else printf '%s\n' "$verdict"; fi
exit 0
