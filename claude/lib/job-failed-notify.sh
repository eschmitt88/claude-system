#!/usr/bin/env bash
# OnFailure= handler for scheduled jobs: push a terse ntfy notice.
# Invoked by scripts/systemd/claude-job-failed@.service with the failed unit
# name as $1. Secret-free: the topic comes from ~/.claude/.env (NTFY_TOPIC,
# optional NTFY_URL). No topic → log only.
set -u
unit="${1:-unknown}"
[ -f "$HOME/.claude/.env" ] && set -a && . "$HOME/.claude/.env" && set +a
# The reason: what the job itself printed in its last run. `journalctl -u` ends with systemd's own
# "Consumed ... CPU time" line, and misses what a short-lived child printed (`| tee`: gone before
# journald looks up its unit), so follow the run's output stream (_STREAM_ID) instead. Prefer the
# last line that reads like an error.
reason() {
  local inv ids lines
  inv="$(systemctl --user show -p InvocationID --value "$unit" 2>/dev/null)"
  [ -n "$inv" ] || return 0
  ids="$(journalctl --user _SYSTEMD_INVOCATION_ID="$inv" -o json --output-fields=_STREAM_ID --no-pager 2>/dev/null \
         | grep -oE '"_STREAM_ID":"[0-9a-f]+"' | sort -u | sed -E 's/.*:"([0-9a-f]+)"/_STREAM_ID=\1/')"
  # shellcheck disable=SC2086
  lines="$(journalctl --user ${ids:-_SYSTEMD_INVOCATION_ID=$inv} -n 40 -o cat --no-pager 2>/dev/null | tr -d '\r' | grep -v '^[[:space:]]*$')"
  { grep -aiE 'error|exception|fail|killed|fatal|abort|refus|denied|timed? ?out' <<<"$lines" || printf '%s\n' "$lines"; } | tail -n 1
}
# ntfy is an outside service: no keys, tokens or passwords from a URL or header in an error text
mask() {
  local v='[^&"'"'"' ,;)]+' q='["'"'"']?'
  sed -E -e 's/(cookie: ?).*/\1***/I' \
         -e 's/(authorization[": =]+((bearer|basic|token) +)?)[^ ]+/\1***/Ig' \
         -e 's/((bearer|basic|token) +)[A-Za-z0-9._~+\/=-]{12,}/\1***/Ig' \
         -e 's#(://)[^/@ ]+@#\1***@#g' \
         -e "s/([?&;](key|sig|auth)=)$v/\1***/Ig" \
         -e "s/(--[a-z-]*(key|token|password|secret)[ =])$v/\1***/Ig" \
         -e "s/([A-Za-z0-9_-]*(api|access|private|service|account|shared|secret|auth)[_-]?key$q[=:] ?$q)$v/\1***/Ig" \
         -e "s/([A-Za-z0-9_-]*(token|secret|passw(or)?d|signature)$q[=:] ?$q)$v/\1***/Ig" \
         -e "s/((^|[^a-z])(auth|pwd)$q[=:] ?$q)$v/\1***/Ig" \
         -e 's/(eyJ|sk-|sk_|gh[pousr]_|AKIA)[A-Za-z0-9._-]{12,}/***/g'
}
last="$(reason | mask | cut -c1-300)"
# systemd stopped it (out of memory, timeout): its own last line would not say so
res="$(systemctl --user show -p Result --value "$unit" 2>/dev/null)"
case "$res" in oom-kill|timeout|signal|core-dump|watchdog) last="$res; last output: ${last:-none}" ;; esac
msg="$unit failed on $(hostname -s): ${last:-no output from the job}. journalctl --user -u $unit"
echo "$msg"
[ -z "${NTFY_TOPIC:-}" ] && exit 0
curl -fsS -m 15 -H "Title: job failed: $unit" -d "$msg" "${NTFY_URL:-https://ntfy.sh}/$NTFY_TOPIC" >/dev/null 2>&1 || true
exit 0
