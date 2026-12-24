#!/usr/bin/env python3
"""leftovers.py — report work a session left uncommitted. Never touches it.

The SessionEnd hook commits only journal/ (and, in auto_push projects, _meta/
and NOTES.md). Anything else a session forgets stays in the working tree with
nothing to say so. This helper notices it; it never stages, commits, stashes,
moves or deletes anything, and it reads the tree without taking git's index
lock.

  leftovers.py start <root> <session_id>
      Snapshot what is already uncommitted, so the end of the session can
      tell its own leftovers from older ones and from files that scheduled
      jobs rewrite. Prints a short notice when an earlier session left
      something that has not been shown yet (or weekly while it stays).
  leftovers.py end <root> <session_id> [--auto-push] [--transcript PATH]
      Record what this session left behind. Prints a fragment for the
      journal line, or nothing.

Attribution: a path counts as this session's when it is uncommitted now and
was clean at session start or has changed since. Without a snapshot (the
session started before this existed) the transcript's first timestamp stands
in for the start time; without either, nothing is attributed.

Stays quiet for: a clean tree, an experiment with `status: running`, the
hook's and scheduled jobs' own files (journal/, _meta/log.md, _meta/*.log),
and any repo where another live Claude session has its working directory.

State lives in the repo's git dir (never tracked): claude-leftovers.json and
claude-sessions/<id>.json. The dashboard reads the former.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

GIT = os.environ.get("LEFTOVERS_GIT", "git")
REMIND_S = 7 * 86400          # repeat an unchanged note at most weekly
SNAP_MAX_AGE_S = 7 * 86400    # snapshots of sessions that never ended
LIST_CAP = 5
ALWAYS_SKIP = re.compile(r"^(journal(/|$)|_meta/log\.md$|_meta/[^/]*\.log$)")
AUTO_PUSH_SKIP = re.compile(r"^(_meta(/|$)|NOTES\.md$)")


def git(root: Path, *args: str) -> str:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    return subprocess.run([GIT, "-C", str(root), *args], capture_output=True,
                          text=True, env=env, timeout=8, check=True).stdout


def dirty(root: Path, auto_push: bool) -> dict[str, dict]:
    """Uncommitted paths worth reporting: modified, staged or untracked."""
    out = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal")
    items, parts, i = {}, out.split("\0"), 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if len(rec) < 4:
            continue
        code, path = rec[:2], rec[3:]
        if code[0] in "RC":     # rename/copy: the next field is the old path
            i += 1
        path = path.rstrip("/")
        if ALWAYS_SKIP.match(path) or (auto_push and AUTO_PUSH_SKIP.match(path)):
            continue
        try:
            mtime = (root / path).stat().st_mtime
        except OSError:
            mtime = None        # deleted
        items[path] = {"code": code, "mtime": mtime}
    return items


def experiment_running(root: Path) -> bool:
    for readme in root.glob("experiments/*/README.md"):
        try:
            text = readme.read_text(errors="replace")
        except OSError:
            continue
        m = re.match(r"---\n(.*?)\n---", text, re.S)
        if m and re.search(r"^status:\s*running", m.group(1), re.M):
            return True
    return False


def other_session_here(root: Path) -> bool:
    """Another live Claude Code process whose working directory is in root."""
    mine, pid = set(), os.getpid()
    while pid > 1:
        mine.add(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    rootp = str(root.resolve())
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) in mine:
            continue
        try:
            argv0 = (p / "cmdline").read_bytes().split(b"\0", 1)[0].decode(errors="replace")
            if not (os.path.basename(argv0) == "claude" or "/claude/versions/" in argv0):
                continue
            cwd = os.readlink(p / "cwd")
        except OSError:
            continue
        if cwd == rootp or cwd.startswith(rootp + "/"):
            return True
    return False


def gitdir(root: Path) -> Path:
    d = Path(git(root, "rev-parse", "--git-dir").strip())
    return d if d.is_absolute() else root / d


def load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def save(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True))
    tmp.replace(p)


def ago(t: float, now: float) -> str:
    s = max(0, now - t)
    return f"{s / 86400:.0f}d" if s >= 86400 else f"{s / 3600:.0f}h" if s >= 3600 else f"{s / 60:.0f}m"


def transcript_start(path: str | None) -> float | None:
    try:
        with open(path) as f:
            for _, line in zip(range(50), f):
                ts = json.loads(line).get("timestamp")
                if ts:
                    return calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except (OSError, ValueError, TypeError):
        pass
    return None


def prune(state: dict, cur: dict) -> None:
    state["entries"] = {p: e for p, e in state.get("entries", {}).items() if p in cur}


def cmd_start(root: Path, sid: str) -> str:
    gd, now = gitdir(root), time.time()
    snaps = gd / "claude-sessions"
    if snaps.is_dir():
        for f in snaps.glob("*.json"):
            try:
                if now - f.stat().st_mtime > SNAP_MAX_AGE_S:
                    f.unlink()
            except OSError:
                pass
    cur = dirty(root, auto_push=False)
    snap = snaps / f"{sid}.json"
    if sid and not snap.exists():     # resume/compact re-fire: keep the first
        save(snap, {"t": now, "dirty": {p: e["mtime"] for p, e in cur.items()}})
    sf = gd / "claude-leftovers.json"
    state = load(sf, None)
    if not state:
        return ""
    prune(state, cur)
    if not state["entries"]:
        sf.unlink(missing_ok=True)
        return ""
    due = state.get("shown_at", 0) < state.get("noted_at", 0) or now - state.get("shown_at", 0) >= REMIND_S
    if not due or other_session_here(root):
        save(sf, state)
        return ""
    ents = sorted(state["entries"].items(), key=lambda kv: kv[1]["first_seen"])
    oldest = ents[0][1]
    names = ", ".join(p for p, _ in ents[:LIST_CAP])
    more = f" (+{len(ents) - LIST_CAP} more)" if len(ents) > LIST_CAP else ""
    state["shown_at"] = now
    save(sf, state)
    return (f"# Left uncommitted by an earlier session\n"
            f"{len(ents)} path(s), oldest from {ago(oldest['first_seen'], now)} ago "
            f"(session {oldest['session'][:8]}): {names}{more}.\n"
            f"Commit what belongs (by path) and delete what doesn't; this note "
            f"clears itself once they are gone.\n")


def cmd_end(root: Path, sid: str, auto_push: bool, transcript: str | None) -> str:
    gd, now = gitdir(root), time.time()
    snapf = gd / "claude-sessions" / f"{sid}.json"
    snap = load(snapf, None)
    snapf.unlink(missing_ok=True)
    if experiment_running(root):
        return ""
    cur = dirty(root, auto_push)
    sf = gd / "claude-leftovers.json"
    state = load(sf, {}) or {}
    prune(state, cur)
    start = (snap or {}).get("t") or transcript_start(transcript)
    before = (snap or {}).get("dirty")
    new = {}
    if start:
        for p, e in cur.items():
            if p in state["entries"]:
                continue
            if before is not None:
                mine = p not in before or (e["mtime"] or 0) > (before[p] or 0)
            else:
                mine = e["mtime"] is not None and e["mtime"] >= start
            if mine:
                new[p] = {"code": e["code"], "first_seen": e["mtime"] or now, "session": sid or "unknown"}
    quiet = other_session_here(root)
    note = ""
    if new:
        state["entries"].update(new)
        state["noted_at"] = now
        if not quiet:
            oldest = min(e["first_seen"] for e in new.values())
            note = f"left_uncommitted={len(new)} oldest={ago(oldest, now)} (listed at next session start)"
    elif state["entries"] and now - max(state.get("noted_at", 0), state.get("reminded_at", 0)) >= REMIND_S:
        state["reminded_at"] = now
        if not quiet:
            note = f"still_uncommitted={len(state['entries'])} (listed at next session start)"
    if state["entries"]:
        save(sf, state)
    else:
        sf.unlink(missing_ok=True)
    return note


def main(argv: list[str]) -> int:
    try:
        cmd, root, sid = argv[1], Path(argv[2]), argv[3]
        if cmd == "start":
            out = cmd_start(root, sid)
        else:
            t = argv[argv.index("--transcript") + 1] if "--transcript" in argv else None
            out = cmd_end(root, sid, "--auto-push" in argv, t)
        if out:
            sys.stdout.write(out)
    except Exception:       # a reporter must never fail the session
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
