"""Motion-triggered recording end to end (owner request 2026-11-10: record all the time in working
hours, outside them only on motion, for a set time after the last motion; each new motion restarts
the timer). The real recorder with the simulated camera showing a still scene in which a box
moves only during set windows of stream time."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from conftest import requires_ffmpeg
from harness import Harness, wait_for
from sentinel.clock import parse_iso_utc
from sentinel.sim.camera import SimulatedCamera

pytestmark = [pytest.mark.integration, requires_ffmpeg]

MOTION_ALWAYS = {"enabled": True, "timezone": "UTC", "default": "motion"}
KEEP = 10.0


def start_up_recording_ends(h: Harness, t0: float) -> dict:
    """Since 0.3.31 a recorder that starts in a motion period records first: what moved before the detector
    was watching is not known, so it records until KEEP after detection began (review 2026-12-07; before, it
    went straight to "Watching for motion" and a restart dropped the running timer). Waits for that recording
    to end and for the status "Watching for motion"; returns that status."""
    wait_for(lambda: len(h.runs()) == 1 and h.runs()[0]["end_reason"] == "motion_idle", 40,
             what="the start-up recording ended")
    ended = time.time() - t0
    assert KEEP <= ended <= KEEP + 20.0, ended
    assert h.events("motion_record") == []                # it did not begin with a motion, and does not say so
    return wait_for(lambda: (s := h.status()).get("overall") == "WATCHING" and s, 30, what="WATCHING")


def test_records_only_around_motion_and_restarts_the_timer(tmp_path: Path) -> None:
    # The start-up recording, then: motion 40-46 s, a pause shorter than the timer, motion again 50-53 s:
    # ONE recording that lasts until ~53 + KEEP. Then nothing until the end.
    with SimulatedCamera(fps=15, motion=[(40, 46), (50, 53)]) as cam:
        t0 = time.time()
        h = Harness(tmp_path, cam.url, schedule=MOTION_ALWAYS,
                    motion={"keep_recording_s": KEEP, "min_frames": 2}).start()
        try:
            st = start_up_recording_ends(h, t0)
            assert [a["code"] for a in st["alerts"] if a["code"] != "Z-001"] == ["P-003"]
            assert len(h.runs()) == 1                                 # still scene: nothing more recorded
            wait_for(lambda: len(h.runs()) == 2, 40, what="recording started by motion")
            started = time.time() - t0
            assert 40.0 <= started <= 48.0, started
            wait_for(lambda: h.runs()[1]["end_reason"] == "motion_idle", 60, what="recording stopped")
            stopped = time.time() - t0
            # Timer restarted by the second motion: stops ~KEEP after 53 s, not ~KEEP after 46 s.
            assert 53.0 + KEEP - 1.0 <= stopped <= 53.0 + KEEP + 8.0, stopped
            wait_for(lambda: h.status().get("overall") == "WATCHING", 20, what="WATCHING again")
            time.sleep(4.0)
            assert len(h.runs()) == 2
        finally:
            h.stop()
    runs = h.runs()
    assert [r["end_reason"] for r in runs] == ["motion_idle", "motion_idle"]
    for run in runs:
        segs = [s for s in h.segments() if s["run_id"] == run["run_id"]]
        assert segs and {s["state"] for s in segs} == {"FINALIZED"}         # closed normally, sealed
    rec = h.events("motion_record")
    assert len(rec) == 1 and json.loads(rec[0]["detail"])["why"] == "motion_detected"
    assert len(h.events("motion_standby")) >= 2                            # after each of the two recordings
    gaps = [g for g in h.gaps() if g["reason"] == "motion_idle"]
    assert len(gaps) == 2 and gaps[0]["end_utc"] is not None and gaps[1]["end_utc"] is None   # still waiting at stop
    assert parse_iso_utc(gaps[1]["start_utc"]) >= parse_iso_utc(runs[1]["launched_utc"])
    assert not [e for e in h.events() if e["severity"] == "error"]


def test_no_motion_for_too_long_records_all_the_time_until_motion_is_seen(tmp_path: Path) -> None:
    """Owner request 2026-11-18: a detector that gets pictures but sees no motion for the set time may no
    longer notice movement, so the recorder records all the time (W-003) until motion is seen again.
    Still scene; the limit is 30 s of watching (0.00035 days), every day counts; a box moves at 70-75 s.
    The start-up recording comes first and ends well before the limit."""
    quiet_days = 30.0 / 86400.0
    with SimulatedCamera(fps=15, motion=[(70, 75)]) as cam:
        t0 = time.time()
        h = Harness(tmp_path, cam.url, schedule=MOTION_ALWAYS,
                    motion={"keep_recording_s": KEEP, "min_frames": 2, "no_motion_days": quiet_days,
                            "no_motion_count_days": ["daily"]}).start()
        try:
            st = start_up_recording_ends(h, t0)
            assert st["motion"]["quiet"]["active"] is False and "allowed" in st["motion"]["quiet"]["text"]
            assert len(h.runs()) == 1                                 # still scene: nothing more recorded yet
            wait_for(lambda: len(h.runs()) == 2, 40, what="recording started by the fail safe")
            started = time.time() - t0
            assert 29.0 <= started <= 48.0, started                   # after ~30 s of watching, well before 70 s
            st = wait_for(lambda: (s := h.status()).get("overall") == "RECORDING" and s, 30, what="RECORDING")
            assert "W-003" in [a["code"] for a in st["alerts"]] and st["motion"]["quiet"]["active"] is True
            assert st["motion"]["quiet"]["text"].startswith("ON: no motion seen in")
            assert time.time() - t0 < 68.0, "the fail safe must be recording before the box moves"
            # The box moves: the detector works after all. Back to recording on motion only.
            wait_for(lambda: h.events("motion_quiet_ended"), 40, what="fail safe switched off by motion")
            ended = time.time() - t0
            assert 69.0 <= ended <= 82.0, ended
            wait_for(lambda: h.runs()[1]["end_reason"] == "motion_idle", 40, what="recording stopped after the motion")
            stopped = time.time() - t0
            assert 75.0 + KEEP - 1.0 <= stopped <= 75.0 + KEEP + 8.0, stopped
            st = wait_for(lambda: (s := h.status()).get("overall") == "WATCHING" and s, 20, what="WATCHING again")
            assert "W-003" not in [a["code"] for a in st["alerts"]] and st["motion"]["quiet"]["active"] is False
        finally:
            h.stop()
    runs = h.runs()
    assert [r["end_reason"] for r in runs] == ["motion_idle", "motion_idle"]   # start-up, then the fail safe's
    segs = [s for s in h.segments() if s["run_id"] == runs[1]["run_id"]]
    assert segs and {s["state"] for s in segs} == {"FINALIZED"}
    rec = h.events("motion_record")
    assert len(rec) == 1 and json.loads(rec[0]["detail"])["why"] == "no_motion_fail_safe"
    on = h.events("motion_quiet_fail_safe")
    assert len(on) == 1 and on[0]["severity"] == "warning"
    detail = json.loads(on[0]["detail"])
    assert detail["count_days"] == ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    assert 30.0 <= detail["watched_without_motion_s"] <= 35.0 and detail["last_motion_utc"] is None
    off = json.loads(h.events("motion_quiet_ended")[0]["detail"])
    assert t0 + 69.0 <= parse_iso_utc(off["last_motion_utc"]) <= t0 + 80.0
    assert not [e for e in h.events() if e["severity"] == "error"]
    # The count is kept for the next start of the recorder.
    saved = json.loads((h.cfg.data_path / "motion_quiet.json").read_text("utf-8"))
    assert saved["format"] == "sentinel-motion-quiet" and saved["active"] is False


def test_the_room_light_being_switched_starts_a_recording_at_once(tmp_path: Path) -> None:
    """Owner request 2026-11-18 (0.3.22): the room has one light switch, so the light going on or off means
    someone is there. With [motion] light_aware the change of the whole picture is motion at once. Still scene,
    nothing moves; the light goes on at 40 s and off at 65 s of the camera's stream (after the start-up recording). Each is one changed
    picture, which "2 frames in a row" alone does not count as motion."""
    with SimulatedCamera(fps=15, motion=[], light=[(40, 65)]) as cam:
        t0 = time.time()
        h = Harness(tmp_path, cam.url, schedule=MOTION_ALWAYS,
                    motion={"keep_recording_s": KEEP, "min_frames": 2, "light_aware": True}).start()
        try:
            start_up_recording_ends(h, t0)
            assert len(h.runs()) == 1                                 # still scene, light off: nothing more
            wait_for(lambda: len(h.runs()) == 2, 40, what="recording started by the light going on")
            on = time.time() - t0
            assert 40.0 <= on <= 48.0, on
            wait_for(lambda: h.runs()[1]["end_reason"] == "motion_idle", 40, what="first recording stopped")
            stopped = time.time() - t0
            assert 40.0 + KEEP - 1.0 <= stopped <= 40.0 + KEEP + 10.0, stopped
            wait_for(lambda: len(h.runs()) == 3, 40, what="recording started by the light going off")
            off = time.time() - t0
            assert 65.0 <= off <= 73.0, off
            # the status file follows within a moment
            st = wait_for(lambda: (s := h.status())["motion"]["light_count"] == 2 and s, 10, what="both light changes")
            assert st["motion"]["scene_motion_count"] == 0            # the light, not movement in the room
            wait_for(lambda: h.runs()[2]["end_reason"] == "motion_idle", 40, what="second recording stopped")
        finally:
            h.stop()
    runs = h.runs()
    assert [r["end_reason"] for r in runs] == ["motion_idle", "motion_idle", "motion_idle"]
    for r in runs:
        segs = [s for s in h.segments() if s["run_id"] == r["run_id"]]
        assert segs and {s["state"] for s in segs} == {"FINALIZED"}
    rec = [json.loads(e["detail"]) for e in h.events("motion_record")]
    assert [(d["why"], d["trigger"]) for d in rec] == [("motion_detected", "light")] * 2
    assert not [e for e in h.events() if e["severity"] == "error"]


def test_working_hours_record_without_motion(tmp_path: Path) -> None:
    """A 'record' period (working hours) records the still scene; motion rules do not apply."""
    now = time.time()
    hours = {**MOTION_ALWAYS, "dates": [{"action": "record",
                                          "start": time.strftime("%Y-%m-%d %H:%M", time.gmtime(now - 3600)),
                                          "end": time.strftime("%Y-%m-%d %H:%M", time.gmtime(now + 3600))}]}
    with SimulatedCamera(fps=15, motion=[]) as cam:
        h = Harness(tmp_path, cam.url, schedule=hours, motion={"keep_recording_s": KEEP}).start()
        try:
            h.wait_sealed(2, timeout=40)
            # The status file is written every half second and can still say STARTING at the moment the
            # second file is sealed (seen 2026-12-08, also with 0.3.30 unchanged: 2 runs of 3).
            wait_for(lambda: h.status()["overall"] == "RECORDING", 5, what="RECORDING")
        finally:
            h.stop()
    assert {r["end_reason"] for r in h.runs()} == {"graceful_stop"}


def test_motion_markers_reach_the_review_drive(tmp_path: Path) -> None:
    """Owner request: show reviewers when there is motion in a recording. Continuous recording with
    markers on; motion at 20-26 s and 40-44 s of the camera's stream; export; the manifest and the
    summary list both, as time into the video."""
    from sentinel.db import Ledger
    from sentinel.export.engine import ReviewExporter
    from sentinel.export.target import ExportTarget
    from sentinel.gui.ledger_view import load_timeline
    from sentinel.media.probe import ffmpeg_version
    from sentinel.platform import get_platform
    from sentinel.recorder.integrity import IntegrityWorker

    with SimulatedCamera(fps=15, motion=[(20, 26), (40, 44)]) as cam:
        t0 = time.time()
        h = Harness(tmp_path, cam.url, motion={"markers": True},
                    recording={"display_timezone": "America/New_York"}).start()
        try:
            wait_for(lambda: time.time() - t0 > 58, 70, what="recording through both motions")
        finally:
            h.stop()
    periods = [json.loads(e["detail"]) for e in h.events("motion_period")]
    assert len(periods) == 2, periods
    for p, (a, b) in zip(periods, [(20, 26), (40, 44)]):
        start, end = parse_iso_utc(p["start_utc"]), parse_iso_utc(p["end_utc"])
        assert t0 + a - 1.0 <= start <= t0 + a + 4.0, (a, start - t0)          # key frames: ~1 s apart
        assert t0 + b - 3.0 <= end <= t0 + b + 3.0, (b, end - t0)
        assert p["peak_changed_percent"] > 1.0
    assert {r["end_reason"] for r in h.runs()} == {"graceful_stop"}             # markers never stop recording

    led = Ledger(h.cfg.data_path / "sentinel.db")
    try:
        w = IntegrityWorker(h.cfg, led, get_platform(), ffmpeg_version(h.cfg.tools.ffmpeg))
        for s in led.segments_needing_content_hash():
            w.hash_segment(s["segment_id"])
        root = tmp_path / "drive"
        root.mkdir()
        res = ReviewExporter(h.cfg, ExportTarget(root, {"drive_uuid": "t-1", "label": "REVIEW"}), ledger=led,
                             allow_same_volume=True, operator_id="op").run()
        assert res.state == "COMPLETE", res
    finally:
        led.close()
    man = json.loads(next(root.glob("Manifests/*/Export_Manifest.json")).read_text("utf-8"))
    assert len(man["motion"]) == 2 and "approximate" in man["motion_note"]
    videos = {d["path"]: d for d in man["derivatives"]}
    for m, p in zip(man["motion"], periods):
        assert m["start_utc"] == p["start_utc"] and m["in_videos"]
        w0 = m["in_videos"][0]
        v = videos[w0["video"]]
        assert w0["from_s"] == pytest.approx(parse_iso_utc(p["start_utc"]) - parse_iso_utc(v["start_utc"]), abs=0.1)
        assert v["motion"] and w0["to_s"] >= w0["from_s"]
    html = next(root.glob("Reports/*.html")).read_text("utf-8")
    assert "Motion (time into the video)" in html and "0:00:" in html and "approximate" in html

    tl = load_timeline(h.cfg.data_path / "sentinel.db", h.cfg.camera.id, time.time())
    assert len(tl.motion) == 2


# ---------------------------------------------------------------------- review 2026-12-07 (0.3.31)
def test_a_restart_in_a_motion_period_records_first(tmp_path: Path) -> None:
    """The recorder is restarted in a motion period (a settings save, an update, a restart of the computer).
    What moved meanwhile is not known, so it records at once and until KEEP after detection began. Before
    0.3.31 the new recorder went straight to "Watching for motion": with keep_recording_s 40 and the last
    motion 7 s before the restart, nothing more was recorded (measured 2026-12-07)."""
    with SimulatedCamera(fps=15, motion=[]) as cam:
        h = Harness(tmp_path, cam.url, schedule=MOTION_ALWAYS, motion={"keep_recording_s": KEEP})
        h.start()
        try:
            wait_for(lambda: h.status().get("overall") == "RECORDING", 30, what="RECORDING after the first start")
        finally:
            h.stop()
        assert [r["end_reason"] for r in h.runs()] == ["graceful_stop"]
        t1 = time.time()
        h2 = Harness(tmp_path, cam.url, schedule=MOTION_ALWAYS, motion={"keep_recording_s": KEEP}).start()
        try:
            wait_for(lambda: len(h2.runs()) == 2, 15, what="recording again right after the restart")
            assert time.time() - t1 < 8.0
            assert h2.events("motion_standby") == []                  # never "no motion: recording stopped" first
            wait_for(lambda: h2.runs()[1]["end_reason"] == "motion_idle", 60, what="the recording after the restart ended")
            assert KEEP <= time.time() - t1 <= KEEP + 20.0
            st = wait_for(lambda: (s := h2.status()).get("overall") == "WATCHING" and s, 20, what="WATCHING")
            assert st["motion"]["healthy"] is True and st["motion"]["watching_began_recently"] is False
        finally:
            h2.stop()
    assert not [e for e in h2.events() if e["severity"] == "error"]


def test_a_detector_without_pictures_is_reported_without_a_schedule(tmp_path: Path) -> None:
    """Markers and no schedule is what first-run setup writes: the detector runs to mark motion for the
    reviewers. Before 0.3.31 its failure showed nothing at all: status "Motion: not in use", no alert, no
    entry in the recording log, and no markers. The detector is broken here by pointing it at a command that
    fails, then put right."""
    import sys

    with SimulatedCamera(fps=15, motion=[]) as cam:
        h = Harness(tmp_path, cam.url, motion={"markers": True, "unhealthy_after_s": 5}).start()
        try:
            st = wait_for(lambda: (s := h.status()).get("motion", {}).get("healthy") and s, 30, what="detector working")
            assert st["motion"]["scheduled"] is False and st["motion"]["mode_now"] == "record"
            assert st["motion"]["markers"] is True and "W-001" not in [a["code"] for a in st["alerts"]]
            det = h.svc.motion
            good = list(det.argv)
            det.argv = [sys.executable, "-c", "import sys; sys.exit(1)"]
            det._kill()
            st = wait_for(lambda: (s := h.status()) and "W-001" in [a["code"] for a in s["alerts"]] and s, 30,
                          what="W-001")
            assert st["overall"] == "RECORDING" and st["motion"]["healthy"] is False
            down = wait_for(lambda: h.events("motion_detector_down"), 10, what="the recording-log entry")
            assert len(down) == 1 and down[0]["severity"] == "warning"
            detail = json.loads(down[0]["detail"])
            assert detail["schedule_now"] == "record" and detail["source"] == "main stream key frames"
            assert h.events("motion_detector_up") == []
            det.argv = good                                           # put right: it comes back by itself
            # Logged after a minute of working without a stop (DETECTOR_UP_HOLD_S, hardening 2026-12-11).
            up = wait_for(lambda: h.events("motion_detector_up"), 150, what="working again")
            assert len(up) == 1 and json.loads(up[0]["detail"])["not_working_s"] >= 5.0
            wait_for(lambda: "W-001" not in [a["code"] for a in h.status()["alerts"]], 10, what="W-001 gone")
            assert len(h.events("motion_detector_down")) == 1         # said once
        finally:
            h.stop()
    assert {r["end_reason"] for r in h.runs()} == {"graceful_stop"}   # the recording itself never stopped


def test_back_to_back_recordings_while_files_are_still_being_sealed(tmp_path: Path, monkeypatch) -> None:
    """Review 2026-12-10. Sealing a file takes a while (an hour-long file is read in full). A recording that
    starts while the files of the one before are still being sealed changed the gap reason at once, ahead of
    those files: the earlier run's motion gap was ended at the third recording's start, so it spanned the
    second recording's footage, and the next gap ended before it began (negative, "clock changed"). The change
    now waits its turn in the same queue as the files."""
    from sentinel.recorder.finalizer import Finalizer

    slow, delayed = Finalizer.process_segment, set()

    def process_segment(self, segment_id, kind):  # noqa: ANN001, ANN202
        run = self.ledger.get_segment(segment_id)["run_id"]
        if run not in delayed:                        # the first file of each recording: as long as an hour's
            delayed.add(run)
            time.sleep(15.0)
        return slow(self, segment_id, kind)

    monkeypatch.setattr(Finalizer, "process_segment", process_segment)
    # Start-up recording to ~11 s; motion at 20 s records to ~31 s; motion at 34 s starts the third recording
    # while the second one's files still wait to be sealed and the first one's gap is already open.
    with SimulatedCamera(fps=15, motion=[(20, 21), (34, 35)]) as cam:
        h = Harness(tmp_path, cam.url, schedule=MOTION_ALWAYS,
                    motion={"keep_recording_s": KEEP, "min_frames": 2}).start()
        try:
            wait_for(lambda: len(h.runs()) == 3, 60, what="the third recording")
            wait_for(lambda: h.runs()[2]["end_reason"] == "motion_idle", 40, what="the third recording ended")
            wait_for(lambda: not h.q("SELECT 1 FROM segments WHERE state='ACTIVE' OR state='CLOSED'")
                     and len([g for g in h.gaps() if g["reason"] == "motion_idle"]) == 3, 90,
                     what="everything sealed")
        finally:
            h.stop()
    segs = [s for s in h.segments() if s["start_utc"] and s["end_utc"]]
    assert len({s["run_id"] for s in segs}) == 3
    for g in h.gaps():
        assert not g["clock_anomaly"], g
        if g["end_utc"] is None:
            continue
        start, end = parse_iso_utc(g["start_utc"]), parse_iso_utc(g["end_utc"])
        assert end >= start, g                                             # never a negative gap
        for s in segs:                                                     # and never over footage
            assert end <= parse_iso_utc(s["start_utc"]) + 0.5 or start >= parse_iso_utc(s["end_utc"]) - 0.5, (g, s)
