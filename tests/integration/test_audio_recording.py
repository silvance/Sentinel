"""Recording the camera's sound (requirement change 2026-11-18; [camera] include_audio, off by default).

The real recorder with the simulated camera sending a 440 Hz tone. The simulator sends MPEG-TS, which carries
AAC and MP2 but not G.711: MP2 stands in for "a camera whose sound is not AAC". That G.711 copied into the
recording format cannot be read back, and that converting it works, was measured with the bundled FFmpeg
(docs/branches/audio-recording.md)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from conftest import requires_ffmpeg
from harness import Harness, contiguous, wait_for
from sentinel.hashing import sha256_file
from sentinel.sim.camera import SimulatedCamera

pytestmark = [pytest.mark.integration, requires_ffmpeg]


def streams(h: Harness, path: Path) -> list[tuple[str, str]]:
    cp = subprocess.run([h.cfg.tools.ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name",
                         "-of", "json", str(path)], capture_output=True, timeout=60)
    return [(s["codec_type"], s["codec_name"]) for s in json.loads(cp.stdout or b"{}").get("streams", [])]


def sound_codes(st: dict) -> list[str]:
    return [a["code"] for a in st.get("alerts", []) if a["code"].startswith("N-")]


def test_sound_is_converted_to_aac_and_the_video_is_still_copied(tmp_path: Path) -> None:
    with SimulatedCamera(fps=15, audio="mp2") as cam:
        h = Harness(tmp_path, cam.url, camera={"include_audio": True}).start()
        try:
            st = wait_for(lambda: (s := h.status()).get("recording", {}).get("audio", {}).get("stored") and s, 40,
                          what="the recording read back for its sound")
            audio = st["recording"]["audio"]
            assert audio["action"] == "aac" and audio["stored"]["codec"] == "aac" and not audio["suspended"]
            # 0.3.36: with native sound on (the default), Status also says the camera's own sound is kept
            assert audio["text"] == ("Recorded (AAC, 16000 Hz, 1 channel; converted by the recorder). The camera's "
                                     "own sound is kept unchanged as well")
            assert audio["native"] is True and audio["native_wanted"] is True
            assert st["overall"] == "RECORDING" and sound_codes(st) == []
            h.wait_sealed(4, timeout=40)
        finally:
            h.stop()
    segs = h.segments("FINALIZED")
    assert len(segs) >= 4 and {r["end_reason"] for r in h.runs()} == {"graceful_stop"}
    for a, b in zip(segs, segs[1:]):
        assert contiguous(a, b), "sound must not open gaps between files"
    for s in segs[:3]:
        assert streams(h, h.path(s)) == [("video", "h264"), ("audio", "aac")]
        assert json.loads(s["validation_detail"])["audio"] == {"codec": "aac", "sample_rate": 16000, "channels": 1}
        h.assert_sealed_integrity(s)
    assert "-c:v copy -c:a aac" in h.runs()[0]["command_redacted"]
    said = h.events("audio_recorded")
    assert len(said) == 1 and "converted to AAC by the recorder" in said[0]["message"]
    assert len(h.events("audio_enabled")) == 1 and not h.events("audio_missing")
    assert not [e for e in h.events() if e["severity"] == "error"]
    # (validation 2026-12-12, F-AUD-3) what the sound was converted FROM, in the hash-chained log, per run
    src = h.events("audio_source")
    assert len(src) == len([r for r in h.runs() if r["last_stream_time_s"]]) >= 1
    d = json.loads(src[0]["detail"])
    assert d["run_id"] == h.runs()[0]["run_id"] and d["audio_format"] == "aac" and d["converted_by_recorder"] is True
    assert d["camera_sound"]["codec"] == "mp2" and d["camera_sound"]["sample_rate"] == 16000
    assert d["camera_sound"]["channels"] == 1 and d["ffmpeg_stream_mapping"].endswith("-> aac (native)")
    assert d["stored_sound"]["codec"] == "aac" and d["stored_sound"]["bit_rate_requested_kbps"] == 96
    # native sound is on by default with sound (0.3.34): the camera's own sound is ALSO kept, in .mka files
    assert d["camera_sound_kept"] is True and d["native_sound_files"] is True
    assert src[0]["message"].startswith("Sound of this recording run: the camera sent MP2, 16000 Hz, 1 channel; the "
                                        "recorder converted it to AAC, 16000 Hz, 1 channel (lossy) for the video "
                                        "files. The camera's own sound is also kept unchanged")
    # FFmpeg's stream description is read, not kept as if it were a warning
    assert "-loglevel level+info" in h.runs()[0]["command_redacted"]
    for r in h.runs():
        assert "[info]" not in (r["end_detail"] or "") and "Stream mapping" not in (r["end_detail"] or "")


def test_sound_kept_as_the_camera_sends_it(tmp_path: Path) -> None:
    with SimulatedCamera(fps=15, audio="aac") as cam:
        h = Harness(tmp_path, cam.url, camera={"include_audio": True, "audio_format": "copy"}).start()
        try:
            st = wait_for(lambda: (s := h.status()).get("recording", {}).get("audio", {}).get("stored") and s, 40,
                          what="the recording read back for its sound")
            assert st["recording"]["audio"]["text"] == ("Recorded (AAC, 16000 Hz, 1 channel; as sent by the camera). "
                                                        "The camera's own sound is kept unchanged as well")
            h.wait_sealed(3, timeout=40)
        finally:
            h.stop()
    seg = h.segments("FINALIZED")[0]
    assert streams(h, h.path(seg)) == [("video", "h264"), ("audio", "aac")]
    cmd = h.runs()[0]["command_redacted"]
    assert "-map 0:a:0? -dn -sn -c copy" in cmd and "-c:a aac" not in cmd
    d = json.loads(h.events("audio_source")[0]["detail"])
    assert d["audio_format"] == "copy" and d["converted_by_recorder"] is False and d["camera_sound_kept"] is True
    assert d["camera_sound"]["codec"] == "aac" and d["ffmpeg_stream_mapping"] == "copy"
    assert "stored as sent (copied unchanged, not converted)" in h.events("audio_source")[0]["message"]


def test_sound_switched_on_but_the_camera_sends_none(tmp_path: Path) -> None:
    """The mic is not there yet: video is recorded as always, and the screen says the recordings have no sound."""
    with SimulatedCamera(fps=15) as cam:
        h = Harness(tmp_path, cam.url, camera={"include_audio": True}).start()
        try:
            st = wait_for(lambda: (s := h.status()) and "N-001" in sound_codes(s) and s, 40, what="N-001")
            assert st["overall"] == "RECORDING" or st["alerts"]            # video goes on
            assert st["recording"]["audio"]["text"] == "NOT recorded: the camera sends no sound"
            n = next(a for a in st["alerts"] if a["code"] == "N-001")
            assert "Video recording continues" in n["message"] and not n["recording_stopped"]
            h.wait_sealed(4, timeout=40)
        finally:
            h.stop()
    segs = h.segments("FINALIZED")
    assert len(segs) >= 4 and streams(h, h.path(segs[0])) == [("video", "h264")]
    assert "audio" not in json.loads(segs[0]["validation_detail"])
    assert len(h.events("audio_missing")) == 1 and not h.events("audio_recorded")
    assert {r["end_reason"] for r in h.runs()} == {"graceful_stop"}


def test_sound_is_not_recorded_unless_switched_on(tmp_path: Path) -> None:
    with SimulatedCamera(fps=15, audio="aac") as cam:
        h = Harness(tmp_path, cam.url).start()
        try:
            h.wait_sealed(3, timeout=40)
            st = h.status()
            assert "audio" not in st["recording"] and sound_codes(st) == []
        finally:
            h.stop()
    seg = h.segments("FINALIZED")[0]
    assert streams(h, h.path(seg)) == [("video", "h264")]
    assert "audio" not in json.loads(seg["validation_detail"])
    assert " -an " in h.runs()[0]["command_redacted"]
    assert not h.events("audio_enabled") and not h.events("audio_recorded") and not h.events("audio_source")
    assert "-loglevel warning" in h.runs()[0]["command_redacted"]          # without sound: as before


def test_review_drive_videos_have_the_sound(tmp_path: Path) -> None:
    from sentinel.db import Ledger
    from sentinel.export.engine import ReviewExporter
    from sentinel.export.target import ExportTarget
    from sentinel.media.probe import ffmpeg_version
    from sentinel.platform import get_platform
    from sentinel.recorder.integrity import IntegrityWorker

    with SimulatedCamera(fps=15, audio="mp2") as cam:
        h = Harness(tmp_path, cam.url, camera={"include_audio": True},
                    recording={"display_timezone": "America/New_York"}).start()
        try:
            h.wait_sealed(5, timeout=50)
        finally:
            h.stop()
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
    assert man["derivatives"]
    sums = next(root.glob("Manifests/*/SHA256SUMS.txt")).read_text("utf-8")
    listed = {f["path"]: f for f in man["files"]}
    for d in man["derivatives"]:
        a = d["audio"]
        assert a["included"] and a["in_originals"] == ["aac"] and a["in_every_source"] and a["export_step"] == "copy"
        assert a["made_by"].startswith("this MP4's sound is the sound of the original recording files (.ts), copied "
                                       "unchanged in this step")
        assert a["covered_by_picture_check"] is False
        # native sound (on by default with sound, 0.3.34): the camera's own sound is kept, and the statement says where
        assert [(o["made_by_recorder"], o["camera_sound"], o["camera_sound_kept"]) for o in a["sound_origin"]] == \
            [(True, "MP2, 16000 Hz, 1 channel", True)]
        assert "lossy AAC listening copy that the recorder made from the camera's sound, which the camera sent as " \
               "MP2, 16000 Hz, 1 channel. The camera's own sound is kept unchanged in the sound files (.mka) " \
               "exported beside the original recordings" in a["statement"]
        assert "does not cover the sound" in a["statement"]
        assert streams(h, root / d["path"]) == [("video", "h264"), ("audio", "aac")]
        assert d["content_check"]["level"]                       # the picture check ran as before
        assert "pictures only: the sound is not compared" in d["content_check"]["description"]
        # the camera's own sound (here MP2) is on the drive unchanged beside the originals, listed in SHA256SUMS
        # and the manifest
        assert a["native_sound_files"]
        for f in a["native_sound_files"]:
            assert f["path"].startswith("Originals/") and f["path"].endswith(".mka")
            assert sha256_file(root / f["path"])[0] == f["sha256"] and f"{f['sha256']}  {f['path']}" in sums
            assert listed[f["path"]]["kind"] == "audio" and listed[f["path"]]["native_sound"]["codec"] == "mp2"
            assert streams(h, root / f["path"]) == [("audio", "mp2")]
    assert man["sound"]["made_by_recorder"] == ["true"] and man["sound"]["camera_sound_kept"] is True
    assert all(o["sound"]["made_by_recorder"] is True for o in man["originals"])
    assert {o["exported_path"] for o in man["originals"] if o["native_sound_files"]}
    html = next(root.glob("Reports/*.html")).read_text("utf-8")
    assert "<b>Sound.</b>" in html and "with sound (AAC copy made by the recorder)" in html
    assert "lossy AAC listening copy that the recorder made" in html and "kept unchanged" in html
    assert "IF A VIDEO HAS SOUND" in (root / "README_FIRST.txt").read_text("utf-8")


def test_review_drive_with_native_sound_off_says_it_was_not_kept(tmp_path: Path) -> None:
    """[camera] native_audio = false (2026-12-12): the 0.3.33 recording; the export has no .mka files and its
    videos' sound note does not point at a native copy that does not exist."""
    from sentinel.db import Ledger
    from sentinel.export.engine import ReviewExporter
    from sentinel.export.target import ExportTarget

    with SimulatedCamera(fps=15, audio="mp2") as cam:
        h = Harness(tmp_path, cam.url, camera={"include_audio": True, "native_audio": False}).start()
        try:
            h.wait_sealed(4, timeout=50)
        finally:
            h.stop()
    assert "matroska" not in h.runs()[0]["command_redacted"] and not list(h.cfg.spool_path.rglob("*.mka"))
    assert not h.q("SELECT 1 FROM audio_files") and len(h.events("audio_native_off")) == 1
    led = Ledger(h.cfg.data_path / "sentinel.db")
    try:
        root = tmp_path / "drive"
        root.mkdir()
        res = ReviewExporter(h.cfg, ExportTarget(root, {"drive_uuid": "t-2", "label": "REVIEW"}), ledger=led,
                             allow_same_volume=True, operator_id="op").run()
        assert res.state == "COMPLETE", res
    finally:
        led.close()
    man = json.loads(next(root.glob("Manifests/*/Export_Manifest.json")).read_text("utf-8"))
    assert man["derivatives"] and not list(root.rglob("*.mka"))
    for d in man["derivatives"]:
        a = d["audio"]
        assert a["included"] and a["native_sound_files"] == [] and "The camera's own sound was not kept." in a["statement"]
        assert "kept unchanged" not in a["statement"]
        assert [o["camera_sound_kept"] for o in a["sound_origin"]] == [False]
    assert man["sound"]["camera_sound_kept"] is False
