"""Unit tests for the pure parts of coordinator.jobs (no systemd, no DB).

Run:  ~/claude-system/coordinator/.venv/bin/python -m pytest scripts/tests -q
  or: ~/claude-system/coordinator/.venv/bin/python scripts/tests/test_jobs.py
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "coordinator"))

from coordinator import jobs  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 9, 16, 22, 0, tzinfo=UTC)


def _win(unit, start_h, dur_h, vram=0.0, ram=0.0, cores=0.0, kind="scheduled"):
    fp = jobs.Footprint(vram_gb=vram, ram_gb=ram, cores=cores, duration_s=dur_h * 3600)
    fp.klass = jobs.classify(fp)
    return jobs.Window(unit, T0 + timedelta(hours=start_h), T0 + timedelta(hours=start_h + dur_h), fp, kind=kind)


CAP = {"vram_total_gb": 16.0, "vram_baseline_gb": 0.7, "ram_total_gb": 91.0, "ram_baseline_gb": 10.0, "cores_total": 32}


def test_parse_span():
    assert jobs._parse_span("10min") == 600
    assert jobs._parse_span("1h 30min") == 5400
    assert jobs._parse_span("0") == 0
    assert jobs._parse_span("2d") == 172800
    assert jobs._parse_span("[not set]") == 0


def test_parse_systemd_ts():
    dt = jobs._parse_systemd_ts("Wed 2026-09-16 07:20:17 UTC")
    assert dt == datetime(2026, 9, 16, 7, 20, 17, tzinfo=UTC)
    assert jobs._parse_systemd_ts("") is None
    assert jobs._parse_systemd_ts("n/a") is None


def test_classify():
    assert jobs.classify(jobs.Footprint(vram_gb=9.6, ram_gb=23, cores=1, duration_s=1800)) == "gpu+ram"
    assert jobs.classify(jobs.Footprint(duration_s=5)) == "light"
    assert jobs.classify(jobs.Footprint(duration_s=130)) == "light"          # 2 min, nothing heavy
    assert jobs.classify(jobs.Footprint(duration_s=7 * 3600, cores=1)) == "long-light"
    assert jobs.classify(jobs.Footprint(cores=8, duration_s=600)) == "cpu"
    assert jobs.classify(jobs.Footprint(cores=8, duration_s=30)) == "light"  # a burst


def test_p90_and_median():
    assert jobs._p90([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == 9
    assert jobs._p90([5]) == 5
    assert jobs._p90([]) is None
    assert jobs._median([3, 1, 2]) == 2


def test_overlap_peak_sums_simultaneous_only():
    wins = [_win("a", 1, 1, vram=9.6), _win("b", 1.5, 1, vram=5.0), _win("c", 5, 1, vram=8.0)]
    peak, ov = jobs._overlap_peak(wins, T0, T0 + timedelta(hours=3))
    assert {w.unit for w in ov} == {"a", "b"}
    assert abs(peak["vram_gb"] - 14.6) < 1e-9  # a and b overlap 1.5–2.0
    peak2, _ = jobs._overlap_peak(wins, T0 + timedelta(hours=4.5), T0 + timedelta(hours=6))
    assert peak2["vram_gb"] == 8.0


def test_fits_margins():
    need = jobs.Need(gpu_gb=8, ram_gb=20, cores=4, hours=1)
    ok, why = jobs.fits(need, {"vram_gb": 0, "ram_gb": 0, "cores": 0}, CAP)
    assert ok and not why
    ok, why = jobs.fits(need, {"vram_gb": 9.6, "ram_gb": 0, "cores": 0}, CAP)
    assert not ok and why and why[0].startswith("VRAM")


def test_find_window_picks_end_of_conflict():
    # A 9.6 GB retrain 1h from now for 1h; we need 8 GB for 2h → must wait
    # until the retrain ends at +2h.
    wins = [_win("retrain", 1, 1, vram=9.6, ram=23)]
    res = jobs.find_window(jobs.Need(gpu_gb=8, ram_gb=10, hours=2), now=T0, wins=wins, cap=CAP)
    assert res["if_started_now"]["fits"] is False
    assert res["earliest_fit"]["start"] == jobs._iso(T0 + timedelta(hours=2))
    assert res["earliest_fit"]["starts_in_min"] == 120


def test_find_window_fits_now_when_short():
    wins = [_win("retrain", 1, 1, vram=9.6)]
    res = jobs.find_window(jobs.Need(gpu_gb=8, hours=0.5), now=T0, wins=wins, cap=CAP)
    assert res["if_started_now"]["fits"] is True
    assert res["earliest_fit"]["starts_in_min"] == 0


def test_find_window_running_job_counts():
    wins = [_win("big", -0.5, 3, vram=12.0, kind="running")]
    res = jobs.find_window(jobs.Need(gpu_gb=6, hours=1), now=T0, wins=wins, cap=CAP)
    assert not res["if_started_now"]["fits"]
    assert res["earliest_fit"]["start"] == jobs._iso(T0 + timedelta(hours=2.5))


def test_quiet_until_gpu_only():
    wins = [_win("cpu-job", 0.5, 1, cores=8), _win("gpu-job", 3, 1, vram=5), _win("now", -1, 5, vram=9, kind="running")]
    q = jobs.quiet_until("gpu", now=T0, wins=wins)
    assert q == T0 + timedelta(hours=3)
    assert jobs.quiet_until("gpu", now=T0, wins=[]) is None


def test_occurrences_monotonic_and_cron():
    job = {"scope": "user", "schedule": "every 30min", "interval_s": 1800,
           "next_run": jobs._iso(T0 + timedelta(minutes=10))}
    occ = jobs.occurrences(job, base=T0, days=1)
    assert occ[0] == T0 + timedelta(minutes=10)
    assert len(occ) == 48
    try:
        import croniter  # noqa: F401
    except ImportError:
        return
    cron = {"scope": "cron", "schedule": "0 3 * * *"}
    occ = jobs.occurrences(cron, base=T0, days=2)
    assert len(occ) == 2 and occ[0].hour == 3 and occ[0].minute == 0


def test_gate_running_job_blocks_big_and_passes_small():
    running = _win("weekly", -1, 6, vram=8.5, ram=40, kind="running")
    running.klass = "production"
    big = jobs.Need(gpu_gb=10, ram_gb=44, hours=1)
    ok, why, blockers = jobs.gate_decision(big, "production", T0, [running], CAP)
    assert not ok and blockers == [running] and any(w.startswith("VRAM") for w in why)
    small = jobs.Need(gpu_gb=0, ram_gb=4, hours=0.5)
    ok, why, _ = jobs.gate_decision(small, "batch", T0, [running], CAP)
    assert ok and not why


def test_gate_reserves_only_for_higher_class():
    # A production retrain starts in 30 min; a batch job that would collide must wait,
    # an agent job that fits alongside passes, and a production job ignores same-class.
    upcoming = _win("retrain", 0.5, 1, vram=8.5, ram=34)
    upcoming.klass = "production"
    batch = jobs.Need(gpu_gb=10, ram_gb=20, hours=3)
    ok, why, blockers = jobs.gate_decision(batch, "batch", T0, [upcoming], CAP)
    assert not ok and blockers == [upcoming]
    ok, _, _ = jobs.gate_decision(jobs.Need(gpu_gb=4, ram_gb=10, hours=3), "agent", T0, [upcoming], CAP)
    assert ok
    ok, _, _ = jobs.gate_decision(batch, "production", T0, [upcoming], CAP)   # same class: first-come
    assert ok
    ok, _, _ = jobs.gate_decision(batch, "batch", T0, [upcoming], CAP, ignore_reservations=True)  # aged
    assert ok


def test_gate_reservation_only_inside_own_span():
    later = _win("retrain", 5, 1, vram=8.5, ram=34)
    later.klass = "production"
    ok, _, blockers = jobs.gate_decision(jobs.Need(gpu_gb=10, hours=2), "batch", T0, [later], CAP)
    assert ok and not blockers


def test_render_dropin_shape(monkeypatch=None):
    orig = jobs._unit_exec_start
    jobs._unit_exec_start = lambda unit: ["/opt/x/retrain.sh --weekly"]
    try:
        txt = jobs.render_dropin("x.service", {"class": "production", "max_wait_h": 6, "memory_max": "64G",
                                              "after": ["ingest.service"], "expect": {"gpu_gb": 8}}, "/bin/jobs")
    finally:
        jobs._unit_exec_start = orig
    assert "OnFailure=claude-job-failed@%n.service" in txt
    assert "After=ingest.service" in txt
    assert "ExecStart=\nExecStart=/bin/jobs gate --unit %n --class production --gpu-gb 8 --max-wait 6 -- /opt/x/retrain.sh --weekly" in txt
    assert "MemoryMax=64G" in txt
    jobs._unit_exec_start = lambda unit: ["a", "b"]
    try:
        assert jobs.render_dropin("y.service", {"class": "batch"}, "/bin/jobs") is None
    finally:
        jobs._unit_exec_start = orig


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL {name}: {e}")
    sys.exit(1 if failed else 0)


def test_run_cut_off_by_a_crash_is_not_done(monkeypatch, tmp_path):
    """A job the machine went down under was closed as `done`, finished at the next boot
    (three runs, 2026-12-24). It is `interrupted`, and ended when last seen."""
    from coordinator import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "s.db")
    db.init_schema()
    boot = datetime(2026, 12, 24, 19, 51, tzinfo=UTC)
    monkeypatch.setattr(jobs, "_boot_time", lambda: boot)
    monkeypatch.setattr(jobs, "_active_tracked", lambda *a: {})
    monkeypatch.setattr(jobs, "_systemctl_show", lambda *a, **k: {})
    with db.connect() as c:
        for unit, seen in (("before.service", "2026-12-24T18:15:12Z"), ("after.service", "2026-12-24T20:00:00Z")):
            c.execute("INSERT INTO job_runs(unit, scope, invocation_id, started_at, result, updated_at) "
                      "VALUES (?, 'user', ?, '2026-12-24T16:15:12Z', 'running', ?)", (unit, unit, seen))
    jobs.sample_running({})
    with db.connect() as c:
        got = {r["unit"]: (r["result"], r["finished_at"], r["duration_s"]) for r in c.execute("SELECT * FROM job_runs")}
    assert got["before.service"] == ("interrupted", "2026-12-24T18:15:12Z", 7200.0)
    assert got["after.service"][0] == "done"


def test_profile_live_zero_vram_beats_box_estimate(monkeypatch):
    """A cgroup/NVML-tracked run that held no GPU memory must not inherit a
    box-level VRAM delta caused by another job (dota-ops-checkin 2026-12-19)."""
    base = {"result": "done", "gate_skipped": False, "cpu_seconds": 2, "avg_gpu_util": 0.0, "started_at": "x",
            "confounded": 0, "peak_rss_gb": 0.1, "est_ram_gb": 0.0}
    runs = [dict(base, duration_s=8, source="both", peak_vram_gb=0.0, est_vram_gb=0.0, avg_gpu_util=99.0)
            for _ in range(10)]
    runs.append(dict(base, duration_s=415, source="both", peak_vram_gb=0.0, est_vram_gb=4.6))
    runs.append(dict(base, duration_s=9, source="journal", peak_vram_gb=None, est_vram_gb=0.0))
    monkeypatch.setattr(jobs, "runs_for", lambda unit: runs)
    monkeypatch.setattr(jobs, "_discount_gate_waits", lambda unit, rs: None)
    fp = jobs.profile("x.service", annotations={})["footprint"]
    assert fp["vram_gb"] == 0.0
    assert fp["gpu_util"] == 0.0 and "gpu" not in fp["klass"]
