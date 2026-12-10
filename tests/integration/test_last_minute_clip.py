"""The last minute of the recording while the recorder is still writing the file (sentinel.lastminute, 0.3.31):
the real recorder with the simulated camera and 15-minute files, so the file is far from finished."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from conftest import requires_ffmpeg
from harness import Harness, wait_for
from sentinel import lastminute
from sentinel.sim.camera import SimulatedCamera

pytestmark = [pytest.mark.integration, requires_ffmpeg]


def test_the_last_seconds_of_the_file_being_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lastminute.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    with SimulatedCamera(fps=15, motion=[(0, 10_000)]) as cam:
        h = Harness(tmp_path / "rec", cam.url, recording={"segment_seconds": 900}).start()
        try:
            wait_for(lambda: h.status().get("overall") == "RECORDING", 30, what="RECORDING")
            time.sleep(25)
            folder = h.cfg.spool_path / h.cfg.camera.id
            src = lastminute.newest_recording(folder)
            assert src is not None and src.name == "seg_000000.ts"
            size_before = src.stat().st_size
            lines: list[str] = []
            code, clip = lastminute.last_minute(h.cfg.tools.ffmpeg, h.cfg.tools.ffprobe, folder, 10, lines.append)
            assert code == 0 and clip is not None and clip.stat().st_size > 0, lines
            assert lines[0] == f"From {src.parent.name}/seg_000000.ts, which the recorder is writing now."
            assert lines[1].startswith("Picture: H.264, ") and lines[2] == "Sound: none in the recording."
            seconds = float(lines[1].split("; ")[-1].split(" s in the clip")[0])
            assert 8.0 <= seconds <= 10.5, lines[1]               # from the key frame at or before 10 s from the end
            # the whole file is taken when it is shorter than asked
            lines.clear()
            assert lastminute.last_minute(h.cfg.tools.ffmpeg, h.cfg.tools.ffprobe, folder, 300, lines.append)[0] == 0
            longer = float(lines[1].split("; ")[-1].split(" s in the clip")[0])
            assert 20.0 <= longer <= 300.0
            time.sleep(3)
            assert src.stat().st_size > size_before               # the recorder went on writing
            st = h.status()
            assert st["overall"] == "RECORDING" and [a["code"] for a in st["alerts"]] == ["Z-001"]
        finally:
            h.stop()
    segs = h.segments()
    assert [s["state"] for s in segs] == ["FINALIZED"] and segs[0]["sha256"]   # sealed as usual afterwards
    assert not [e for e in h.events() if e["severity"] == "error"]
    assert not [e for e in h.events() if "lastminute" in json.dumps(dict(e))]  # nothing about it in the log
    assert lastminute.delete_clip()
