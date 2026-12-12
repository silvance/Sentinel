"""Review 2026-12-07 of motion detection (four reviewers; findings checked by re-running their experiments).

Fixed in 0.3.31 and tested here:

* a recorder restarted in a motion period dropped the running keep_recording_s and recorded nothing until
  the next motion: what is not known is now recorded (the detector's first seconds, and keep_recording_s after
  detection started or came back);
* a detection stream that kept dropping after a picture or two looked healthy and could never confirm motion;
* the pictures FFmpeg hands over as it gives up on a frozen stream counted as new ones;
* FFmpeg's decoder threads delayed every picture (one decoder thread now);
* a detector without pictures was reported only in a motion period: with markers and no schedule the status
  said "Motion: not in use" and no alert or recording-log entry appeared.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from conftest import make_config
from gui_support import base_measurements
from sentinel.gui.app.status_pages import motion_row
from sentinel.motion import (FRAME_BYTES, STEADY_GAP_MAX_S, STEADY_MIN_S, MotionConfig, MotionDetector,
                             detector_argv)
from sentinel.schedule import RecordingSchedule
from sentinel.service import RecorderService
from sentinel.status import evaluate

STILL = bytes([100]) * FRAME_BYTES


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def detector(**motion: Any) -> tuple[MotionDetector, Clock]:
    c = Clock()
    d = MotionDetector("ffmpeg", "rtsp://h/s", MotionConfig(**{"keep_recording_s": 60.0, **motion}), clock=c, mono=c)
    d.started_mono = c.t
    d._new_ffmpeg()
    return d, c


def pictures(d: MotionDetector, c: Clock, seconds: float, every: float = 0.25) -> None:
    for _ in range(round(seconds / every)):
        c.t += every
        d._on_frame(STILL)


def moving(d: MotionDetector, c: Clock, n: int, every: float = 0.25) -> None:
    """Pictures with a bright square that moves in each of them."""
    for i in range(n):
        b = bytearray(STILL)
        x = 10 + 25 * (i % 5)
        for r in range(40, 70):
            b[r * 160 + x:r * 160 + x + 30] = bytes([255]) * 30
        c.t += every
        d._on_frame(bytes(b))


# ---------------------------------------------------------------------- what is not known is recorded
def test_a_detector_that_has_just_started_says_record() -> None:
    d, c = detector(unhealthy_after_s=15)
    assert d.recording_wanted() is True and d.warming_up() is True and d.healthy() is False
    c.t += 20                                             # still within the allowance of 2 x 15 s: no fault yet
    assert d.recording_wanted() is True and d.warming_up() is True
    c.t += 11
    assert d.recording_wanted() is True and d.warming_up() is False       # now it is "not working"


def test_recording_goes_on_for_keep_recording_s_after_detection_starts() -> None:
    # The restart of 2026-12-07: keep_recording_s 40, motion until 7 s before a restart. The new recorder
    # went straight to "Watching for motion". Now it records until keep_recording_s after it began to watch.
    d, c = detector(unhealthy_after_s=15, keep_recording_s=40)
    pictures(d, c, 3)
    assert d.healthy() and d.watching_began_recently() and d.recording_wanted() is True
    assert d.seconds_since_motion() is None and d.motion_count == 0       # nothing is called a motion for it
    began = d.watching_since_mono
    pictures(d, c, 36)
    assert d.recording_wanted() is True
    pictures(d, c, 3)
    assert c.t - began > 40 and d.recording_wanted() is False and d.snapshot()["watching_began_recently"] is False


def test_recording_goes_on_for_keep_recording_s_after_detection_comes_back() -> None:
    d, c = detector(unhealthy_after_s=15, keep_recording_s=40)
    pictures(d, c, 60)
    assert d.recording_wanted() is False
    c.t += 20                                             # no pictures: the fail safe records
    assert d.healthy() is False and d.recording_wanted() is True
    d._new_ffmpeg()
    pictures(d, c, 3)                                     # back. Before: recording stopped at this first picture
    assert d.healthy() and d.recording_wanted() is True
    pictures(d, c, 39)
    assert d.recording_wanted() is False


def test_a_short_silence_does_not_count_as_coming_back() -> None:
    d, c = detector(unhealthy_after_s=15, keep_recording_s=40)
    pictures(d, c, 60)
    began = d.watching_since_mono
    c.t += 12                                             # shorter than unhealthy_after_s: never "not working"
    d._new_ffmpeg()
    pictures(d, c, 3)
    assert d.healthy() and d.watching_since_mono == began and d.recording_wanted() is False


# ---------------------------------------------------------------------- working means a steady run of pictures
def test_a_stream_that_drops_after_two_pictures_is_not_a_working_detector() -> None:
    # min_frames 2 needs three pictures from one FFmpeg to confirm motion. Before, each picture kept the
    # detector "healthy": status "Watching for motion", no W-001, nothing recorded (17 restarts in 45 s with
    # something moving all the time, 2026-12-07).
    d, c = detector(unhealthy_after_s=15, min_frames=2)
    for _ in range(30):
        d._new_ffmpeg()
        moving(d, c, 2, every=1.0)
    assert d.motion_count == 0 and d.last_good_mono is None
    assert d.healthy() is False and d.warming_up() is False and d.recording_wanted() is True


def test_a_stream_that_drops_but_can_still_confirm_motion_is_working() -> None:
    d, c = detector(unhealthy_after_s=15, min_frames=2)
    for _ in range(10):
        d._new_ffmpeg()
        moving(d, c, 8)                                   # 2 s of pictures each time
        c.t += 1.0
    assert d.healthy() and d.motion_count > 0


def test_a_run_needs_min_frames_plus_one_pictures_and_a_second() -> None:
    d, c = detector(unhealthy_after_s=15, min_frames=4)
    pictures(d, c, 1.0)                                   # four pictures: one short of what min_frames 4 needs
    assert d.last_good_mono is None
    pictures(d, c, 0.25)
    assert d.healthy()
    d, c = detector(unhealthy_after_s=15, min_frames=1)
    pictures(d, c, 0.75)                                  # enough pictures, but not yet STEADY_MIN_S of them
    assert d.last_good_mono is None and STEADY_MIN_S == 1.0
    pictures(d, c, 0.5)
    assert d.healthy()


def test_pictures_handed_over_when_ffmpeg_gives_up_are_not_new_pictures() -> None:
    # The stream freezes; FFmpeg gives up after 10 s and hands over what it still held, all at once. Before,
    # these set the fail safe back: with unhealthy_after_s 5 it went on, off again, and on again.
    d, c = detector(unhealthy_after_s=15)
    pictures(d, c, 5)
    good = d.last_good_mono
    c.t += 10.0
    assert 10.0 > STEADY_GAP_MAX_S
    moving(d, c, 12, every=0.001)                         # the burst (with movement in it)
    assert d.last_good_mono == good and d.last_frame_mono == c.t
    c.t += 5.1
    assert d.healthy() is False and d.recording_wanted() is True
    # with the shortest setting the silence that ends a run is that setting
    d, c = detector(unhealthy_after_s=5)
    pictures(d, c, 5)
    good = d.last_good_mono
    c.t += 5.5
    pictures(d, c, 0.5, every=0.01)
    assert d.last_good_mono == good and d.healthy() is False


def test_key_frames_a_few_seconds_apart_are_a_steady_run() -> None:
    d, c = detector(unhealthy_after_s=15, min_frames=2)
    pictures(d, c, 12, every=4.0)                         # main-stream key frames 4 s apart: the third is enough
    assert d.healthy() and d.warming_up() is False
    d, c = detector(unhealthy_after_s=15, min_frames=2)
    pictures(d, c, 90, every=9.0)                         # further apart than STEADY_GAP_MAX_S: cannot detect in time
    assert d.healthy() is False and d.recording_wanted() is True


# ---------------------------------------------------------------------- one decoder thread
def test_the_detector_decodes_with_one_thread() -> None:
    for m in (MotionConfig(), MotionConfig(stream_path="stream2")):
        argv = detector_argv("ffmpeg", "rtsp://192.168.0.10:554/stream0", m)
        i = argv.index("-threads")
        assert argv[i + 1] == "1" and i < argv.index("-i") and argv.count("-threads") == 1


# ---------------------------------------------------------------------- a detector that is not working is reported
class Events:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, str, dict]] = []

    def add_event(self, severity: str, category: str, code: str, message: str, detail: dict | None = None) -> None:
        self.rows.append((severity, category, code, message, detail or {}))


def service(tmp_path: Path, schedule: dict | None, **motion: Any) -> tuple[Any, Any, Events]:
    """The recorder's own steps (RecorderService._motion_broken, _watch_detector) with a detector that can be
    told how it is."""
    conf = make_config(tmp_path, schedule=schedule or {}, motion={"markers": True, **motion})
    now = SimpleNamespace(wall=1_800_000_000.0)
    det = SimpleNamespace(ok=True, warm=False, restarts=3, last_error="no pictures for 30 s")
    det.healthy, det.warming_up = (lambda: det.ok), (lambda: det.warm)
    led = Events()
    svc = SimpleNamespace(cfg=conf, motion=det, ledger=led, _detector_down_epoch=None, _detector_ok_since=None,
                          _detector_flaps=0,
                          schedule=RecordingSchedule(conf.schedule) if schedule else None,
                          clock=SimpleNamespace(wall=lambda: now.wall, mono=lambda: now.wall))
    svc._motion_broken = lambda: RecorderService._motion_broken(svc)
    svc._mode_now = lambda: RecorderService._mode_now(svc)
    svc.step = lambda seconds=1.0: (setattr(now, "wall", now.wall + seconds), RecorderService._watch_detector(svc))
    return svc, det, led


RECORD_BY_DAY = {"enabled": True, "default": "record", "timezone": "UTC",
                 "weekly": [{"action": "motion", "days": ["daily"], "start": "00:00", "end": "00:01"}]}
MOTION_ALWAYS = {"enabled": True, "default": "motion", "timezone": "UTC"}


def test_a_detector_without_pictures_is_broken_in_every_period(tmp_path: Path) -> None:
    for i, sched in enumerate((None, RECORD_BY_DAY, MOTION_ALWAYS)):
        svc, det, _ = service(tmp_path / str(i), sched)
        assert svc._motion_broken() is False
        det.ok, det.warm = False, True                    # starting: not a fault yet
        assert svc._motion_broken() is False
        det.warm = False
        assert svc._motion_broken() is True, sched        # before: only with MOTION_ALWAYS
    svc, _, _ = service(tmp_path / "none", None)
    svc.motion = None                                     # no detector in use at all
    assert svc._motion_broken() is False


def test_the_recording_log_says_when_the_detector_stopped_and_came_back(tmp_path: Path) -> None:
    svc, det, led = service(tmp_path, None, stream_path="stream2")
    for _ in range(5):
        svc.step()
    assert led.rows == []
    det.ok = False
    for _ in range(40):
        svc.step()
    assert len(led.rows) == 1                             # said once
    sev, cat, code, msg, detail = led.rows[0]
    assert (sev, cat, code) == ("warning", "motion", "motion_detector_down") and "not marked" in msg
    assert detail == {"source": "second stream", "schedule_now": "record", "restarts": 3,
                      "last_error": "no pictures for 30 s"}
    det.ok = True
    for _ in range(59):                                   # hardening 2026-12-11: only after a minute of working
        svc.step()
    assert len(led.rows) == 1
    for _ in range(2):
        svc.step()
    assert len(led.rows) == 2 and led.rows[1][:3] == ("audit", "motion", "motion_detector_up")
    up = led.rows[1][4]
    assert up["not_working_s"] == 40.0 and up["not_working_since_utc"].endswith("Z") and up["stopped_again_meanwhile"] == 0
    assert up["working_since_utc"].endswith("Z")
    det.ok = False                                        # and again: a new pair
    det.last_error = "rtsp://admin:hunter2@192.168.0.10:554/stream2?user=admin&password=hunter2: " + "x" * 400
    svc.step()
    assert [r[2] for r in led.rows] == ["motion_detector_down", "motion_detector_up", "motion_detector_down"]
    said = led.rows[2][4]["last_error"]                   # what FFmpeg said goes into the log without the account
    assert "hunter2" not in said and "admin:" not in said and len(said) <= 200


def test_logging_the_detector_never_stops_the_recording_loop(tmp_path: Path) -> None:
    svc, det, led = service(tmp_path, MOTION_ALWAYS)

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("log unreachable")

    det.ok = False
    led.add_event = boom                                  # type: ignore[method-assign]
    svc.step()                                            # logged to the text log, not raised
    svc.motion = None
    svc.step()


def test_w001_is_shown_while_video_is_recorded_and_says_what_is_lost() -> None:
    def alerts(**kw: Any) -> dict[str, Any]:
        return {a.code: a for a in evaluate(base_measurements(**kw), 15.0, 3600.0, 20.0).alerts}

    a = alerts(motion_broken=True)["W-001"]
    assert a.message.startswith("Error W-001: Motion detection is not working. Recording continues.")
    assert "records all the time" in a.message and "motion is not marked" in a.message
    assert not a.recording_stopped
    assert "W-001" not in alerts()


# ---------------------------------------------------------------------- Status > Details > Motion
def test_the_status_row_says_what_a_broken_detector_costs_in_each_period() -> None:
    def row(**kw: Any) -> tuple[str, str]:
        return motion_row({"healthy": True, "warming_up": False, "waiting": False, "scheduled": True,
                           "mode_now": "motion", **kw})

    assert row() == ("watching; now: motion", "ok")
    assert row(waiting=True) == ("waiting for motion; now: motion", "ok")
    assert row(healthy=False) == ("detector not working: recording all the time; now: motion", "warning")
    assert row(healthy=False, mode_now="record") == (
        "detector not working: motion is not being marked in the recordings; now: record", "warning")
    # a pause records nothing: before, this row said "recording all the time" there too
    assert row(healthy=False, mode_now="pause") == ("detector not working; now: pause", "warning")
    assert row(healthy=False, warming_up=True) == ("starting; now: motion", "ok")
    # markers only, no schedule: before, "not in use" although the detector was running
    assert row(scheduled=False, mode_now="record") == ("watching; motion is marked in the recordings", "ok")
    assert row(scheduled=False, mode_now="record", healthy=False) == (
        "detector not working: motion is not being marked in the recordings", "warning")
    # a status file written by 0.3.30 (no "scheduled" key, a motion section only with a schedule)
    assert motion_row({"healthy": True, "mode_now": "record"}) == ("watching; now: record", "ok")


def test_a_detector_that_keeps_stopping_writes_one_pair_of_entries(tmp_path: Path) -> None:
    """Review 2026-12-10: no damping, so a flapping detector wrote an entry every few seconds."""
    svc, det, led = service(tmp_path, None, stream_path="stream2")
    det.ok = False
    svc.step()
    for _ in range(30):                                   # works 5 s, stops 5 s, for five minutes
        det.ok = True
        for _ in range(5):
            svc.step()
        det.ok = False
        for _ in range(5):
            svc.step()
    assert [r[2] for r in led.rows] == ["motion_detector_down"]
    det.ok = True
    for _ in range(61):
        svc.step()
    assert [r[2] for r in led.rows] == ["motion_detector_down", "motion_detector_up"]
    assert led.rows[1][4]["stopped_again_meanwhile"] == 30
