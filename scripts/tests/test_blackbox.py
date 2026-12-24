"""The black box: probes, incident paging, and telling a hard stop from a reboot (decision 0004).
No network, no journal: a fake resolver on localhost and stubbed journal text.

Run:  ~/claude-system/coordinator/.venv/bin/python scripts/tests/test_blackbox.py
"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "coordinator"))
from coordinator import blackbox as bb  # noqa: E402

bb.STATE = Path(tempfile.mkdtemp())
bb.ENV_FILE = bb.STATE / "env"


def resolver(rcode_for):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0))

    def loop():
        while True:
            d, a = s.recvfrom(512)
            rc = rcode_for(d)
            if rc is not None:
                s.sendto(d[:2] + bytes([0x81, 0x80 | rc]) + d[4:], a)
    threading.Thread(target=loop, daemon=True).start()
    return s.getsockname()[1]


def test_probe_tells_the_faults_apart():
    real, bb.INTERNET_PROBE = bb.INTERNET_PROBE, None
    web = socket.socket(); web.bind(("127.0.0.1", 0)); web.listen(5)
    dead = socket.socket(); dead.bind(("127.0.0.1", 0)); port_dead = dead.getsockname()[1]; dead.close()
    cached = lambda d: d[12] == 7                       # b"\x07example": example.com, the cached one
    up, down = web.getsockname(), ("127.0.0.1", port_dead)
    for rc, net, want in ((lambda d: 0 if cached(d) else 3, up, "ok"), (lambda d: None, up, "dns"),
                          (lambda d: 0 if cached(d) else 2, up, "upstream"), (lambda d: 0 if cached(d) else 2, down, "internet"),
                          (lambda d: 0 if cached(d) else 3, down, "ok")):     # one literal address unreachable is not an outage
        bb.INTERNET_PROBE = net; bb._upstream.update(ms=None)
        assert bb.verdict(bb.probe_net("127.0.0.1", resolver(rc))) == want, want
    bb.INTERNET_PROBE = real


def test_one_page_per_incident_and_one_on_recovery():
    sent, ok = [], [False, True, True]
    inc = bb.Incidents(lambda t, b, p="high": (sent.append(t), ok.pop(0) if ok else True)[1])
    inc.step("dns", 0); inc.step("ok", 30)
    assert sent == []                                   # a blip pages nobody
    for t in range(100, 400, 10):
        inc.step("dns", t)
    assert sent == ["Home network problem"] * 2         # first try undelivered, retried once, then quiet
    assert "DNS" in bb.attention()[0]["what"]
    inc.step("ok", 400)
    assert sent[-1] == "Home network recovered" and len(sent) == 3
    assert not any("DNS" in a["what"] for a in bb.attention())


def journal(tail, down):
    def f(*a):
        if "-k" in a:
            return "x86/amd: Previous system reset reason [0x1]: test reason\n"
        return json.dumps({"__REALTIME_TIMESTAMP": str(int(down * 1e6))}) if "json" in a else tail
    return f


def test_hard_stop_pages_once_and_a_reboot_does_not():
    real, sent = bb._journal, []
    up = bb.psutil.boot_time()
    bb._running_at = lambda t: ["train-x"]
    scans, popen = [], bb.subprocess.Popen
    bb.subprocess.Popen = lambda *a, **k: scans.append(a[0])
    bb.append({"t": up - 5765, "jobs": {"train-y": "/w"}}, up - 5765)
    send = lambda t, b, p="high": (sent.append(b), True)[1]
    for tail in ("Reached target reboot.target - System Reboot.\nShutting down.\n", ""):
        (bb.STATE / "boot.json").unlink(missing_ok=True)
        bb._journal = journal(tail, up - 3600)
        assert bb.boot_check(send) and sent == [] and scans == []
    (bb.STATE / "boot.json").unlink()
    bb._journal = journal("Finished some.service - Shutting down is not what this line says.\n", up - 5760)
    assert not bb.boot_check(lambda *a: False)          # undelivered: try again
    assert bb.boot_check(send) and bb.boot_check(send) and len(sent) == 1
    bb.subprocess.Popen = popen
    assert "down 96 min" in sent[0] and "train-x" in sent[0] and "test reason" in sent[0]
    assert "train-y" in sent[0]                         # known only from the fsynced sample
    assert len(scans) == 1 and scans[0][-1] == "scan" and Path(scans[0][-2]).exists()   # one report, though the page was retried
    bb._journal = real


def test_last_sample_survives_a_torn_file():
    now = time.time()
    bb.append({"t": now - 20, "net": "ok"}, now); bb.append({"t": now - 10, "net": "dns"}, now)
    f = next(bb.STATE.glob("????-??-??.jsonl"))
    with f.open("ab") as fh:
        fh.write(b'{"t": 17981' + b"\0" * 300 + b"\n" + b"\0" * 50)
    assert bb.last_sample(now)["net"] == "dns"
    (bb.STATE / "2001-01-01.jsonl").write_text("{}\n"); f.unlink(); bb.append({"t": now}, now)
    assert not (bb.STATE / "2001-01-01.jsonl").exists()


def test_heartbeat_is_off_until_set_and_reports_failure():
    calls, real = [], bb._curl
    bb._curl = lambda *a: calls.append(a[-1]) or True
    bb.heartbeat("ok"); assert calls == []
    bb.ENV_FILE.write_text("HEARTBEAT_URL=https://hc.example/abc\n")
    for s in ("ok", "dns", "internet"):
        bb.heartbeat(s)
    assert calls == ["https://hc.example/abc", "https://hc.example/abc/fail"]
    bb._curl = real


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k)
