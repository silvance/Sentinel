"""Validation finding F-VID-1 (2026-12-12): the connect timeout ended a connection that was recording.

FFmpeg holds the first seconds of a new connection's media in memory while it analyses the streams, writes them
in one burst, and reports progress up to a second later. A camera that began sending late in the connect window
was being recorded when the recorder ended the attempt as ``connect_timeout``; its files were then timed from
the file date. These tests run the real supervisor loop against a stand-in for FFmpeg that behaves that way, so
the timing is exact and no camera is needed.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import make_config
from sentinel.db import Ledger
from sentinel.models import RunEndReason
from sentinel.platform import get_platform
from sentinel.recorder import supervisor as supervisor_mod
from sentinel.recorder.supervisor import RecordingSupervisor

# Stand-in for FFmpeg: the last argument is the output pattern (ffmpeg_cmd.build_record_argv). Behaviour from
# the environment: hold media for FAKE_HOLD_S (stream analysis), then write a file; report progress
# FAKE_REPORT_S later; FAKE_MODE "silent" never writes anything, "no_progress" writes once and never reports.
FAKE_FFMPEG = r'''
import os, sys, threading, time
out = sys.argv[-1].replace("%06d", "000000")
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
t0 = time.monotonic()
if mode == "silent":
    quit_.wait()
    sys.exit(255)
quit_.wait(float(os.environ.get("FAKE_HOLD_S", "0")))
held = time.monotonic() - t0
with open(out, "ab") as f:
    f.write(b"\x47" + b"\x00" * 187)
if mode == "no_progress":
    quit_.wait()
    sys.exit(255)
quit_.wait(float(os.environ.get("FAKE_REPORT_S", "0")))
while not quit_.is_set():
    report(time.monotonic() - t0)
    with open(out, "ab") as f:
        f.write(b"\x47" + b"\x00" * 187)
    quit_.wait(0.25)
report(time.monotonic() - t0, end=True)
'''


class _Finalizer:
    def __init__(self) -> None:
        self.jobs: list[object] = []

    def submit(self, job: object) -> None:
        self.jobs.append(job)


class _Storage:
    def sample(self) -> SimpleNamespace:
        return SimpleNamespace(level=SimpleNamespace(value="ok"), free_bytes=10**12)


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_after_s: float | None, **recording: float
         ) -> tuple[supervisor_mod.RunOutcome, float, Ledger]:
    script = tmp_path / "fake_ffmpeg.py"
    script.write_text(FAKE_FFMPEG, "utf-8")
    real_popen = subprocess.Popen

    def popen(argv: list[str], **kw: object) -> subprocess.Popen[bytes]:
        return real_popen([sys.executable, str(script), *argv[1:]], **kw)   # type: ignore[call-overload]

    monkeypatch.setattr(supervisor_mod.subprocess, "Popen", popen)
    cfg = make_config(tmp_path, recording=recording)
    cfg.spool_path.mkdir(parents=True, exist_ok=True)
    cfg.data_path.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(cfg.data_path / "sentinel.db")
    stop = threading.Event()
    sup = RecordingSupervisor(cfg, ledger, get_platform(), _Storage(), _Finalizer(),  # type: ignore[arg-type]
                              cfg.camera.url, stop)
    sup.cam_dir.mkdir(parents=True, exist_ok=True)
    if stop_after_s is not None:
        timer = threading.Timer(stop_after_s, stop.set)
        timer.daemon = True
        timer.start()
    t0 = time.monotonic()
    outcome = sup.run_once()
    return outcome, time.monotonic() - t0, ledger


def test_media_written_after_the_connect_timeout_keeps_the_attempt(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """The camera sends late in the connect window: FFmpeg writes its burst after connect_timeout_s and reports
    progress a second later. The attempt records; it is not ended as connect_timeout (it was before the fix)."""
    monkeypatch.setenv("FAKE_MODE", "late")
    monkeypatch.setenv("FAKE_HOLD_S", "1.5")
    monkeypatch.setenv("FAKE_REPORT_S", "1.0")
    outcome, _elapsed, ledger = _run(tmp_path, monkeypatch, 4.5, connect_timeout_s=1.0)
    try:
        assert outcome.reason is RunEndReason.GRACEFUL_STOP, outcome
        assert outcome.media_seconds > 1.5
        run = ledger.query("SELECT anchor_utc, end_reason FROM recording_runs")[0]
        assert run["end_reason"] == "graceful_stop" and run["anchor_utc"], "the run must be timed from the stream"
    finally:
        ledger.close()


def test_written_media_counts_before_the_first_progress_report(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """The burst is on disk but FFmpeg has not reported yet when the extended deadline passes: the files are the
    evidence, so the attempt is not ended as connect_timeout."""
    monkeypatch.setattr(supervisor_mod, "STREAM_ANALYSIS_ALLOWANCE_S", 1.0)
    monkeypatch.setenv("FAKE_MODE", "late")
    monkeypatch.setenv("FAKE_HOLD_S", "1.5")      # written before connect + allowance (2.0 s)
    monkeypatch.setenv("FAKE_REPORT_S", "1.5")    # first report after it (3.0 s)
    outcome, _elapsed, ledger = _run(tmp_path, monkeypatch, 4.5, connect_timeout_s=1.0)
    try:
        assert outcome.reason is RunEndReason.GRACEFUL_STOP, outcome
        assert outcome.media_seconds > 3.0
    finally:
        ledger.close()


def test_a_camera_that_never_sends_is_still_a_connect_timeout(tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """The protection the connect timeout exists for: the connection is accepted, no media ever comes, and FFmpeg
    itself does not give up. The attempt ends as connect_timeout after connect_timeout_s plus the allowance."""
    monkeypatch.setattr(supervisor_mod, "STREAM_ANALYSIS_ALLOWANCE_S", 1.5)
    monkeypatch.setenv("FAKE_MODE", "silent")
    outcome, elapsed, ledger = _run(tmp_path, monkeypatch, None, connect_timeout_s=1.0)
    try:
        assert outcome.reason is RunEndReason.CONNECT_TIMEOUT and outcome.media_seconds == 0.0
        assert 2.5 <= elapsed < 8.0
    finally:
        ledger.close()


def test_output_that_stops_growing_without_progress_is_a_stall(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Written media without a progress report cannot keep an attempt alive for ever: once the files stop growing
    for stall_timeout_s the attempt ends as a stall, like a run whose stream time stops advancing."""
    monkeypatch.setenv("FAKE_MODE", "no_progress")
    monkeypatch.setenv("FAKE_HOLD_S", "0.3")
    outcome, elapsed, ledger = _run(tmp_path, monkeypatch, 20.0, connect_timeout_s=1.0, stall_timeout_s=1.5)
    try:
        assert outcome.reason is RunEndReason.STALL, outcome
        assert elapsed < 10.0
    finally:
        ledger.close()


# ---------------------------------------------------------------------- times from the file date are flagged
class _Platform:
    def fsync_file(self, _p: Path) -> None: ...
    def fsync_dir(self, _p: Path) -> None: ...
    def seal_read_only(self, _p: Path) -> None: ...


class _Store:
    def record_segment(self, *_a: object) -> None: ...


def _seal_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, anchor: str | None) -> dict:
    from sentinel.media.probe import ProbeResult
    from sentinel.models import SegmentState
    from sentinel.recorder import finalizer as finalizer_mod

    cfg = make_config(tmp_path)
    cfg.data_path.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(cfg.data_path / "sentinel.db")
    try:
        ledger.create_run(run_id="R1", camera_id="CAM01", directory="CAM01/R1", launched_utc="2026-12-12T04:45:36.000000Z",
                          launch_mono=1.0, display_timezone="UTC", app_version="test", time_method="drift_v1",
                          anchor_utc=anchor, end_reason="connect_timeout", ended_utc="2026-12-12T04:45:56.000000Z")
        path = cfg.spool_path / "CAM01" / "R1" / "seg_000000.ts"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\x47" + b"\x00" * 187)
        sid = ledger.insert_segment(camera_id="CAM01", run_id="R1", seq=0, rel_path="CAM01/R1/seg_000000.ts")
        ledger.transition(sid, SegmentState.CLOSED, stream_start_s=0.0, stream_end_s=4.0)
        res = ProbeResult(True, codec="h264", duration_s=4.0, first_pts_s=1.4, last_pts_s=5.333, packet_count=60,
                          keyframe_count=4, frame_interval_s=1 / 15)
        monkeypatch.setattr(finalizer_mod, "probe_segment", lambda *a, **k: res)
        fin = finalizer_mod.Finalizer(cfg, ledger, _Platform(), _Store(), None)  # type: ignore[arg-type]
        fin.process_segment(sid, "closed")
        return dict(ledger.get_segment(sid))
    finally:
        ledger.close()


def test_a_file_timed_from_its_date_is_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No stream timing at all (no progress report was read): the file date is the fallback, and the file carries
    clock_anomaly as well as the warning, so the export warns and the time statement lists it."""
    seg = _seal_one(tmp_path, monkeypatch, None)
    assert seg["time_source"] == "file_mtime" and seg["clock_anomaly"] == 1
    assert "time_from_file_mtime" in seg["warnings"]


def test_a_file_timed_from_the_stream_is_not_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seg = _seal_one(tmp_path, monkeypatch, "2026-12-12T04:45:50.000000Z")
    assert seg["time_source"] == "run_anchor" and seg["clock_anomaly"] == 0
    assert seg["start_utc"] == "2026-12-12T04:45:50.000000Z" and "time_from_file_mtime" not in seg["warnings"]
