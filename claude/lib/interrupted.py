#!/usr/bin/env python3
"""interrupted.py — what an unclean stop of the machine cut short. Reports; never repairs.

  interrupted.py scan
      Run by claude-blackbox once after a boot that followed a hard stop
      (docs/decisions/0005). Reads the outage record it wrote and leaves
      interrupted.json and interrupted.md beside it: the jobs that were running,
      files written just before the stop that are empty or end in zero bytes, and
      git lock files left from the day before it. Restarts, edits and deletes nothing.
  interrupted.py notice [DIR]
      Run by the SessionStart hook. A few lines for a session in DIR, or nothing:
      no recent hard stop, a record that is missing or unreadable, a project
      already acknowledged, or a stop more than a week old.
  interrupted.py ack [DIR | --all]
      This project (or every one) has been checked; stop the notice there.

Why files are checked: a program can write a checkpoint, rename it into place and move
its bookmark on, all before the disk has the data. After a power cut the newest
checkpoint is then empty, or the log ends in zeros, while everything looks finished.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
STATE = Path(os.environ.get("BLACKBOX_STATE") or HOME / ".claude/state/blackbox")
DB = Path(os.environ.get("INTERRUPTED_DB") or HOME / ".claude/state.db")
EXPIRE_S = 7 * 86400
WINDOW_S = 15 * 60            # files written this long before the stop are looked at
SCAN_S = 240                  # give up walking after this; the record says so
TAIL = 4096
LIST_CAP = 5
SKIP_DIRS = {"node_modules", ".venv", "venv", "__pycache__", ".cache", "lost+found"}
EMPTY_OK = re.compile(r"(\.lock|\.pid|\.gitkeep|\.err|\.log|^__init__\.py|^\.[^/]*)$")


def read(name: str) -> dict:
    try:
        d = json.loads((STATE / name).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write(name: str, text: str) -> None:
    tmp = STATE / f"{name}.{os.getpid()}.tmp"
    with tmp.open("w") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(STATE / name)


def project_of(d: str | Path) -> str | None:
    """The main checkout that DIR belongs to; a worktree counts as its repo."""
    p = Path(d).resolve()
    for q in (p, *p.parents):
        g = q / ".git"
        if g.is_dir():
            return str(q)
        if g.is_file():       # worktree: "gitdir: <main>/.git/worktrees/<name>"
            m = re.match(r"gitdir: (.+)/\.git/worktrees/", g.read_text(errors="replace"))
            return str(Path(m[1]).resolve()) if m else str(q)
    return None


def when(t: float, fmt: str = "%a %b %d %H:%M") -> str:
    tz = os.environ.get("BLACKBOX_TZ")
    if not tz:
        try:
            m = re.search(r"^BLACKBOX_TZ=[\"']?([\w/+-]+)", (HOME / ".claude/.env").read_text(), re.M)
            tz = m[1] if m else None
        except OSError:
            pass
    try:
        from zoneinfo import ZoneInfo
        d = datetime.fromtimestamp(t, ZoneInfo(tz)) if tz else datetime.fromtimestamp(t).astimezone()
    except Exception:
        d = datetime.fromtimestamp(t, timezone.utc)
    return d.strftime(fmt + " %Z")


# --- scan -----------------------------------------------------------------

def job_details(unit: str, cwd: str | None = None) -> dict:
    """Where a job ran and what it ran: from the launcher's record, its last sample, or its unit file."""
    out = {"unit": unit, "cwd": cwd, "command": None, "scheduled": False}
    try:
        with sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5) as c:
            r = c.execute("SELECT cwd, command FROM job_declared WHERE unit = ?", (unit + ".service",)).fetchone()
        if r:
            out["cwd"], out["command"] = cwd or r[0], r[1]
    except sqlite3.Error:
        pass
    if not out["command"]:
        try:
            p = subprocess.run(["systemctl", "--user", "show", unit + ".service", "-p", "WorkingDirectory", "-p", "TriggeredBy"],
                               capture_output=True, text=True, timeout=10).stdout
            kv = dict(x.split("=", 1) for x in p.splitlines() if "=" in x)
            out["cwd"] = out["cwd"] or kv.get("WorkingDirectory") or None
            out["scheduled"] = ".timer" in kv.get("TriggeredBy", "")
        except (OSError, subprocess.TimeoutExpired):
            pass
    out["project"] = project_of(out["cwd"]) if out["cwd"] and Path(out["cwd"]).is_dir() else None
    return out


def damage(p: str, size: int) -> str | None:
    if size == 0:
        return None if EMPTY_OK.search(os.path.basename(p)) else "empty"
    try:
        with open(p, "rb") as f:
            f.seek(max(0, size - TAIL))
            tail = f.read(TAIL)
    except OSError:
        return None
    n = len(tail) - len(tail.rstrip(b"\0"))
    if n == len(tail) and size > 16:
        return "ends in zero bytes"
    # A text file never ends in a run of zeros; a binary one may.
    return "ends in zero bytes" if n >= 8 and b"\0" not in tail[:len(tail) - n] else None


def walk(root: Path, down: float, up: float) -> tuple[list, list, bool]:
    files, locks, uid, deadline = [], [], os.getuid(), time.time() + SCAN_S
    for d, dirs, names in os.walk(root, onerror=lambda e: None):
        if time.time() > deadline:
            return files, locks, False
        in_git = "/.git" in d + "/"
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not (in_git and x in ("objects", "logs", "hooks"))]
        for n in names:
            if in_git and not n.endswith(".lock"):
                continue
            p = os.path.join(d, n)
            try:
                s = os.lstat(p)
            except OSError:
                continue
            if s.st_uid != uid or not os.path.isfile(p) or os.path.islink(p):
                continue
            if in_git:
                if down - 86400 <= s.st_mtime < up:      # older ones are not from this stop
                    locks.append({"path": p, "project": project_of(d.split("/.git")[0])})
            elif down - WINDOW_S <= s.st_mtime <= down + 60:
                what = damage(p, s.st_size)
                if what:
                    files.append({"path": p, "what": what, "size": s.st_size, "written": s.st_mtime,
                                  "project": project_of(d)})
    return files, locks, True


def scan(root: Path) -> int:
    o = read("outage.json")
    if not isinstance(o.get("down"), (int, float)) or not isinstance(o.get("up"), (int, float)):
        print("no outage record; nothing to do")
        return 0
    cwds = (o.get("last") or {}).get("jobs") or {}
    jobs = [job_details(u, cwds.get(u) if isinstance(cwds, dict) else None) for u in o.get("running") or []]
    files, locks, complete = walk(root.resolve(), o["down"], o["up"])
    rec = {"down": o["down"], "up": o["up"], "scanned": time.time(), "root": str(root), "complete": complete,
           "jobs": jobs, "files": files, "locks": locks}
    write("interrupted.json", json.dumps(rec, indent=1))
    write("interrupted.md", render(rec))
    print(f"{len(jobs)} job(s), {len(files)} damaged file(s), {len(locks)} git lock(s)")
    return 0


def render(r: dict) -> str:
    out = [f"# Interrupted work: the server stopped {when(r['down'])}, back {when(r['up'])}", "",
           "It stopped without a shutdown. This is a report: nothing was restarted, changed or deleted.",
           "Whoever owns a project checks and restarts its own work.", "", "## Jobs that were running", ""]
    for j in r["jobs"]:
        out += [f"- **{j['unit']}** in `{j['cwd'] or 'unknown'}`"
                + (" (on a timer: runs again by itself, unless a check below says otherwise)" if j["scheduled"] else "")]
        if j["command"]:
            out.append(f"  - command: `{j['command']}`")
    out += [] if r["jobs"] else ["- none recorded"]
    out += ["", "## Files written just before the stop that look damaged", ""]
    out += [f"- `{f['path']}`: {f['what']} ({f['size']:,} bytes, written {when(f['written'], '%H:%M:%S')})" for f in r["files"]] or ["- none found"]
    out += ["", "## Git locks left behind", ""] + ([f"- `{x['path']}`" for x in r["locks"]] or ["- none found"])
    out += ["", "## Before restarting anything", "",
            "1. Load the newest checkpoint. If it is empty or fails, set it aside and use the one before.",
            "2. Compare any saved bookmark or counter with the rows really on disk; it can be ahead of them.",
            "3. A job that has gone is not a job that finished. Look for its own end marker.",
            "4. Check that nothing already restarted it, then check headroom. One heavy job at a time.",
            "5. When the project is in order: `python3 ~/.claude/lib/interrupted.py ack` inside it.", ""]
    if not r["complete"]:
        out += [f"The file check ran out of time; it covered only part of `{r['root']}`.", ""]
    return "\n".join(out)


# --- notice and ack -------------------------------------------------------

def notice(d: str) -> int:
    r, acks = read("interrupted.json"), read("interrupted-ack.json")
    if not isinstance(r.get("up"), (int, float)) or not isinstance(r.get("down"), (int, float)):
        return 0
    if not 0 <= time.time() - r["up"] < EXPIRE_S:
        return 0
    done = acks.get("projects", {}) if acks.get("up") == r["up"] else {}
    me = project_of(d)
    if "*" in done or me in done:
        return 0
    head = f"The server stopped without a shutdown {when(r['down'])} (back {when(r['up'], '%H:%M')})."
    path = STATE / "interrupted.md"
    if not me:                    # not in a project: one line is enough
        print(f"{head} Before restarting earlier work, read {path}.\n")
        return 0
    mine = [f"job {j['unit']} was running" for j in r.get("jobs") or [] if j.get("project") == me]
    mine += [f"{f['path']}: {f['what']}" for f in r.get("files") or [] if f.get("project") == me]
    stray = sum(1 for f in r.get("files") or [] if not f.get("project"))
    if mine and stray:            # data often lives outside the repo that writes it
        mine.append(f"{stray} damaged file(s) outside any repository; may be this project's data, see the details")
    mine += [f"{x['path']}: left-over git lock" for x in r.get("locks") or [] if x.get("project") == me]
    print(f"# {head}")
    if mine:
        print("Cut short in this project (check before starting or resuming runs):")
        print("\n".join(f"- {m}" for m in mine[:LIST_CAP]))
        if len(mine) > LIST_CAP:
            print(f"- and {len(mine) - LIST_CAP} more")
    else:
        print("Nothing was found cut short in this project. Check any long run you left going before relying on it.")
    print(f"Details and what to check: {path}. When this project is in order: python3 ~/.claude/lib/interrupted.py ack\n")
    return 0


def ack(d: str, everything: bool) -> int:
    r = read("interrupted.json")
    key = "*" if everything else project_of(d)
    if not r.get("up") or not key:
        print("nothing to acknowledge" if not r.get("up") else "not inside a project; use --all to clear it everywhere")
        return 1
    a = read("interrupted-ack.json")
    if a.get("up") != r["up"]:
        a = {"up": r["up"], "projects": {}}
    a.setdefault("projects", {})[key] = time.time()
    write("interrupted-ack.json", json.dumps(a))
    print("acknowledged for every project" if everything else f"acknowledged for {key}")
    return 0


def main(argv: list[str]) -> int:
    cmd, rest = (argv[0] if argv else ""), argv[1:]
    if cmd == "scan":
        return scan(Path(rest[0]) if rest else Path(os.environ.get("DISK_MONITOR_PATH") or HOME / "projects"))
    if cmd == "notice":
        try:                      # a broken record must never disturb a session
            return notice(rest[0] if rest else os.getcwd())
        except Exception:
            return 0
    if cmd == "ack":
        return ack(next((x for x in rest if x != "--all"), os.getcwd()), "--all" in rest)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
