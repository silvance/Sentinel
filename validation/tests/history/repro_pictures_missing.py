"""TC-HISTORY repro: pictures lost to a burst of damaged camera data, with files checked by their packets only (the
default and the laptop's setting, `validation = "packets"`). docs/03 section 3: until 0.3.29 (first released in
0.3.30) such a hole shorter than max_internal_gap_s left no mark in the recording log.

    copy this file to <old>/tests/integration/zz_history_repro_pictures_missing_test.py ; cd <old>
    set PYTHONPATH=src;tests;tests/unit;tests/integration
    set HISTORY_OUT=<folder>    (and optionally HISTORY_RUNS=<n>, default 5)
    <python> -m pytest -p no:cacheprovider -q -s tests/integration/zz_history_repro_pictures_missing_test.py

Per run: the simulated camera (15 fps), two files sealed, then 400 damaged packets, then three more files.
Records for every segment: warnings, packet_count, decoded_frame_count, max_pts_gap_s, duration_s; copies each
run's log to HISTORY_OUT/run<i>/sentinel.db. Ground truth for "this file was damaged": the segment whose time span
lies within 1 s of the moment the burst was injected (wall clock at injection, recorded here); those files are
copied to HISTORY_OUT/run<i>/files/ so that their pictures can be counted independently with ffprobe
(test_examiner_checks.py). "Unmarked" = no picture-related warning (pictures_missing, pictures_not_decodable,
decoder_errors, internal_timestamp_gap) on the file; unrelated warnings such as time_correction_limited do not count.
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
from sentinel.sim.camera import SimulatedCamera


def test_pictures_missing_on_this_version(tmp_path: Path) -> None:
    from sentinel import __version__
    out = Path(os.environ.get("HISTORY_OUT", str(tmp_path / "out")))
    runs = int(os.environ.get("HISTORY_RUNS", "5"))
    results = []
    for i in range(runs):
        work = tmp_path / f"r{i}"
        work.mkdir()
        cam = SimulatedCamera(fps=15).start()
        try:
            h = Harness(work, cam.url, recording={"validation": "packets"}).start()
            try:
                h.wait_sealed(2)
                n = h.sealed_count()
                injected = time.time()
                cam.corrupt(400)
                h.wait_sealed(n + 3, timeout=40)
            finally:
                h.stop()
        finally:
            cam.stop()
        db = h.cfg.data_path / "sentinel.db"
        with sqlite3.connect(db) as c:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        (out / f"run{i}").mkdir(parents=True, exist_ok=True)
        shutil.copy2(db, out / f"run{i}" / "sentinel.db")
        segs = []
        files = out / f"run{i}" / "files"
        files.mkdir(exist_ok=True)
        for s in h.segments():
            if not (s["start_utc"] and s["end_utc"]):
                continue
            hit = parse_iso_utc(s["start_utc"]) - 1.0 <= injected <= parse_iso_utc(s["end_utc"]) + 1.0
            segs.append({k: s[k] for k in ("segment_id", "seq", "state", "warnings", "packet_count",
                                           "decoded_frame_count", "max_pts_gap_s", "duration_s")} |
                        {"contains_injection": hit})
            if hit:                      # keep the file for an independent count of its pictures (ffprobe)
                shutil.copy2(h.path(s), files / f"{s['segment_id']}.ts")
        damaged = [s for s in segs if s["contains_injection"]]
        picture_marks = {"pictures_missing", "pictures_not_decodable", "decoder_errors", "internal_timestamp_gap"}
        unmarked = [s for s in damaged if not picture_marks & set(json.loads(s["warnings"] or "[]"))
                    and s["state"] == "FINALIZED"]
        results.append({"run": i, "injected_utc": injected, "segments": segs,
                        "damaged_unmarked": [s["segment_id"] for s in unmarked]})
    summary = {"version": __version__, "runs": runs,
               "runs_with_unmarked_damaged_file": sum(1 for r in results if r["damaged_unmarked"]),
               "results": results}
    out.mkdir(parents=True, exist_ok=True)
    (out / "pictures_missing_result.json").write_text(json.dumps(summary, indent=1, default=str), "utf-8")
    print(json.dumps({"version": __version__, "runs": runs,
                      "runs_with_unmarked_damaged_file": summary["runs_with_unmarked_damaged_file"]}))
