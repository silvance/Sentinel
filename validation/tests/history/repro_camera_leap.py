"""TC-HISTORY repro: a camera whose stream time labels leap ahead once a few seconds after connecting (field camera
behaviour of 2026-11-18..20, docs/03 section 4.2.1; handled from 0.3.28). Runs the OLD version's recorder.

    git worktree add --detach <old> c10c2a0            # 0.3.27
    git show ecc67cb:src/sentinel/sim/leap_camera.py > <old>/src/sentinel/sim/leap_camera.py   # the simulator only
    copy this file to <old>/tests/integration/zz_history_repro_camera_leap_test.py (the old tree's pytest configuration)
    cd <old>
    set PYTHONPATH=src;tests;tests/unit;tests/integration
    set HISTORY_OUT=<folder>
    <python> -m pytest -p no:cacheprovider -q -s tests/integration/zz_history_repro_camera_leap_test.py

0.3.27 accepts input_format "nut" only from 0.3.28 on; the development-only allow-list is widened by monkeypatch
(the recorder code itself is unchanged). The scenario is test_a_leap_inside_one_file of 0.3.28 (hour files cut
by the clock, the leap 5.4 s after connecting, 11984 s, the size seen in the laptop's recording of 20 Nov 03:07 UTC).

It does not assert that the defect appears: it records what the old version logged (segment start versus run
launch, gaps inside files, durations) in HISTORY_OUT/camera_leap_result.json and copies the log to
HISTORY_OUT/sentinel.db for the examiner check.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from harness import Harness

from sentinel.clock import parse_iso_utc
from sentinel.sim.leap_camera import LeapingCamera

LEAP_S = 11984.0


def test_camera_leap_on_this_version(tmp_path: Path, monkeypatch) -> None:
    import sentinel.config as config
    from sentinel import __version__
    monkeypatch.setattr(config, "ALLOWED_INPUT_FORMATS", (None, "mpegts", "nut"))
    out = Path(os.environ.get("HISTORY_OUT", str(tmp_path / "out")))
    out.mkdir(parents=True, exist_ok=True)
    with LeapingCamera(leap_after_s=5.4, leap_s=LEAP_S) as cam:
        t0 = time.time()
        h = Harness(tmp_path, cam.url, camera={"input_format": "nut"},
                    recording={"segment_seconds": 3600, "align_to_clock": True}).start()
        try:
            deadline = time.time() + 30
            while time.time() < deadline and h.status().get("overall") != "RECORDING":
                time.sleep(0.25)
            time.sleep(11.0)
        finally:
            h.stop()
        t1 = time.time()
    db = h.cfg.data_path / "sentinel.db"
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    shutil.copy2(db, out / "sentinel.db")
    runs, segs = h.runs(), h.segments()
    launched = parse_iso_utc(runs[0]["launched_utc"])
    seg_rows = [{"seq": s["seq"], "start_utc": s["start_utc"], "end_utc": s["end_utc"],
                 "duration_s": s["duration_s"], "warnings": s["warnings"],
                 "start_minus_launch_s": (parse_iso_utc(s["start_utc"]) - launched) if s["start_utc"] else None}
                for s in segs]
    within = h.gaps("within_segment")
    problems = []
    for r in seg_rows:
        if r["start_minus_launch_s"] is not None and r["start_minus_launch_s"] < -60:
            problems.append(f"segment {r['seq']} starts {-r['start_minus_launch_s']:.0f} s before the run was launched")
        if r["duration_s"] and r["duration_s"] > (t1 - t0) + 60:
            problems.append(f"segment {r['seq']} duration {r['duration_s']:.0f} s longer than the test ({t1 - t0:.0f} s)")
    for g in within:
        problems.append(f"within_segment gap {g['duration_s']} s ({g['start_utc']} .. {g['end_utc']}) "
                        f"in a test that ran {t1 - t0:.0f} s")
    res = {"version": __version__, "test_wall_start": t0, "test_wall_end": t1, "run": dict(runs[0]),
           "segments": seg_rows, "within_segment_gaps": within, "problems": problems,
           "defect_reproduced": bool(problems)}
    (out / "camera_leap_result.json").write_text(json.dumps(res, indent=1, default=str), "utf-8")
    print(json.dumps({"version": __version__, "defect_reproduced": bool(problems), "problems": problems}))
    assert runs and segs
