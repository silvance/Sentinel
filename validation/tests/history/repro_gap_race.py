"""TC-HISTORY repro: the gap-reason race (REVIEW-2026-12-10 row 3, fixed in 0.3.32 by GapSwitchJob) on an OLD
version's code. Run with pytest from a worktree of the old version, with that worktree's PYTHONPATH:

    git worktree add --detach <old> ecc67cb            # 0.3.28
    cd <old>
    set PYTHONPATH=src;tests;tests/unit;tests/integration
    set HISTORY_OUT=<folder for the resulting sentinel.db>
    copy this file to <old>/tests/integration/zz_history_repro_gap_race_test.py (so the old tree's pytest
    configuration and its src/ are used; pytest run from this repository would import THIS version)
    <python> -m pytest -p no:cacheprovider -q -s tests/integration/zz_history_repro_gap_race_test.py

The scenario is the 0.3.32 regression test (tests/integration/test_motion_service.py::
test_back_to_back_recordings_while_files_are_still_being_sealed) adapted to versions without the 0.3.31
start-up recording: three motion-triggered recordings back to back, with the ORDER of sealing shaped
(monkeypatched Finalizer.process_segment; the recorder code is the old version's own): the first recording's files are sealed just after the second recording starts, the second's after
the third has started (an hour-long file is read in full when it is sealed, so sealing lags in the field too).

It does NOT assert that the defect appears. It writes what it found (gaps over footage, negative gaps, gaps
flagged clock_anomaly) to HISTORY_OUT/gap_race_result.json and copies the recording log to
HISTORY_OUT/sentinel.db, so that the examiner check (examiner_checks.py) can be tested on a log that a real old
version wrote.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from harness import Harness, wait_for
from sentinel.clock import parse_iso_utc
from sentinel.sim.camera import SimulatedCamera

MOTION_ALWAYS = {"enabled": True, "timezone": "UTC", "default": "motion"}
KEEP = 10.0


def test_gap_race_on_this_version(tmp_path: Path, monkeypatch) -> None:
    from sentinel import __version__
    from sentinel.recorder.finalizer import Finalizer

    out = Path(os.environ.get("HISTORY_OUT", str(tmp_path / "out")))
    out.mkdir(parents=True, exist_ok=True)
    slow = Finalizer.process_segment
    order: list[str] = []          # run ids in launch order, as the finaliser meets them

    def runs_launched(self) -> int:  # noqa: ANN001
        return len(self.ledger.query("SELECT run_id FROM recording_runs"))

    def process_segment(self, segment_id, kind):  # noqa: ANN001, ANN202
        # Sealing lag, as with hour-long files that are read in full when sealed. Only the ORDER of work in the
        # finaliser is shaped; the recorder code is the old version's own.
        run = self.ledger.get_segment(segment_id)["run_id"]
        if run not in order:
            order.append(run)
        n = order.index(run)
        end = time.monotonic() + 90
        if n == 0:                       # the first recording's files are sealed just after the second starts
            while runs_launched(self) < 2 and time.monotonic() < end:
                time.sleep(0.05)
        elif n == 1:                     # the second recording's files wait until the third has started
            while runs_launched(self) < 3 and time.monotonic() < end:
                time.sleep(0.1)
            time.sleep(2.0)
        return slow(self, segment_id, kind)

    monkeypatch.setattr(Finalizer, "process_segment", process_segment)
    # motion 8 s -> records to ~18 s; motion 21 s -> records to ~32 s; motion 35 s starts the third recording
    # while the second one's first file is still waiting to be sealed.
    with SimulatedCamera(fps=15, motion=[(8, 9), (21, 22), (35, 36)]) as cam:
        h = Harness(tmp_path, cam.url, schedule=MOTION_ALWAYS,
                    motion={"keep_recording_s": KEEP, "min_frames": 2}).start()
        try:
            wait_for(lambda: len(h.runs()) == 3, 90, what="the third recording")
            wait_for(lambda: h.runs()[2]["end_reason"] == "motion_idle", 40, what="the third recording ended")
            wait_for(lambda: not h.q("SELECT 1 FROM segments WHERE state='ACTIVE' OR state='CLOSED'"), 120,
                     what="everything sealed")
            time.sleep(3.0)
        finally:
            h.stop()
    db = h.cfg.data_path / "sentinel.db"
    with sqlite3.connect(db) as c:          # checkpoint the WAL so the copy is complete
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    shutil.copy2(db, out / "sentinel.db")
    segs = [s for s in h.segments() if s["start_utc"] and s["end_utc"]]
    found = []
    for g in h.gaps():
        if g["clock_anomaly"]:
            found.append({"kind": "clock_anomaly", "gap": g})
        if g["end_utc"] is None:
            continue
        start, end = parse_iso_utc(g["start_utc"]), parse_iso_utc(g["end_utc"])
        if end < start:
            found.append({"kind": "negative_gap", "gap": g})
        for s in segs:
            if not (end <= parse_iso_utc(s["start_utc"]) + 0.5 or start >= parse_iso_utc(s["end_utc"]) - 0.5):
                found.append({"kind": "gap_over_footage", "gap_id": g["gap_id"], "segment_id": s["segment_id"],
                              "gap": [g["start_utc"], g["end_utc"], g["reason"]],
                              "segment": [s["start_utc"], s["end_utc"]]})
    result = {"version": __version__, "runs": len(h.runs()), "segments": len(segs), "gaps": h.gaps(),
              "defect_instances": found, "defect_reproduced": bool(found)}
    (out / "gap_race_result.json").write_text(json.dumps(result, indent=1, default=str), "utf-8")
    print(json.dumps({"version": __version__, "defect_reproduced": bool(found), "instances": len(found)}))
    assert len(h.runs()) == 3
