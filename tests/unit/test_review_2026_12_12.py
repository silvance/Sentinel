"""Fixes from the look-over of 0.3.34/0.3.35 (2026-12-12), released as 0.3.36."""

from __future__ import annotations

import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from test_audio import base_measurements

from sentinel.alerts import CATALOG, Severity
from sentinel.clock import iso_utc
from sentinel.db import Ledger
from sentinel.export.ledger import ExportLedger
from sentinel.export.planner import PlanError, Planner
from sentinel.models import SegmentState
from sentinel.recorder import audio
from sentinel.status import evaluate


def _u(t: float) -> str:
    return iso_utc(1_800_000_000 + t)


# ---------------------------------------------------------------------- a missing sealed sound file stops the export
def test_a_missing_sealed_sound_file_stops_the_export_like_a_missing_video_file(tmp_path: Path) -> None:
    """Before: the planner left the sound file out without a word, and the export then said the camera's own
    sound "was not kept". A sealed sound file is evidence like the video file (E-006)."""
    spool = tmp_path / "spool"
    led = Ledger(tmp_path / "data" / "sentinel.db")
    try:
        led.create_run(run_id="R1", camera_id="CAM01", directory="CAM01/R1", launched_utc=_u(0), launch_mono=1.0,
                       display_timezone="UTC", app_version="t")
        rel = "CAM01/R1/seg_000000.ts"
        (spool / rel).parent.mkdir(parents=True)
        (spool / rel).write_bytes(b"x")
        seg = led.insert_segment(camera_id="CAM01", run_id="R1", seq=0, rel_path=rel)
        led.transition(seg, SegmentState.CLOSED, start_utc=_u(0), end_utc=_u(10), time_source="run_anchor")
        led.seal(seg, SegmentState.FINALIZED, dict(sha256="00" * 32, size_bytes=1, duration_s=10.0,
                                                   sealed_utc=_u(11)), [], None, [])
        sound = spool / "CAM01/R1/aud_000000.mka"
        sound.write_bytes(b"sound")
        led.seal_audio({"camera_id": "CAM01", "run_id": "R1", "seq": 0, "segment_id": seg,
                        "rel_path": "CAM01/R1/aud_000000.mka", "state": "FINALIZED", "codec": "pcm_s16be",
                        "sample_rate": 16000, "channels": 1, "start_utc": _u(0), "end_utc": _u(10),
                        "size_bytes": 5, "sha256": "ab" * 32, "sealed_utc": _u(11)}, [])
        ExportLedger(led)
        planner = Planner(led, spool, "CAM01", ZoneInfo("UTC"))
        plan = planner.plan("DRIVE-1", None, 10 ** 12)
        assert plan is not None and [i.source_rel_path for i in plan.items if i.kind == "audio"] == \
            ["CAM01/R1/aud_000000.mka"]
        sound.unlink()
        with pytest.raises(PlanError) as exc:
            planner.plan("DRIVE-2", None, 10 ** 12)
        assert exc.value.code == "E-006" and exc.value.detail["rel_path"] == "CAM01/R1/aud_000000.mka"
        assert "sound file" in str(exc.value)
    finally:
        led.close()


# ---------------------------------------------------------------------- the conversion is read from output #0 only
L16_BOTH_OUTPUTS = """\
Input #0, rtsp, from 'rtsp://camera/stream':
  Stream #0:0: Video: h264 (High), yuv420p, 1280x720, 30 fps
  Stream #0:1: Audio: pcm_s16be, 16000 Hz, mono, s16, 256 kb/s
Stream mapping:
  Stream #0:0 -> #0:0 (copy)
  Stream #0:1 -> #1:0 (copy)
  Stream #0:1 -> #0:1 (pcm_s16be (native) -> aac (native))
Output #0, segment, to 'seg_%06d.ts':
  Stream #0:0: Video: h264 (High), yuv420p, 1280x720
  Stream #0:1: Audio: aac (LC), 16000 Hz, mono, fltp, 96 kb/s
Output #1, segment, to 'aud_%06d.mka':
  Stream #1:0: Audio: pcm_s16be, 16000 Hz, mono, s16, 256 kb/s
"""


def test_the_native_copy_line_is_never_read_as_not_converted() -> None:
    """With native sound FFmpeg maps the camera's sound twice: converted into the video files (output #0) and
    copied into the sound files (output #1). Whatever order it prints them in, "converted" comes from output #0."""
    notes = audio.StreamNotes()
    for line in L16_BOTH_OUTPUTS.splitlines():
        notes.feed(line)
    assert notes.mapping == "pcm_s16be (native) -> aac (native)" and audio.converted("aac", notes.mapping) is True
    assert notes.stored_sound["codec"] == "aac" and notes.camera_sound["codec"] == "pcm_s16be"


# ---------------------------------------------------------------------- native sound not kept is said (N-003)
def test_status_says_whether_the_cameras_own_sound_is_kept() -> None:
    aac = {"video": True, "codec": "aac", "sample_rate": 16000, "channels": 1}
    plain = "Recorded (AAC, 16000 Hz, 1 channel; converted by the recorder)"
    assert audio.status_text("aac", aac, False) == plain == audio.status_text("aac", aac, False, None)
    assert audio.status_text("aac", aac, False, True) == plain + ". The camera's own sound is kept unchanged as well"
    assert audio.status_text("aac", aac, False, False) == plain + ". The camera's own sound is NOT being kept"
    # nothing is added where there is no sound to keep, or sound is off for now
    assert audio.status_text("aac", {"codec": None}, False, False) == "NOT recorded: the camera sends no sound"
    assert audio.status_text("off", None, True, False).startswith("Switched off")


def test_alert_n003_when_the_cameras_own_sound_is_wanted_and_not_kept() -> None:
    def codes(**kw: object) -> list[str]:
        m = base_measurements()
        for k, v in kw.items():
            setattr(m, k, v)
        return [a.code for a in evaluate(m, 6.0, 2.0, 10.0).alerts]

    assert "N-003" not in codes()
    assert "N-003" in codes(audio_native_missing=True)
    # the stronger sound alerts speak alone; and none of them while no video is recorded
    assert "N-003" not in codes(audio_native_missing=True, audio_missing=True)
    assert "N-003" not in codes(audio_native_missing=True, audio_suspended=True)
    assert "N-003" not in codes(audio_native_missing=True, ffmpeg_running=False)
    d = CATALOG["N-003"]
    assert "Video recording continues" in d.action and not d.stops_recording and Severity.WARNING
