"""Black box: evidence that survives a hard stop, and a page when the box or its DNS fails.

`claude-coordinator-blackbox run` is one small long-running user service (decision 0004):

- every 10 s: a sample (temperatures, memory, pressure, load, GPU) plus three network probes,
  appended to ~/.claude/state/blackbox/YYYY-MM-DD.jsonl and fsynced, so the last line before a
  power cut is at most ~10 s old. 14 days are kept.
- once per boot: if the previous boot did not end in an orderly shutdown, one page saying when it
  went down, for how long, and what was running; and a report of the work it cut short
  (claude/lib/interrupted.py, decision 0005), which sessions are shown until it is cleared.
- when DNS or the internet stays broken for a minute: one page, and one on recovery. It alerts
  only; restarting the resolver needs root.
- if HEARTBEAT_URL is set in ~/.claude/.env: a ping a minute to an outside monitor, which raises
  the alarm when the pings stop. Unset, nothing is sent. Re-read live; no restart needed.

The probes tell "names do not resolve" from "no internet": the resolver is asked for a name it
has cached (is it answering?) and, once a minute, for one whose answer has expired (are its
upstreams?), and one TCP connection goes to a literal address (is the internet up without names?).
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import socket
import sqlite3
import struct
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil

from . import DB_PATH

STATE = Path.home() / ".claude" / "state" / "blackbox"
ENV_FILE = Path.home() / ".claude" / ".env"
EVERY_S = 10
KEEP_DAYS = 14
BAD_S = 60                  # broken this long before anyone is paged
OUTAGE_SHOWN_DAYS = 7       # dashboard
INTERNET_PROBE = ("1.1.1.1", 443)
SHORT_LIVED = "api.github.com"      # published with a 60 s lifetime
INTERRUPTED = Path(__file__).resolve().parents[2] / "claude" / "lib" / "interrupted.py"
DOH = "https://1.1.1.2/dns-query"   # finds the notification server when our own DNS is the fault
ORDERLY = re.compile(r"^(Shutting down\.|Reached target (reboot|poweroff|halt|kexec)\.target)")


def _env() -> dict:
    """~/.claude/.env, read each time so an edit takes effect without a restart."""
    out = {}
    try:
        for line in ENV_FILE.read_text().splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Z_0-9]+)=(.*)", line)
            if m:
                out[m[1]] = m[2].strip().strip("\"'")
    except OSError:
        pass
    return {**out, **{k: os.environ[k] for k in ("NTFY_TOPIC", "NTFY_URL", "HEARTBEAT_URL", "BLACKBOX_DNS")
                      if k in os.environ}}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local(t: float, fmt: str = "%a %H:%M") -> str:
    env_tz = _env().get("BLACKBOX_TZ")
    if env_tz:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(t, ZoneInfo(env_tz)).strftime(fmt + " %Z")
    return datetime.fromtimestamp(t).astimezone().strftime(fmt + " %Z")


def _span(seconds: float) -> str:
    m = max(1, round(seconds / 60))
    return f"{m} min" if m < 120 else f"{m // 60} h {m % 60} min"


# --- probes ---------------------------------------------------------------

def dns_server() -> str | None:
    """The resolver this box is configured to use (not the local stub in front of it)."""
    if _env().get("BLACKBOX_DNS"):
        return _env()["BLACKBOX_DNS"]
    for f in ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf"):
        try:
            m = re.search(r"^nameserver\s+([\d.]+)", Path(f).read_text(), re.M)
        except OSError:
            continue
        if m:
            return m[1]
    return None


def ask(server: str, name: str, timeout: float = 1.5, port: int = 53) -> tuple[int | None, float]:
    """One A query over UDP -> (rcode, ms); rcode None when nothing came back."""
    qid = random.randrange(65536)
    q = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    q += b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0\0\1\0\1"
    t = time.monotonic()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        try:
            s.sendto(q, (server, port))
            while True:
                d = s.recv(4096)
                if len(d) > 3 and d[:2] == q[:2]:
                    return d[3] & 15, (time.monotonic() - t) * 1000
        except OSError:
            return None, (time.monotonic() - t) * 1000


_upstream: dict = {"ms": None, "at": 0.0}


def probe_net(server: str | None, port: int = 53) -> dict:
    out: dict = {}
    if server:
        rc, ms = ask(server, "example.com", port=port)
        out["dns_ms"] = round(ms, 1) if rc == 0 else None
        # A name that expires from the resolver's cache every minute, so the answer needs the upstreams.
        # One fixed name: made-up ones look like a DNS tunnel to a network monitor. After a failure it
        # asks every time, so one lost packet is not mistaken for a lasting fault.
        if _upstream["ms"] is None or time.time() - _upstream["at"] >= 60:
            rc, ms = ask(server, SHORT_LIVED, 3, port)
            _upstream.update(ms=round(ms, 1) if rc in (0, 3) else None, at=time.time())
        out["upstream_ms"] = _upstream["ms"]
    t = time.monotonic()
    try:
        socket.create_connection(INTERNET_PROBE, timeout=3).close()
        out["internet_ms"] = round((time.monotonic() - t) * 1000, 1)
    except OSError:
        out["internet_ms"] = None
    return out


def verdict(net: dict) -> str:
    """ok | dns (resolver silent) | upstream (resolver up, cannot look up new names) | internet"""
    if net.get("internet_ms") is None and net.get("upstream_ms", 0) is None:
        return "internet"
    if "dns_ms" in net and net["dns_ms"] is None:
        return "dns"
    if "upstream_ms" in net and net["upstream_ms"] is None:
        return "upstream"
    return "ok"


# --- samples --------------------------------------------------------------

def _pressure(kind: str) -> float | None:
    try:
        return float(re.search(r"some avg10=([\d.]+)", Path(f"/proc/pressure/{kind}").read_text())[1])
    except (OSError, TypeError):
        return None


def sample() -> dict:
    from .poller import _sample_gpu
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    try:
        temps = {k: max(x.current for x in v) for k, v in psutil.sensors_temperatures().items() if v}
    except Exception:
        temps = {}
    gpu = _sample_gpu()
    return {"load1": round(os.getloadavg()[0], 2), "mem_avail_gb": round(vm.available / 2**30, 1),
            "swap_used_gb": round(sw.used / 2**30, 1),
            "psi": {k: _pressure(k) for k in ("cpu", "memory", "io")}, "temp_c": temps,
            "gpu": {k: gpu.get(f"gpu_{k}") for k in ("temp_c", "power_w", "util_pct")} if gpu else None}


def append(rec: dict, now: float) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    f = STATE / (_iso(now)[:10] + ".jsonl")
    new = not f.exists()
    with f.open("a") as fh:
        fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    if new:
        cutoff = _iso(now - KEEP_DAYS * 86400)[:10]
        for old in STATE.glob("????-??-??.jsonl"):
            if old.stem < cutoff:
                old.unlink()


def _write(name: str, data: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATE / (name + ".tmp")
    with tmp.open("w") as fh:
        json.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(STATE / name)


def _read(name: str) -> dict:
    try:
        return json.loads((STATE / name).read_text())
    except (OSError, ValueError):
        return {}


def last_sample(before: float) -> dict | None:
    """The newest intact record earlier than `before`. A cut can leave a torn or zero-filled line."""
    for f in sorted(STATE.glob("????-??-??.jsonl"), reverse=True)[:3]:
        for line in reversed(f.read_text(errors="replace").splitlines()):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("t", before) < before:
                return r
    return None


# --- sending --------------------------------------------------------------

def _curl(*args: str) -> bool:
    """Ordinary DNS first; if that fails, look the server up over HTTPS at a literal address."""
    for extra in ([], ["--doh-url", DOH]):
        try:
            if subprocess.run(["curl", "-fsS", "-o", "/dev/null", "-m", "12", *extra, *args],
                              capture_output=True, timeout=20).returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    return False


def notify(title: str, body: str, priority: str = "high") -> bool:
    env = _env()
    print(f"{title}: {body}", flush=True)
    if not env.get("NTFY_TOPIC"):
        return True
    return _curl("-H", f"Title: {title}", "-H", f"Priority: {priority}", "-d", body,
                 f"{env.get('NTFY_URL') or 'https://ntfy.sh'}/{env['NTFY_TOPIC']}")


def heartbeat(state: str) -> None:
    url = _env().get("HEARTBEAT_URL")
    if url and state != "internet":
        # A failing resolver is reported at once; a dead box or line is noticed by the silence.
        _curl("--data-raw", state, url.rstrip("/") + ("" if state == "ok" else "/fail"))


# --- the previous boot ----------------------------------------------------

def _journal(*args: str) -> str:
    try:
        return subprocess.run(["journalctl", "--no-pager", "-q", *args], capture_output=True, text=True,
                              errors="replace", timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _units(sql: str, *args: str) -> list[str]:
    try:
        with sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=2) as c:
            return sorted(r[0].removesuffix(".service") for r in c.execute(sql, args))
    except sqlite3.Error:
        return []


_cwd: dict[str, str] = {}


def _running_now() -> dict[str, str]:
    """{unit: working directory}. Asked of systemd once per unit: after a crash it no longer knows."""
    now = _units("SELECT DISTINCT unit FROM job_runs WHERE result = 'running'")
    for u in now:
        if u not in _cwd:
            try:
                _cwd[u] = subprocess.run(["systemctl", "--user", "show", u + ".service", "-p", "WorkingDirectory", "--value"],
                                         capture_output=True, text=True, timeout=5).stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                _cwd[u] = ""
    for u in set(_cwd) - set(now):
        del _cwd[u]
    return dict(_cwd)


def _running_at(t: float) -> list[str]:
    return _units("SELECT DISTINCT unit FROM job_samples WHERE timestamp BETWEEN ? AND ?", _iso(t - 90), _iso(t + 5))


def previous_outage() -> dict | None:
    """What happened if the previous boot ended without a shutdown; None if it was orderly or unknown."""
    tail = _journal("-b", "-1", "-t", "systemd", "-n", "60", "-o", "cat")
    if not tail or any(ORDERLY.match(x) for x in tail.splitlines()):
        return None
    try:
        down = int(json.loads(_journal("-b", "-1", "-n", "1", "-o", "json"))["__REALTIME_TIMESTAMP"]) / 1e6
    except (ValueError, KeyError):
        return None
    up = psutil.boot_time()
    last = last_sample(up)
    if last and down < last["t"]:
        down = last["t"]
    m = re.search(r"Previous system reset reason \[\w+\]: (.*)", _journal("-k", "-b", "0", "-o", "cat"))
    last = last if last and down - last["t"] < 300 else None
    # The fsynced sample as well as the ledger, whose own last rows may not have reached the disk.
    running = sorted(set(_running_at(down)) | set((last or {}).get("jobs") or []))
    return {"down": down, "up": up, "running": running, "reason": m[1] if m else None, "last": last}


def outage_text(o: dict) -> str:
    s = f"Stopped without a shutdown at {_local(o['down'])}, back {_local(o['up'])}: down {_span(o['up'] - o['down'])}."
    s += f" Interrupted: {', '.join(o['running'][:5])}." if o["running"] else " No tracked job was running."
    if o["last"]:
        r = o["last"]
        s += (f" Last sample: load {r.get('load1')}, {r.get('mem_avail_gb')} GB free, hottest "
              f"{max((r.get('temp_c') or {'': 0}).values()):.0f}C, network {r.get('net')}.")
    if o["reason"]:
        s += f" Firmware's reset reason: {o['reason']}."
    return s


_reporting = False


def _report_interrupted() -> None:
    """Started, not awaited: it walks the project tree, and the recorder must keep recording."""
    global _reporting
    if _reporting or _read("interrupted.json").get("down") == _read("outage.json").get("down"):
        return
    _reporting = True
    subprocess.Popen(["nice", "-n", "19", "python3", str(INTERRUPTED), "scan"], start_new_session=True)


def boot_check(send=notify) -> bool:
    """Page once per unclean stop. True when there is nothing left to do for this boot."""
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    seen = _read("boot.json")
    if seen.get("boot") == boot:
        if seen.get("unclean"):
            _report_interrupted()       # again only if an earlier one was cut off itself
        return True
    o = previous_outage()
    if o:
        _write("outage.json", o)
        _report_interrupted()
        if not send(f"{socket.gethostname().split('.')[0]} went down hard", outage_text(o)):
            return False
    _write("boot.json", {"boot": boot, "unclean": bool(o)})
    return True


# --- network incidents ----------------------------------------------------

WHAT = {"dns": "Home DNS is not answering. Web pages will fail on every device that uses it; the internet itself is up.",
        "upstream": "Home DNS answers but cannot look up new names. Pages will fail; the internet itself is up.",
        "internet": "No internet from the server."}


class Incidents:
    """One page when a fault has lasted BAD_S, one when it clears. Undelivered pages are retried."""

    def __init__(self, send=notify):
        self.send, self.since, self.kind, self.paged, self.retry = send, None, "ok", False, 0.0

    def step(self, state: str, now: float) -> None:
        if state == "ok":
            if self.since and now - self.since >= BAD_S:
                self.send("Home network recovered",
                          f"{WHAT[self.kind]} It lasted from {_local(self.since)} for {_span(now - self.since)}.", "default")
            if self.since:
                _write("incident.json", {})
            self.since, self.kind, self.paged = None, "ok", False
            return
        if self.since is None:
            self.since = now
        self.kind = state
        if now - self.since >= BAD_S and not self.paged and now >= self.retry:
            _write("incident.json", {"since": self.since, "kind": state})
            self.paged = self.send("Home network problem", f"{WHAT[state]} Since {_local(self.since)}.")
            self.retry = now + 60


def attention() -> list[dict]:
    """Lines for the dashboard's Needs-attention list."""
    out, now = [], time.time()
    o, i = _read("outage.json"), _read("incident.json")
    if o and now - o["up"] < OUTAGE_SHOWN_DAYS * 86400:
        out.append({"what": f"server stopped without a shutdown {_local(o['down'], '%b %d %H:%M')}, down {_span(o['up'] - o['down'])}",
                    "where": "interrupted: " + (", ".join(o["running"]) or "nothing tracked"), "url": None})
    if i.get("since"):
        out.append({"what": WHAT[i["kind"]], "where": f"since {_local(i['since'])}", "url": None})
    r = last_sample(now + 1)
    if r and now - r["t"] > 300:
        out.append({"what": f"black-box recorder silent for {_span(now - r['t'])}",
                    "where": "systemctl --user status claude-blackbox", "url": None})
    return out


def run() -> None:
    booted, beat, inc = False, 0.0, Incidents()
    while True:
        now = time.time()
        rec: dict = {"t": round(now, 1), "at": _iso(now)}
        for part in (sample, lambda: {"jobs": _running_now()}, lambda: probe_net(dns_server())):
            try:
                rec.update(part())
            except Exception as e:          # a sensor or driver fault must not stop the recorder
                rec["error"] = repr(e)[:200]
        rec["net"] = verdict(rec)
        try:
            append(rec, now)
            inc.step(rec["net"], now)
            if now - beat >= 60:
                beat = now
                heartbeat(rec["net"])
                booted = booted or boot_check()
        except Exception as e:
            print(f"blackbox: {e!r}", flush=True)
        time.sleep(max(1.0, EVERY_S - (time.time() - now)))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("cmd", choices=["run", "once", "outage"],
                   help="run: the service · once: print one sample · outage: print the last unclean stop, send nothing")
    a = p.parse_args()
    if a.cmd == "run":
        run()
    elif a.cmd == "once":
        r = {**sample(), **probe_net(dns_server())}
        print(json.dumps({**r, "net": verdict(r)}, indent=1))
    else:
        o = previous_outage()
        print(outage_text(o) if o else "the previous boot ended in an orderly shutdown (or left no journal)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
