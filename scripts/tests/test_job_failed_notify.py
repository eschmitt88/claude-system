"""claude/lib/job-failed-notify.sh quotes the job's own error, not systemd's accounting line, and
masks credentials (2026-12-23). journalctl, systemctl and curl are stubs.

Run:  ~/claude-system/coordinator/.venv/bin/python scripts/tests/test_job_failed_notify.py
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

HOOK = Path(__file__).resolve().parents[2] / "claude/lib/job-failed-notify.sh"


def run(lines: list[str], inv="abc123", streams=("53fd",), result="exit-code") -> tuple[str, str]:
    """-> (what the hook printed, what it sent)"""
    with tempfile.TemporaryDirectory() as t:
        d = Path(t); (d / "home/.claude").mkdir(parents=True); (d / "bin").mkdir()
        (d / "home/.claude/.env").write_text("NTFY_TOPIC=test-topic\nNTFY_URL=http://localhost:9\n")
        (d / "out").write_text("".join(x + "\n" for x in lines))
        ids = "".join(f'{{"_STREAM_ID":"{s}"}}\\n' for s in streams)
        (d / "bin/systemctl").write_text(f'#!/bin/bash\n[[ "$*" == *Result* ]] && echo {result} || echo "{inv}"\n')
        (d / "bin/journalctl").write_text(
            f"#!/bin/bash\ncase \"$*\" in *output-fields*) printf '{ids}' ;;\n"
            f"  *_STREAM_ID=53fd*) cat {d}/out ;;\n  *) echo 'systemd: Consumed 19min CPU time' ;; esac\n")
        (d / "bin/curl").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {d}/sent\n')
        for f in (d / "bin").iterdir():
            f.chmod(0o755)
        r = subprocess.run(["bash", str(HOOK), "x.service"], capture_output=True, text=True,
                           env={"HOME": str(d / "home"), "PATH": f"{d}/bin:{os.environ['PATH']}"})
        assert r.returncode == 0, r.stderr
        return r.stdout, (d / "sent").read_text() if (d / "sent").exists() else ""


def test_quotes_the_jobs_error():
    out, sent = run(["building", "FAILED: finalize.py: ValueError: meta.logloss = nan", "", "cleaning up"])
    assert "x.service failed on" in sent and "ValueError: meta.logloss = nan" in sent and "Consumed" not in sent
    assert out.strip() in sent


def test_last_line_when_nothing_reads_like_an_error():
    assert "step 2 of 3" in run(["step 1 of 3", "step 2 of 3"])[1]


def test_no_output_at_all():
    assert "no output from the job" in run([], inv="")[1]


def test_masks_credentials():
    _, sent = run(["HTTPError: 401 for url: https://u:pw9@api.x.com/m?api_key=SECRET1&x=2 token=SECRET2 "
                   "Authorization: Bearer SECRET3 {'password': 'SECRET4'}"])
    assert "HTTPError: 401" in sent and "x=2" in sent
    assert not any(s in sent for s in ("SECRET1", "SECRET2", "SECRET3", "SECRET4", "pw9")), sent

    assert "KeyError: 'fm'" in run(["KeyError: 'fm'"])[1]          # not a credential

    for line in ("AccountKey=SECRETx==;End", "https://b/x?se=1&sig=SECRETx", "secret_key=SECRETx", "--token SECRETx now",
                 "Authorization: Token SECRETxxxxxxxxxxx", "Cookie: session=SECRETx; b=SECRETx", "auth=SECRETx",
                 "bad key sk-ant-SECRETxxxxxxxxx", "jwt eyJSECRETxxxxxxxxxxx.yy"):
        assert "SECRET" not in run(["error " + line])[1], line
    assert "unexpected token near line 5" in run(["SyntaxError: unexpected token near line 5"])[1]


def test_says_when_systemd_stopped_it():
    assert "oom-kill; last output: counts" in run(["counts"], result="oom-kill")[1]


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k)
