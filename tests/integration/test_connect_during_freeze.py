"""Validation finding F-VID-1 (2026-12-12), with real FFmpeg: a connection made while the camera is frozen, and
the camera starts sending late in the connect window.

FFmpeg holds a new connection's first seconds of media while it analyses the streams (about 5 s with the test
camera) and writes nothing until then. Before the fix, the recorder ended such an attempt as connect_timeout
although it was receiving, and the pictures it held were lost.
"""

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


def test_attempt_that_starts_receiving_late_in_the_connect_window_records(tmp_path: Path) -> None:
    cam = SimulatedCamera(fps=15).start()
    cam.freeze()                                    # accepts the connection, sends nothing
    # I/O timeout long enough that FFmpeg itself keeps waiting; connect timeout 4 s.
    h = Harness(tmp_path, cam.url, recording={"connect_timeout_s": 4, "io_timeout_s": 30, "stall_timeout_s": 15})
    try:
        h.start()
        wait_for(lambda: cam.client_count() >= 1, 15, what="the recorder's connection")
        time.sleep(2.5)                             # media from 2.5 s on: FFmpeg writes it ~5 s later
        resumed = time.time()
        cam.resume()
        h.wait_sealed(2, timeout=40)
    finally:
        h.stop()
        cam.stop()
    runs = h.runs()
    first = runs[0]
    assert first["end_reason"] != "connect_timeout", f"the receiving attempt was ended: {runs}"
    assert all(r["end_reason"] != "connect_timeout" for r in runs), runs
    segs = [s for s in h.segments() if s["run_id"] == first["run_id"]]
    assert segs, "the attempt made during the freeze must hold the footage"
    for s in segs:
        assert s["time_source"] == "run_anchor", s
        assert "time_from_file_mtime" not in json.loads(s["warnings"] or "[]")
    start = min(parse_iso_utc(s["start_utc"]) for s in segs)
    # The first footage is the first picture after the camera resumed (the stream needs a key picture: <= 1 s).
    assert -0.5 <= start - resumed <= 2.0, start - resumed
