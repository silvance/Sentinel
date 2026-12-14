"""Validation observation O-2 (2026-12-14): which video file a sound file is tied to depended on timing.

A native sound file is tied to the run's video file of the same number (``native_audio.associated_segment``) when it
is sealed. FFmpeg writes the sound output at once and the video output a moment later, so a sound file could be
listed as closed before the video file of its number existed; sealed then, it was tied to the video file before,
and the video file of its number had no sound file: the export said for it that the camera's own sound was not
kept. Seen in ``test_review_drive_videos_have_the_sound`` (2-second files), about once in 25 runs.

These tests run the real supervisor loop against a stand-in for FFmpeg that writes its two outputs in that order,
so the timing is exact and no camera is needed.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import make_config
from sentinel.db import Ledger
from sentinel.models import RunEndReason
from sentinel.platform import get_platform
from sentinel.recorder import native_audio
from sentinel.recorder import supervisor as supervisor_mod
from sentinel.recorder.native_audio import AudioJob
from sentinel.recorder.supervisor import RecordingSupervisor

# Stand-in for FFmpeg with the two outputs of ffmpeg_cmd.build_record_argv (the last argument is the sound files'
# pattern, in the run's folder). Sound files close every 0.6 s. The video output is late: video file 1 closes, and
# video file 2 begins, 0.7 s after sound file 2 has closed (FAKE_MODE "late"), or never (FAKE_MODE "never").
FAKE_FFMPEG = r'''
import os, sys, threading, time
run_dir = os.path.dirname(sys.argv[-1])
mode = os.environ.get("FAKE_MODE", "late")
quit_ = threading.Event()
def stdin():
    while True:
        b = sys.stdin.buffer.read(1)
        if not b or b == b"q":
            quit_.set()
            return
threading.Thread(target=stdin, daemon=True).start()
def report(t, end=False):
    sys.stdout.write(f"frame={int(t * 15)}\nout_time_us={int(t * 1e6)}\nprogress={'end' if end else 'continue'}\n")
    sys.stdout.flush()
def grow(name):
    with open(os.path.join(run_dir, name), "ab") as f:
        f.write(b"\x47" + b"\x00" * 187)
def listed(list_name, name, start, end):
    with open(os.path.join(run_dir, list_name), "a", newline="") as f:
        f.write(f"{name},{start:.6f},{end:.6f}\n")
steps = [
    (0.6, lambda: (listed("segments.csv", "seg_000000.ts", 0.0, 0.6), grow("seg_000001.ts"),
                   listed("audio.csv", "aud_000000.mka", 0.0, 0.6), grow("aud_000001.mka"))),
    (1.2, lambda: (listed("audio.csv", "aud_000001.mka", 0.6, 1.2), grow("aud_000002.mka"))),
    (1.8, lambda: (listed("audio.csv", "aud_000002.mka", 1.2, 1.8), grow("aud_000003.mka"))),
]
if mode == "late":
    steps.append((2.5, lambda: (listed("segments.csv", "seg_000001.ts", 0.6, 2.5), grow("seg_000002.ts"))))
else:
    steps.append((2.6, lambda: (listed("audio.csv", "aud_000003.mka", 1.8, 2.6), grow("aud_000004.mka"))))
grow("seg_000000.ts")
grow("aud_000000.mka")
t0 = time.monotonic()
while not quit_.is_set():
    t = time.monotonic() - t0
    while steps and t >= steps[0][0]:
        steps.pop(0)[1]()
    report(t)
    quit_.wait(0.05)
report(time.monotonic() - t0, end=True)
'''


class _Finalizer:
    """Notes, for each sound file when it is first handed over to be sealed, the video file it would be tied to
    at that moment (the finaliser seals it right away) and whether FFmpeg was still running."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.sup: RecordingSupervisor | None = None
        self.tied: dict[str, tuple[int | None, bool]] = {}

    def submit(self, job: object) -> None:
        if not isinstance(job, AudioJob) or job.filename in self.tied:
            return
        m = native_audio.AUDIO_RE.match(job.filename)
        assert m and self.sup is not None
        seg_id = native_audio.associated_segment(self.ledger, job.run_id, int(m.group(1)))
        rows = self.ledger.query("SELECT seq FROM segments WHERE segment_id=?", (seg_id,)) if seg_id else []
        with self.sup.live.lock:
            running = self.sup.live.ffmpeg_running
        self.tied[job.filename] = (int(rows[0]["seq"]) if rows else None, running)


class _Storage:
    def sample(self) -> SimpleNamespace:
        return SimpleNamespace(level=SimpleNamespace(value="ok"), free_bytes=10**12)


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, stop_after_s: float
         ) -> dict[str, tuple[int | None, bool]]:
    script = tmp_path / "fake_ffmpeg.py"
    script.write_text(FAKE_FFMPEG, "utf-8")
    real_popen = subprocess.Popen

    def popen(argv: list[str], **kw: object) -> subprocess.Popen[bytes]:
        return real_popen([sys.executable, str(script), *argv[1:]], **kw)   # type: ignore[call-overload]

    monkeypatch.setattr(supervisor_mod.subprocess, "Popen", popen)
    monkeypatch.setenv("FAKE_MODE", mode)
    cfg = make_config(tmp_path, camera={"include_audio": True})
    cfg.spool_path.mkdir(parents=True, exist_ok=True)
    cfg.data_path.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(cfg.data_path / "sentinel.db")
    try:
        stop = threading.Event()
        fin = _Finalizer(ledger)
        sup = RecordingSupervisor(cfg, ledger, get_platform(), _Storage(), fin,  # type: ignore[arg-type]
                                  cfg.camera.url, stop)
        fin.sup = sup
        sup._native_probed, sup._native_ok = True, True      # the camera sends sound: no probe of a real camera
        sup.cam_dir.mkdir(parents=True, exist_ok=True)
        timer = threading.Timer(stop_after_s, stop.set)
        timer.daemon = True
        timer.start()
        outcome = sup.run_once()
        assert outcome.reason is RunEndReason.GRACEFUL_STOP, outcome
        assert "aud_%06d.mka" in ledger.query("SELECT command_redacted c FROM recording_runs")[0]["c"]
        return fin.tied
    finally:
        ledger.close()


def test_a_sound_file_waits_for_the_video_file_of_its_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sound file 2 is listed as closed 0.7 s before video file 2 exists. It is sealed only once video file 2 is in
    the recording log, and tied to it (before the fix: sealed at once and tied to video file 1)."""
    tied = _run(tmp_path, monkeypatch, "late", 3.6)
    assert tied["aud_000000.mka"] == (0, True) and tied["aud_000001.mka"] == (1, True)
    assert tied["aud_000002.mka"] == (2, True), tied
    assert tied["aud_000003.mka"] == (2, False), tied      # cut off by the stop: sealed at the run's end


def test_the_wait_ends_when_the_next_sound_file_has_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The video file of its number never comes while the run goes on: the sound file is sealed when the next sound
    file has closed too (tied to the run's last video file before it), not left unsealed until the run ends."""
    tied = _run(tmp_path, monkeypatch, "never", 3.6)
    assert tied["aud_000002.mka"] == (1, True), tied
    assert tied["aud_000003.mka"] == (1, False) and tied["aud_000004.mka"] == (1, False), tied


def test_the_rule_for_sealing_a_closed_sound_file() -> None:
    assert native_audio.tie_is_settled(2, [0, 1, 2], 0)            # the video file of its number is there
    assert native_audio.tie_is_settled(2, [0, 3], 0)               # a later one is: its own will not come
    assert not native_audio.tie_is_settled(2, [0, 1], 0)           # not yet
    assert not native_audio.tie_is_settled(0, [], 0)
    assert native_audio.tie_is_settled(2, [0, 1], 1)               # the next sound file has closed too
