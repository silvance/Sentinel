"""Tests of examiner_checks.py.

Part 1 (always): hand-made logs with known content, written with sqlite3 only (ground truth fixed here, not by
Sentinel). Part 2 (when HISTORY_OUT_ROOT is set): logs that OLD Sentinel versions wrote in the reproductions of
validation/tests/history (repro_*), with the defect present or absent as measured independently by each
reproduction (its own JSON result), plus 0.3.33 controls.

    set HISTORY_OUT_ROOT=<folder holding gaprace_0328_run2, leap_v0327, ...>
    <python> -m pytest -p no:cacheprovider -q validation/tests/history/test_examiner_checks.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import examiner_checks as ec  # noqa: E402

SCHEMA = """
CREATE TABLE recording_runs (run_id TEXT PRIMARY KEY, camera_id TEXT, launched_utc TEXT, ended_utc TEXT,
  end_reason TEXT, clock_anomaly INTEGER DEFAULT 0, app_version TEXT, ffmpeg_version TEXT, command_redacted TEXT);
CREATE TABLE segments (segment_id TEXT PRIMARY KEY, run_id TEXT, seq INTEGER, state TEXT, start_utc TEXT,
  end_utc TEXT, duration_s REAL, time_source TEXT, warnings TEXT, packet_count INTEGER, decoded_frame_count INTEGER,
  max_pts_gap_s REAL, clock_anomaly INTEGER DEFAULT 0, local_deleted_utc TEXT, rel_path TEXT);
CREATE TABLE recording_gaps (gap_id INTEGER PRIMARY KEY AUTOINCREMENT, camera_id TEXT, kind TEXT, start_utc TEXT,
  end_utc TEXT, duration_s REAL, reason TEXT, prev_segment_id TEXT, next_segment_id TEXT, start_basis TEXT,
  clock_anomaly INTEGER DEFAULT 0, detail TEXT);
CREATE TABLE events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT, severity TEXT, category TEXT,
  code TEXT, message TEXT, detail TEXT);
CREATE TABLE archive_copies (copy_id INTEGER PRIMARY KEY AUTOINCREMENT, segment_id TEXT, drive_id TEXT, kind TEXT,
  path TEXT, sha256 TEXT, size_bytes INTEGER, verify_method TEXT, verified_utc TEXT, state TEXT);
CREATE TABLE archive_indexes (drive_id TEXT, generation INTEGER, generated_utc TEXT, reason TEXT, copies INTEGER,
  json_sha256 TEXT, sums_sha256 TEXT);
"""


def _clean(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path)
    c.executescript(SCHEMA)
    c.execute("INSERT INTO recording_runs VALUES ('r1','CAM01','2026-11-20T20:00:00Z','2026-11-20T20:10:00Z',"
              "'motion_idle',0,'0.3.33','ff',?)", (json.dumps(["ffmpeg", "-c:v", "copy", "-an"]),))
    for i in range(5):     # five 2-minute files back to back, 30 fps, one interval max step
        c.execute("INSERT INTO segments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,NULL,NULL)",
                  (f"s{i}", "r1", i, "FINALIZED", f"2026-11-20T20:0{2 * i}:00Z", f"2026-11-20T20:0{2 * i + 1}:59Z",
                   119.0, "run_anchor", "[]", 3570, 3570, 0.0334))
    c.execute("INSERT INTO recording_gaps(camera_id,kind,start_utc,end_utc,duration_s,reason) VALUES "
              "('CAM01','between_runs','2026-11-20T20:09:59Z','2026-11-20T20:30:00Z',1201,'motion_idle')")
    c.commit()
    return c


def _run(db: Path) -> dict:
    log = ec.Log(db)
    return {r["id"]: r for r in (ec.check_gap_over_footage(log, 0.5), ec.check_negative_gaps(log),
                                 ec.check_leap(log), ec.check_pictures(log), ec.check_overlaps(log, 0.5),
                                 ec.check_audio(log), ec.check_archive(log), ec.check_planned_over_restart(log),
                                 ec.check_chain_start(log), ec.check_versions(log))}


def test_a_clean_log_flags_nothing_defect_related(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    _clean(db).close()
    r = _run(db)
    for x in ("X02", "X03", "X04", "X05", "X06", "X08", "X11", "X12"):
        assert not r[x]["flag"], (x, r[x])
    assert r["X01"]["versions"][0]["known_defects"] == ["H-AUDIO"]   # 0.3.33: only the sound limit applies


def test_gap_over_footage_and_negative_gap(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    c = _clean(db)
    c.execute("INSERT INTO recording_gaps(camera_id,kind,start_utc,end_utc,duration_s,reason) VALUES "
              "('CAM01','between_runs','2026-11-20T20:01:00Z','2026-11-20T20:05:00Z',240,'motion_idle')")
    c.execute("INSERT INTO recording_gaps(camera_id,kind,start_utc,end_utc,duration_s,reason,clock_anomaly) VALUES "
              "('CAM01','between_runs','2026-11-20T20:05:00Z','2026-11-20T20:02:00Z',-180,'resuming',1)")
    c.commit()
    c.close()
    r = _run(db)
    assert r["X02"]["flag"] and {h["segment_id"] for h in r["X02"]["hits"]} == {"s0", "s1", "s2"}
    assert r["X03"]["flag"] and [h["reason"] for h in r["X03"]["hits"]] == ["resuming"]


def test_leap_symptoms(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    c = _clean(db)
    c.execute("UPDATE segments SET start_utc='2026-11-20T16:40:00Z' WHERE segment_id='s0'")
    c.execute("INSERT INTO recording_gaps(camera_id,kind,start_utc,end_utc,duration_s,reason,prev_segment_id,"
              "next_segment_id) VALUES ('CAM01','within_segment','2026-11-20T16:40:07Z','2026-11-20T20:00:07Z',"
              "12000,'internal_timestamp_gap','s0','s0')")
    c.commit()
    c.close()
    r = _run(db)
    assert r["X04"]["flag"]
    assert {h["what"] for h in r["X04"]["hits"]} == {"footage timed before its run was launched",
                                                      "gap inside a file longer than the whole run"}


def test_pictures_missing_heuristic(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    c = _clean(db)
    c.execute("UPDATE segments SET max_pts_gap_s=0.4, packet_count=3559, decoded_frame_count=3555 WHERE segment_id='s3'")
    c.execute("UPDATE segments SET max_pts_gap_s=0.1 WHERE segment_id='s4'")   # 3 intervals: not reported
    c.commit()
    c.close()
    r = _run(db)
    assert [h["segment_id"] for h in r["X05"]["large_step_unmarked"]] == ["s3"]
    assert [h["segment_id"] for h in r["X05"]["fewer_pictures_decoded_than_packets"]] == ["s3"]


def test_overlap_audio_archive_planned_restart_holes(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    c = _clean(db)
    c.execute("UPDATE segments SET end_utc='2026-11-20T20:02:30Z' WHERE segment_id='s0'")
    c.execute("UPDATE recording_runs SET command_redacted=?", (json.dumps(["ffmpeg", "-c:a", "aac", "-b:a", "96k"]),))
    c.execute("INSERT INTO archive_indexes VALUES ('D1',1,'2026-11-20T20:05:00Z','attach',2,'x','y')")
    for i, t in enumerate(("2026-11-20T20:04:00Z", "2026-11-20T20:04:30Z", "2026-11-20T20:07:00Z")):
        c.execute("INSERT INTO archive_copies(segment_id,drive_id,kind,path,sha256,size_bytes,verify_method,"
                  "verified_utc,state) VALUES (?,?,?,?,?,?,?,?,?)", (f"s{i}", "D1", "original", f"p{i}", "h", 1,
                                                                     "readback", t, "VERIFIED"))
    c.execute("INSERT INTO events(ts_utc,severity,category,code,message) VALUES "
              "('2026-11-20T20:20:00Z','info','service','service_start','x')")
    c.execute("INSERT INTO events(ts_utc,severity,category,code,message) VALUES ('t','info','x','a','b')")
    c.execute("INSERT INTO events(ts_utc,severity,category,code,message) VALUES ('t','info','x','b','b')")
    c.execute("DELETE FROM events WHERE code='a'")
    c.commit()
    c.close()
    r = _run(db)
    assert r["X06"]["flag"] and r["X06"]["hits"][0]["a"] == "s0"
    assert r["X08"]["runs_converting_sound_to_aac"] == 1
    assert r["X12"]["index_lag"] == [{"drive_id": "D1", "last_index_utc": "2026-11-20T20:05:00Z", "generation": 1,
                                      "verified_copies_after_last_index": 1}]
    assert r["X11"]["flag"] and r["X11"]["hits"][0]["recorder_starts_inside"] == 1
    assert r["X10"]["row_number_holes"]["events"]["missing_ids"] == [2]


def test_versions_are_mapped_to_known_defects(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    c = _clean(db)
    c.execute("UPDATE recording_runs SET app_version='0.3.27'")
    c.commit()
    c.close()
    d = _run(db)["X01"]["versions"][0]["known_defects"]
    assert {"H-GAPRACE", "H-REBUILT", "H-LEAP", "H-PICTURES", "H-UNSIGNED", "H-NEWLOG"} <= set(d)


# ---------------------------------------------------------------- Part 2: logs written by old versions
ROOT = os.environ.get("HISTORY_OUT_ROOT")
old = pytest.mark.skipif(not ROOT, reason="HISTORY_OUT_ROOT not set (logs from the old-version reproductions)")


def _old(name: str) -> dict:
    log = Path(ROOT) / name / "sentinel.db"
    return _run(log)


@old
@pytest.mark.parametrize("name", ["gaprace_0328_run2", "gaprace_0328_run3", "gaprace_0328_run4", "gaprace_0327_run1"])
def test_gap_race_logs_of_old_versions_are_flagged(name: str) -> None:
    truth = json.loads((Path(ROOT) / name / "gap_race_result.json").read_text("utf-8"))
    assert truth["defect_reproduced"]
    r = _old(name)
    assert r["X02"]["flag"] and r["X03"]["flag"]


@old
@pytest.mark.parametrize("name", ["gaprace_0333_run1", "gaprace_0333_run2", "gaprace_0333_run3"])
def test_gap_race_controls_of_0333_are_not_flagged(name: str) -> None:
    truth = json.loads((Path(ROOT) / name / "gap_race_result.json").read_text("utf-8"))
    assert not truth["defect_reproduced"]
    r = _old(name)
    assert not r["X02"]["flag"] and not r["X03"]["flag"]


@old
def test_leap_log_of_0327_is_flagged_and_0328_is_not() -> None:
    assert json.loads((Path(ROOT) / "leap_v0327" / "camera_leap_result.json").read_text("utf-8"))["defect_reproduced"]
    assert _old("leap_v0327")["X04"]["flag"]
    assert not _old("leap_v0328")["X04"]["flag"]


def _ffprobe_steps(path: Path) -> tuple[int, float, float]:
    """Video packet count, largest and median PTS step of a file, by ffprobe on PATH (not Sentinel's code; but the
    same FFmpeg project as Sentinel's own probe, so this is a consistency check of the count, see REPORT.md)."""
    import shutil
    import statistics
    import subprocess
    exe = shutil.which("ffprobe")
    if not exe:
        pytest.skip("ffprobe not on PATH")
    out = subprocess.run([exe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    vals = [x.strip().strip(",") for x in out.split()]
    pts = sorted(float(x) for x in vals if x not in ("", "N/A"))
    steps = [b - a for a, b in zip(pts, pts[1:])]
    return len(pts), max(steps), statistics.median(steps)


@old
@pytest.mark.parametrize("i", range(5))
def test_unmarked_damaged_files_of_0328_are_flagged(i: int) -> None:
    run = Path(ROOT) / "pictures_0328" / f"run{i}"
    truth_doc = json.loads((Path(ROOT) / "pictures_0328" / "pictures_missing_result.json").read_text("utf-8"))
    rows = {s["segment_id"]: s for s in truth_doc["results"][i]["segments"]}
    damaged = set()
    for f in (run / "files").glob("*.ts"):
        n, biggest, usual = _ffprobe_steps(f)
        if biggest >= 4 * usual:                      # 3 or more pictures in a row missing, measured here
            damaged.add(f.stem)
    assert damaged, "no damaged file among those next to the burst"
    marks = {"pictures_missing", "pictures_not_decodable", "decoder_errors", "internal_timestamp_gap"}
    for sid in damaged:                               # the old version left no picture-related mark on them
        assert not marks & set(json.loads(rows[sid]["warnings"] or "[]")), rows[sid]
    flagged = {h["segment_id"] for h in _old(f"pictures_0328/run{i}")["X05"]["large_step_unmarked"]}
    assert flagged == damaged, (flagged, damaged)


@old
def test_rebuilt_log_is_flagged_by_its_chain_start() -> None:
    r = _old("rebuilt_v0328/case")["X10"]
    assert r["flag"] and r["genesis"][0]["adopted_rows"] == 5 and r["row_number_holes"]["events"]["missing_ids"] == [4]


def test_spool_files_not_in_the_log_and_absent_files(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    _clean(db).close()
    c = sqlite3.connect(db)
    for i in range(5):
        c.execute("UPDATE segments SET rel_path=? WHERE segment_id=?", (f"CAM01/r1/seg_{i:06d}.ts", f"s{i}"))
    c.commit()
    c.close()
    spool = tmp_path / "spool" / "CAM01" / "r1"
    spool.mkdir(parents=True)
    for i in (0, 1, 2, 3, 5):                      # s4 absent; seg_000005 never registered
        (spool / f"seg_{i:06d}.ts").write_bytes(b"x")
    r = ec.check_spool(ec.Log(db), tmp_path / "spool")
    assert r["files_not_in_log"] == ["CAM01/r1/seg_000005.ts"]
    assert r["listed_but_absent"] == ["CAM01/r1/seg_000004.ts"]
