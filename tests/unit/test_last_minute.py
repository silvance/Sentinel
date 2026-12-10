"""The last minute of the recording, to play now (sentinel.lastminute; owner request 2026-12-10, 0.3.31)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sentinel import lastminute
from sentinel.lastminute import cut_argv, last_minute, newest_recording, run_last_minute


@pytest.fixture(autouse=True)
def own_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lastminute.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))


def seg(folder: Path, run: str, n: int, mtime: float) -> Path:
    p = folder / run / f"seg_{n:06d}.ts"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x47" * 188)
    os.utime(p, (mtime, mtime))
    return p


def test_the_newest_recording_is_the_one_written_to_last(tmp_path: Path) -> None:
    cam = tmp_path / "spool" / "CAM01"
    assert newest_recording(cam) is None                                  # no folder yet
    seg(cam, "20261208T194014Z-60fcd768", 5, 1000.0)
    newest = seg(cam, "20261208T210943Z-81e5cd2a", 1, 3000.0)             # a later run
    seg(cam, "20261208T210943Z-81e5cd2a", 0, 2000.0)
    (cam / "20261208T210943Z-81e5cd2a" / "segments.csv").write_text("x")
    (cam / "20261208T210943Z-81e5cd2a" / "seg_000001.framehash.txt").write_text("x")
    assert newest_recording(cam) == newest


def test_the_cut_reads_the_end_and_copies_the_video() -> None:
    argv = cut_argv("ffmpeg", Path("C:/spool/CAM01/run/seg_000003.ts"), Path("C:/tmp/last-minute.mp4"), 60)
    assert argv[argv.index("-sseof") + 1] == "-60" and argv.index("-sseof") < argv.index("-i")
    assert argv[argv.index("-c:v") + 1] == "copy" and argv[argv.index("-c:a") + 1] == "aac"
    assert "-tag:v" not in argv and argv[-1].endswith("last-minute.mp4")
    hevc = cut_argv("ffmpeg", Path("a.ts"), Path("b.mp4"), 30, hevc=True)
    assert hevc[hevc.index("-tag:v") + 1] == "hvc1"


def test_without_a_recording_it_says_so(tmp_path: Path) -> None:
    lines: list[str] = []
    assert last_minute("ffmpeg", "ffprobe", tmp_path / "none", 60, lines.append) == (4, None)
    assert lines[0].startswith("No recording was found")
    cfg = SimpleNamespace(camera=SimpleNamespace(pending=True))
    lines.clear()
    assert run_last_minute(cfg, 60, lines.append) == 2 and "No camera" in lines[0]


def test_it_says_whether_the_recorder_is_still_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cam = tmp_path / "CAM01"
    src = seg(cam, "run1", 0, 10_000.0)
    seen: list[list[str]] = []

    def fake_run(argv: list[str], timeout: float) -> Any:
        seen.append(argv)
        if argv[-1].endswith(".mp4") and "-sseof" in argv:
            Path(argv[-1]).write_bytes(b"clip")
        out = b"h264" if "codec_name" in argv and "-select_streams" in argv else (
            b'{"streams": [{"codec_type": "video", "codec_name": "h264", "width": 2560, "height": 1440, '
            b'"avg_frame_rate": "15/1", "duration": "59.4", "nb_read_packets": "891"}]}')
        return SimpleNamespace(stdout=out, stderr=b"", returncode=0)

    monkeypatch.setattr(lastminute, "_run", fake_run)
    lines: list[str] = []
    code, clip = last_minute("ffmpeg", "ffprobe", cam, 60, lines.append, now=lambda: 10_005.0)
    assert code == 0 and clip == lastminute.clip_path() and clip.read_bytes() == b"clip"
    assert lines[0] == "From run1/seg_000000.ts, which the recorder is writing now."
    assert lines[1] == "Picture: H.264, 2560x1440, 15 pictures a second; 59.4 s in the clip (891 pictures)."
    assert lines[2] == "Sound: none in the recording." and lines[-1].startswith("It is a copy, not evidence")
    cut = next(a for a in seen if "-sseof" in a)
    assert cut[cut.index("-i") + 1] == str(src) and "-tag:v" not in cut
    lines.clear()
    last_minute("ffmpeg", "ffprobe", cam, 60, lines.append, now=lambda: 10_000.0 + 3600)
    assert lines[0].startswith("From run1/seg_000000.ts. The recorder is not writing to it now: it ended at ")
    assert lastminute.delete_clip() and not clip.exists() and not clip.parent.exists()


def test_seconds_are_kept_within_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seg(tmp_path / "CAM01", "run1", 0, time.time())
    asked: list[str] = []

    def fake_run(argv: list[str], timeout: float) -> Any:
        if "-sseof" in argv:
            asked.append(argv[argv.index("-sseof") + 1])
        return SimpleNamespace(stdout=b"", stderr=b"", returncode=1)

    monkeypatch.setattr(lastminute, "_run", fake_run)
    for s in (1, 60, 10_000):
        assert last_minute("ffmpeg", "ffprobe", tmp_path / "CAM01", s, lambda _l: None)[0] == 4
    assert asked == ["-5", "-60", "-300"]
