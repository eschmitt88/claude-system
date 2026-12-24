#!/usr/bin/env bash
# smoke.sh — offline smoke tests for the scripts, the Stop and SessionEnd
# hooks, the scaffold, and drift between the system map and the repo.
# Builds a fixture project in a tmpdir, asserts each script's key behaviors.
# Run: bash ~/claude-system/scripts/tests/smoke.sh
set -euo pipefail

PY="$HOME/claude-system/coordinator/.venv/bin/python"
SCRIPTS="$HOME/claude-system/scripts"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
FAIL=0
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; FAIL=1; fi; }

# ---- fixture project ----------------------------------------------------
P="$TMP/proj"
mkdir -p "$P"/{_meta,literature/papers,concepts,mocs,raw/_candidates,experiments/_proposals}
cat > "$P/CLAUDE.md" <<'EOF'
# fixture
EOF
cat > "$P/literature/papers/orphan2020paper.md" <<'EOF'
---
kind: paper
relevance: 5
added: "2026-01-01"
related_experiments: []
related_concepts: []
---
# orphan
## Follow-up
- ...
EOF
cat > "$P/concepts/sourceless-idea.md" <<'EOF'
---
kind: concept
sources: []
tags: [demo]
---
# sourceless-idea
See [[missing-target]]. Notes cross-link with `[[code-span-target]]` syntax.
EOF
echo "x" > "$P/raw/_candidates/2026-01-01-old.md"
# stale-candidates is an obligation only in managed (agency: max) repos
echo "agency: max" > "$P/budget.yaml"

# experiments mode + HCE violation fixture
mkdir -p "$P/experiments/2026-01-02-demo"
cat > "$P/experiments/2026-01-02-demo/README.md" <<'EOF'
---
slug: demo
date: "2026-01-02"
status: done
---
# demo
## Diagnostics
- intended_effect_confirmed: yes — it worked great
EOF
cat > "$P/experiments/2026-01-02-demo/log.md" <<'EOF'
10:00 Read test/labels.csv
EOF
echo "seed: 1" > "$P/splits.yaml"

# ---- kg_lint ------------------------------------------------------------
OUT="$("$PY" "$SCRIPTS/kg_lint.py" --root "$P" --json)" && RC=0 || RC=$?
check "kg_lint exits 1 on HCE violation"        "[ $RC -eq 1 ]"
check "kg_lint detects experiments mode"        "echo '$OUT' | grep -q '\"mode\": \"experiments\"'"
check "kg_lint finds orphan"                    "echo '$OUT' | grep -q orphan2020paper"
check "kg_lint finds high-relevance orphan"     "echo '$OUT' | grep -q high_relevance_no_followup"
check "kg_lint finds dead wikilink"             "echo '$OUT' | grep -q missing-target"
check "kg_lint ignores wikilinks in code spans"  "! echo '$OUT' | grep -q code-span-target"
check "kg_lint finds sourceless concept"        "echo '$OUT' | grep -q sourceless-idea"
check "kg_lint finds stale candidate"           "echo '$OUT' | grep -q 2026-01-01-old"
check "kg_lint finds unanchored claim"          "echo '$OUT' | grep -q 'worked great'"
check "kg_lint finds tool-log HCE violation"    "echo '$OUT' | grep -q 'tool-log'"

rm "$P/experiments/2026-01-02-demo/log.md" "$P/splits.yaml"
rm -r "$P/experiments/2026-01-02-demo"
OUT2="$("$PY" "$SCRIPTS/kg_lint.py" --root "$P" --json)" && RC2=0 || RC2=$?
check "kg_lint exits 0 in research mode"        "[ $RC2 -eq 0 ]"
check "kg_lint detects research mode"           "echo '$OUT2' | grep -q '\"mode\": \"research\"'"
sed -i 's/agency: max/agency: standard/' "$P/budget.yaml"
OUT3="$("$PY" "$SCRIPTS/kg_lint.py" --root "$P" --json)" || true
check "kg_lint mutes stale candidates in standard"  "! echo '$OUT3' | grep -q '\"stale_candidates\": \[$' || echo '$OUT3' | python3 -c 'import json,sys; r=json.load(sys.stdin); sys.exit(0 if r[\"stale_candidates\"]==[] and r[\"candidates_count\"]==1 else 1)'"

# ---- chain_budget -------------------------------------------------------
cat > "$P/budget.yaml" <<'EOF'
max_tokens: 1000
max_experiments: 5
EOF
cat > "$P/_meta/token_log.ndjson" <<'EOF'
{"timestamp":"2026-01-01T00:00:00Z","session_id":"s","input_tokens":10,"output_tokens":2000,"cache_creation_tokens":0}
EOF
CB="$("$PY" "$SCRIPTS/chain_budget.py" --root "$P" --chain-start 2025-12-31T00:00:00Z)"
check "chain_budget trips max_tokens"           "echo '$CB' | grep -q '\"halt\": true'"
check "chain_budget names the ceiling"          "echo '$CB' | grep -q 'tokens_spent:gte:1000'"
CB2="$("$PY" "$SCRIPTS/chain_budget.py" --root "$P" --chain-start 2026-06-01T00:00:00Z)"
check "chain_budget clean when spend predates chain" "echo '$CB2' | grep -q '\"halt\": false'"
CB3="$("$PY" "$SCRIPTS/chain_budget.py" --root "$P" --chain-start 2026-06-01T00:00:00Z --until experiments_completed:gte:2 --experiments-completed 2)"
check "chain_budget honors --until"             "echo '$CB3' | grep -q '\"halt\": true'"

# ---- new_project --------------------------------------------------------
NP_OUT="$(PROJECTS_ROOT="$TMP/research" TEMPLATE_DIR="$HOME/claude-system/claude/templates/project" \
  bash "$SCRIPTS/new_project.sh" smoke-proj --experiments --no-remote)"
NP="$TMP/research/smoke-proj"
check "new_project scaffolds"                   "[ -f '$NP/CLAUDE.md' ] && [ -d '$NP/_meta' ]"
check "new_project substitutes slug"            "grep -q smoke-proj '$NP/README.md'"
check "new_project makes initial commit"        "git -C '$NP' log --oneline | grep -q scaffold"
check "new_project links experiment skills"     "[ -L '$NP/.claude/skills' ]"
check "new_project refuses duplicate"           "! PROJECTS_ROOT='$TMP/research' TEMPLATE_DIR='$HOME/claude-system/claude/templates/project' bash '$SCRIPTS/new_project.sh' smoke-proj --no-remote 2>/dev/null"

PROJECTS_ROOT="$TMP/research" TEMPLATE_DIR="$HOME/claude-system/claude/templates/project" \
  bash "$SCRIPTS/new_project.sh" smoke-max --agency-max --no-remote >/dev/null
NM="$TMP/research/smoke-max"
check "new_project --agency-max sets agency"    "grep -q '^agency: max' '$NM/budget.yaml'"
check "new_project defaults to standard"        "grep -q '^agency: standard' '$NP/budget.yaml'"
check "new_project fills hardware hints"        "! grep -q 'YOUR_GPU' '$NM/budget.yaml' && ! grep -q 'system_ram_gb: 0\$' '$NM/budget.yaml'"
check "new_project budget.yaml still parses"    "'$PY' -c 'import yaml,sys; d=yaml.safe_load(open(sys.argv[1])); assert isinstance(d[\"hardware\"][\"system_ram_gb\"], int)' '$NM/budget.yaml'"
check "lit-only project has no skills link"     "[ ! -e '$NM/.claude/skills' ]"
# Claude Code reads only `paths:` from a rule's frontmatter; any other key
# (the old `applies_to:`) is ignored and the rule loads in every session.
check "template rules are scoped by paths:"     "for f in '$NM'/.claude/rules/*.md; do grep -q '^paths:' \"\$f\" && ! grep -q '^applies_to:' \"\$f\" || exit 1; done"
check "template CLAUDE.md under 80 lines"       "[ \$(wc -l < '$NM/CLAUDE.md') -le 80 ]"

# ---- token logger (Stop hook) ---------------------------------------------
# One response is written as several transcript records that repeat its usage,
# and a delegating session spends most of its tokens in subagent transcripts.
TH="$TMP/home"; TP="$TMP/tproj"; TR="$TMP/tr"
mkdir -p "$TH/.claude" "$TH/claude-system" "$TP/_meta" "$TR/sess/subagents"
ln -s "$HOME/claude-system/coordinator" "$TH/claude-system/coordinator"
touch "$TP/CLAUDE.md"
"$PY" - "$TR" <<'PYEOF'
import json, sys, pathlib
T = pathlib.Path(sys.argv[1])
def rec(mid, rid, i, o, cc, cr, tool=None):
    content = [{"type": "tool_use", "id": "tu_" + tool, "name": tool}] if tool else [{"type": "text", "text": "x"}]
    return json.dumps({"requestId": rid, "timestamp": "2026-01-01T00:00:00Z", "message": {
        "id": mid, "model": "claude-opus-5-5", "content": content,
        "usage": {"input_tokens": i, "output_tokens": o,
                  "cache_creation_input_tokens": cc, "cache_read_input_tokens": cr}}})
(T / "sess.jsonl").write_text("\n".join([
    rec("m1", "r1", 10, 100, 1000, 5, "Bash"), rec("m1", "r1", 10, 100, 1000, 5),
    rec("m1", "r1", 10, 100, 1000, 5, "Read"), rec("m2", "r2", 1, 20, 0, 7)]) + "\n")
(T / "sess/subagents/agent-a1.jsonl").write_text("\n".join([
    rec("m3", "r3", 2, 300, 50, 0, "Grep"), rec("m3", "r3", 2, 300, 50, 0)]) + "\n")
PYEOF
(cd "$TMP" && HOME="$TH" "$PY" -c "from coordinator.init_db import main; main()" >/dev/null)
TL_PAYLOAD="{\"session_id\":\"S1\",\"transcript_path\":\"$TR/sess.jsonl\",\"cwd\":\"$TP\"}"
tl_run() { echo "$TL_PAYLOAD" | HOME="$TH" bash "$HOME/claude-system/claude/hooks/token_logger.sh"; }
tl_run; tl_run
TL_SUM="$("$PY" - "$TP/_meta/token_log.ndjson" <<'PYEOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
print(len(rows), *(sum(r[k] for r in rows) for k in
      ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")),
      json.dumps(rows[0]["tools_used_summary"], sort_keys=True))
PYEOF
)"
check "token_logger dedupes repeated records and counts subagents" "[ \"\$TL_SUM\" = '2 13 420 1050 12 {\"Bash\": 1, \"Grep\": 1, \"Read\": 1}' ]"
TL_DB="$(sqlite3 "$TH/.claude/state.db" 'select count(*), sum(input_tokens), sum(output_tokens), sum(cache_creation_tokens), project from token_events')"
check "token_logger second turn adds a zero delta to state.db"      "[ '$TL_DB' = '2|13|420|1050|tproj' ]"

# ---- SessionEnd hook (auto_push) --------------------------------------------
# It commits the session records (_meta/, NOTES.md) and pushes; everything
# else uncommitted, staged or not, stays put.
SH="$TMP/sehome"; SP="$TMP/seproj"; SB="$TMP/seproj.git"
mkdir -p "$SH/.claude/hooks" "$SP"/{_meta,src,experiments/2026-01-01-a}
git init -q --bare -b main "$SB"; git init -q -b main "$SP"
seg() { git -C "$SP" -c user.name=t -c user.email=t@example.invalid "$@"; }
git -C "$SP" config user.name t; git -C "$SP" config user.email t@example.invalid
touch "$SP/CLAUDE.md" "$SP/src/code.py" "$SP/src/staged.py"
echo log > "$SP/_meta/log.md"; echo notes > "$SP/NOTES.md"
printf 'git:\n  auto_push: true\n' > "$SP/budget.yaml"
seg add .; seg commit -qm init; seg remote add origin "$SB"; seg push -qu origin main
se_run() { echo "{\"session_id\":\"S1\",\"cwd\":\"$SP\"}" | HOME="$SH" bash "$HOME/claude-system/claude/hooks/session-end.sh" >/dev/null; }
se_remote() { git -C "$SB" log --name-only --format= main | sort -u; }
seg commit -q --allow-empty -m "earlier stranded commit"
echo x >> "$SP/_meta/log.md"; echo x > "$SP/_meta/new.md"; echo x >> "$SP/NOTES.md"
echo x >> "$SP/src/code.py"; echo x > "$SP/stray.txt"
echo x >> "$SP/src/staged.py"; seg add src/staged.py
se_run
check "session-end pushes _meta/, NOTES.md and the journal"   "[ \"\$(git -C '$SB' show main:NOTES.md | wc -l)\" -eq 2 ] && se_remote | grep -qx _meta/new.md && se_remote | grep -q '^journal/'"
check "session-end pushes a commit stranded earlier"          "git -C '$SB' log --format=%s main | grep -qx 'earlier stranded commit' && [ \"\$(seg rev-parse HEAD)\" = \"\$(git -C '$SB' rev-parse main)\" ]"
check "session-end leaves all other work uncommitted"         "[ \"\$(seg status --porcelain | sort)\" = \"\$(printf ' M src/code.py\n?? stray.txt\nM  src/staged.py\n' | sort)\" ]"
seg rm -q --cached NOTES.md; rm "$SP/NOTES.md"; seg commit -qm "drop NOTES.md" -- NOTES.md; echo y >> "$SP/_meta/log.md"
se_run
check "session-end works in a project without NOTES.md"       "[ \"\$(git -C '$SB' show main:_meta/log.md | tail -1)\" = y ]"
printf -- '---\nstatus: running\n---\n' > "$SP/experiments/2026-01-01-a/README.md"; echo z >> "$SP/_meta/log.md"
se_run
check "session-end skips auto-push while an experiment runs"  "! git -C '$SB' show main:_meta/log.md | grep -qx z && grep -q 'auto_push skipped' '$SP/_meta/log.md'"

# ---- leftovers (SessionStart/SessionEnd + claude/lib/leftovers.py) ----------
# Work a session leaves uncommitted is reported, never touched.
HOOKS="$HOME/claude-system/claude/hooks"
LH="$TMP/lohome"; LP="$TMP/loproj"; LB="$TMP/loproj.git"
mkdir -p "$LH/.claude" "$LP"/{_meta,src,experiments/2026-01-01-x}
ln -s "$HOME/claude-system/claude/lib" "$LH/.claude/lib"
git init -q --bare -b main "$LB"; git init -q -b main "$LP"
lg() { git -C "$LP" -c user.name=t -c user.email=t@example.invalid "$@"; }
touch "$LP/CLAUDE.md" "$LP/src/a.py" "$LP/src/b.py"; echo log > "$LP/_meta/log.md"; echo n > "$LP/NOTES.md"
lg add .; lg commit -qm init; lg remote add origin "$LB"; lg push -qu origin main
lstart() { echo "{\"session_id\":\"$1\",\"cwd\":\"$LP\"}" | HOME="$LH" bash "$HOOKS/session-start.sh" 2>/dev/null; }
lend()   { echo "{\"session_id\":\"$1\",\"cwd\":\"$LP\"}" | HOME="$LH" bash "$HOOKS/session-end.sh" >/dev/null 2>&1; }
ljour()  { tail -1 "$LP/journal/$(date +%Y-%m-%d).md"; }
lstate() { cat "$LP/.git/claude-leftovers.json" 2>/dev/null; }
lwork()  { lg status --porcelain | grep -vE ' (journal/|_meta/|NOTES.md)' | sort; }
echo older > "$LP/older.txt"                                  # dirty before the session: not its leftovers
lstart S1 >/dev/null
echo x >> "$LP/src/a.py"; echo y >> "$LP/src/b.py"; lg add src/b.py; echo z > "$LP/stray.txt"
BEFORE="$(lwork)"; IDX="$(lg diff --cached --name-only)"
lend S1
check "leftovers: dirty tree is noted once, with a count"      "ljour | grep -q 'session=S1 left_uncommitted=3 '"
check "leftovers: work older than the session is not blamed"   "! lstate | grep -q older.txt && lstate | grep -q stray.txt"
check "leftovers: hook stages, commits and removes nothing"    "[ \"\$(lwork)\" = \"\$BEFORE\" ] && [ \"\$(lg diff --cached --name-only)\" = \"\$IDX\" ] && [ -f '$LP/stray.txt' ]"
check "leftovers: journal names no files"                      "! ljour | grep -qE 'stray|a\\.py'"
OUT="$(lstart S2)"
check "leftovers: next session start lists them, says what to do" "echo \"\$OUT\" | grep -q 'stray.txt' && echo \"\$OUT\" | grep -q 'Commit what belongs'"
check "leftovers: shown once, not at every start"              "! lstart S3 | grep -q 'Left uncommitted'"
lend S2
check "leftovers: unchanged leftovers are not noted again"     "ljour | grep -qx -- '- [0-9:]* session_end session=S2'"
"$PY" - "$LP/.git/claude-leftovers.json" <<'PYEOF'
import json, sys, time
p = sys.argv[1]; s = json.load(open(p)); s["noted_at"] = s["reminded_at"] = time.time() - 8 * 86400; json.dump(s, open(p, "w"))
PYEOF
lend S4
check "leftovers: a weekly reminder while they stay"           "ljour | grep -q 'session=S4 still_uncommitted=3'"
lg commit -qm "a and b" -- src/a.py src/b.py; rm "$LP/stray.txt"
lstart S5 >/dev/null; lend S5
check "leftovers: cleared once committed or removed"           "[ ! -e '$LP/.git/claude-leftovers.json' ] && ljour | grep -qx -- '- [0-9:]* session_end session=S5'"
lstart S6 >/dev/null; lend S6
check "leftovers: clean tree stays silent"                     "ljour | grep -qx -- '- [0-9:]* session_end session=S6' && ! lstart S7 | grep -q 'Left uncommitted'"
lend S7
printf -- '---\nstatus: running\n---\n' > "$LP/experiments/2026-01-01-x/README.md"
lstart S8 >/dev/null; echo w > "$LP/wip.txt"; lend S8
check "leftovers: silent while an experiment is mid-run"       "ljour | grep -qx -- '- [0-9:]* session_end session=S8' && [ ! -e '$LP/.git/claude-leftovers.json' ]"
rm "$LP/experiments/2026-01-01-x/README.md" "$LP/wip.txt"
lstart S9 >/dev/null; echo v > "$LP/other.txt"
( cd "$LP" && exec -a claude sleep 30 ) & OTHER=$!; sleep 0.3
lend S9; kill $OTHER 2>/dev/null || true; wait $OTHER 2>/dev/null || true
check "leftovers: quiet while another session works here"      "ljour | grep -qx -- '- [0-9:]* session_end session=S9'"
rm "$LP/other.txt"; lstart S10 >/dev/null
printf '#!/bin/sh\nsleep 30\n' > "$TMP/slowgit"; chmod +x "$TMP/slowgit"; echo u > "$LP/slow.txt"
T0=$(date +%s); echo "{\"session_id\":\"S10\",\"cwd\":\"$LP\"}" | LEFTOVERS_GIT="$TMP/slowgit" HOME="$LH" bash "$HOOKS/session-end.sh" >/dev/null 2>&1; RC=$?; T1=$(date +%s)
check "leftovers: a hung git can't fail or stall the session"  "[ $RC -eq 0 ] && [ \$((T1 - T0)) -lt 20 ] && ljour | grep -q 'session=S10'"

# ---- interrupted work (SessionStart + claude/lib/interrupted.py) --------------
# After an unclean stop: a report and a short notice. Nothing is ever changed.
IH="$TMP/ihome"; IS="$IH/.claude/state/blackbox"; IP="$TMP/iproj"
mkdir -p "$IH/.claude" "$IS" "$IP/a/run" "$IP/b" "$IP/notes"; ln -s "$HOME/claude-system/claude/lib" "$IH/.claude/lib"
for r in a b; do git -C "$IP/$r" init -q; git -C "$IP/$r" -c user.name=t -c user.email=t@t commit -q --allow-empty -m x; done
git -C "$IP/a" worktree add -q "$IP/a/.worktrees/w" 2>/dev/null
istart() { echo "{\"session_id\":\"I\",\"cwd\":\"$1\"}" | HOME="$IH" bash "$HOOKS/session-start.sh" 2>/dev/null; }
iwork()  { HOME="$IH" python3 "$HOME/claude-system/claude/lib/interrupted.py" "$@"; }
itree()  { find "$IP" -printf '%p %s %T@\n' | sort | sha1sum; }
check "interrupted: silent with no record"                     "! istart '$IP/a' | grep -q 'without a shutdown'"
NOW=$(date +%s); DOWN=$((NOW - 7200))
: > "$IP/a/run/ckpt_2.pt"; echo good > "$IP/a/run/ckpt_1.pt"; { echo '{"id":1}'; head -c 700 /dev/zero; } > "$IP/notes/rows.jsonl"
: > "$IP/a/run/x.lock"; : > "$IP/b/old_empty.pt"; touch "$IP/a/.git/index.lock" "$IP/b/.git/old.lock"
touch -d "@$((DOWN - 9 * 86400))" "$IP/b/.git/old.lock"; touch -d "@$((DOWN - 20))" "$IP/a/run/"* "$IP/notes/rows.jsonl" "$IP/a/.git/index.lock"; touch -d "@$((DOWN - 90000))" "$IP/b/old_empty.pt"
printf '{"down":%s,"up":%s,"running":["job-x"],"last":{"jobs":{"job-x":"%s"}}}' "$DOWN" "$((DOWN + 60))" "$IP/a/run" > "$IS/outage.json"
BEFORE="$(itree)"; iwork scan "$IP" >/dev/null
check "interrupted: scan finds the job, empty checkpoint, zero tail and lock" "python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); sys.exit(not ([j[\"unit\"] for j in r[\"jobs\"]]==[\"job-x\"] and sorted(f[\"path\"].split(\"/\")[-1] for f in r[\"files\"])==[\"ckpt_2.pt\",\"rows.jsonl\"] and len(r[\"locks\"])==1))' '$IS/interrupted.json'"
check "interrupted: scan changes nothing in the projects"      "[ \"\$(itree)\" = '$BEFORE' ]"
check "interrupted: the readable report names them"            "grep -q ckpt_2.pt '$IS/interrupted.md' && grep -q job-x '$IS/interrupted.md' && grep -q index.lock '$IS/interrupted.md'"
OUT="$(istart "$IP/a/run")"
check "interrupted: the owning project hears what was cut short" "echo \"\$OUT\" | grep -q 'job-x was running' && echo \"\$OUT\" | grep -q 'ckpt_2.pt: empty' && echo \"\$OUT\" | grep -q 'outside any repository'"
check "interrupted: so does a session in its worktree"         "istart '$IP/a/.worktrees/w' | grep -q 'job-x was running'"
OUT="$(istart "$IP/b")"
check "interrupted: another project gets the short form"       "echo \"\$OUT\" | grep -q 'Nothing was found cut short' && ! echo \"\$OUT\" | grep -q ckpt_2"
check "interrupted: one line outside any project"              "[ \"\$(istart '$IP/notes' | grep -c 'without a shutdown')\" = 1 ] && ! istart '$IP/notes' | grep -q 'interrupted.py'"
( cd "$IP/a/.worktrees/w" && iwork ack >/dev/null )
check "interrupted: ack silences that project only"            "! istart '$IP/a' | grep -q 'without a shutdown' && istart '$IP/b' | grep -q 'without a shutdown'"
sed -i "s/\"up\": [0-9]*/\"up\": $((DOWN + 61))/" "$IS/interrupted.json"
check "interrupted: an ack does not carry over to a later stop" "istart '$IP/a' | grep -q 'without a shutdown'"
( cd "$IP" && iwork ack --all >/dev/null )
check "interrupted: ack --all silences every project"          "! istart '$IP/a' | grep -q 'without a shutdown' && ! istart '$IP/notes' | grep -q 'without a shutdown'"
rm "$IS/interrupted-ack.json"; sed -i "s/\"up\": [0-9]*/\"up\": $((NOW - 8 * 86400))/" "$IS/interrupted.json"
check "interrupted: expires after a week"                      "! istart '$IP/a' | grep -q 'without a shutdown'"
IBAD=0; for bad in '' '{"up":' '[]' '{"up":"x","down":1}' "{\"up\":$NOW,\"down\":$NOW,\"jobs\":7,\"files\":[1]}"; do
  printf '%s' "$bad" > "$IS/interrupted.json"
  echo "{\"cwd\":\"$IP/a\"}" | HOME="$IH" bash "$HOOKS/session-start.sh" >/dev/null 2>&1 || IBAD=1
done
check "interrupted: a malformed record never fails the hook"   "[ $IBAD = 0 ]"

# ---- claude_chain failure alerts ---------------------------------------------
# Fake `claude` and `curl` on PATH: no model call, no real push.
CB="$TMP/chainbin"; CS="$TMP/chainstate"; mkdir -p "$CB" "$CS" "$TMP/chainproj"
cat > "$CB/claude" <<'FAKE'
#!/usr/bin/env bash
case "${FAKE_CLAUDE:-ok}" in
  auth)  echo "Failed to authenticate: this login reached its time limit"; exit 1 ;;
  limit) echo "You've reached your opus limit."; exit 1 ;;
  crash) echo "segfault"; exit 3 ;;
  *)     echo "done"; exit 0 ;;
esac
FAKE
cat > "$CB/curl" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CURL_LOG"
FAKE
chmod +x "$CB/claude" "$CB/curl"
chain() {  # chain <mode> -> exit code of claude_chain
  ( cd "$TMP/chainproj" && PATH="$CB:$PATH" FAKE_CLAUDE="$1" CURL_LOG="$TMP/curl.log" \
      CLAUDE_STATE_DIR="$CS" NTFY_TOPIC=test-topic NTFY_URL=https://push.invalid \
      CLAUDE_REDACT_SED=/dev/null bash -c 'set -euo pipefail; . "$HOME/claude-system/claude/lib/claude-chain.sh"; claude_chain run.log --permission-mode default "/digest"' )
}
: > "$TMP/curl.log"
chain ok;    check "claude_chain success sends no alert"          "[ ! -s '$TMP/curl.log' ]"
chain auth && RC=0 || RC=$?
check "claude_chain returns 1 when every model fails"             "[ $RC -eq 1 ]"
check "expired login alerts, naming the fix and the skipped run"  "grep -q 'login expired' '$TMP/curl.log' && grep -q 'claude auth login' '$TMP/curl.log' && grep -q '/digest in chainproj' '$TMP/curl.log' && grep -q 'push.invalid/test-topic' '$TMP/curl.log'"
check "alert carries no log content"                              "! grep -q 'time limit' '$TMP/curl.log'"
chain auth || true
check "same failure alerts once per day, not once per run"        "[ \$(wc -l < '$TMP/curl.log') -eq 1 ]"
chain limit || true
check "usage limit is a separate alert"                           "[ \$(wc -l < '$TMP/curl.log') -eq 2 ] && tail -1 '$TMP/curl.log' | grep -q 'usage limit'"
chain crash || true
check "any other chain failure alerts too"                        "[ \$(wc -l < '$TMP/curl.log') -eq 3 ] && tail -1 '$TMP/curl.log' | grep -q 'failed on every model'"

# ---- system map drift ------------------------------------------------------
# docs/index.html enumerates skills, hooks and CLIs by hand; fail when the
# page and the repo disagree, so the map cannot rot silently.
MAP_OUT="$("$PY" - "$HOME/claude-system" <<'PYEOF'
import re, sys, tomllib, pathlib
R = pathlib.Path(sys.argv[1]); html = (R / "docs/index.html").read_text()
def sect(i):
    return re.search(r'<section id="%s">.*?</section>' % i, html, re.S).group(0)
want_skills = {p.parent.name for g in ("skills", "skills-experiment")
               for p in (R / "claude" / g).glob("*/SKILL.md")}
have_skills = set(re.findall(r'<td class="mono">/([a-z-]+)</td>', sect("skills")))
want_hooks = {p.name for p in (R / "claude/hooks").glob("*.sh")}
have_hooks = set(re.findall(r'<td class="mono">([a-z_-]+\.sh)</td>', sect("hooks")))
want_clis = set(tomllib.loads((R / "coordinator/pyproject.toml").read_text())["project"]["scripts"])
have_clis = set(re.findall(r'<td class="mono">(claude-coordinator-[a-z]+)</td>', sect("coordinator")))
bad = []
for name, want, have in (("skills", want_skills, have_skills), ("hooks", want_hooks, have_hooks), ("clis", want_clis, have_clis)):
    if want != have:
        bad.append(f"{name}: missing from map {sorted(want - have)}, stale in map {sorted(have - want)}")
    kpi = re.search(r'id="kpi-%s">(\d+)<' % name, html)
    if not kpi or int(kpi.group(1)) != len(want):
        bad.append(f"{name}: KPI count {kpi.group(1) if kpi else None} != {len(want)}")
print("; ".join(bad) or "ok")
PYEOF
)"
check "system map lists exactly the skills, hooks and CLIs that exist ($MAP_OUT)" "[ '$MAP_OUT' = ok ]"

echo
[ "$FAIL" = 0 ] && echo "ALL SMOKE TESTS PASSED" || { echo "SMOKE FAILURES"; exit 1; }
