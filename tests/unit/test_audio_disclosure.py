"""What the recorded sound was made from, said in the recording log and in the export (validation 2026-12-12,
findings F-AUD-1, F-AUD-3, F-AUD-4, F-AUD-5).

* The recording log gets one ``audio_source`` event per run with sound: the camera's format as the recorder's
  own FFmpeg read it (codec, rate, channels, bits per sample), what was stored, and whether it was converted.
* The export says, per video and overall, that the AAC is a lossy listening copy made by the recorder from
  the camera's <format>, that the camera's own sound was not kept, and that the picture checks do not cover
  sound. "Copied unchanged" is said only of the step from the original .ts file to the MP4.
* One function (``audio.sound_statement``) words all of it; it has a hook for a kept native sound file.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from conftest import make_config
from sentinel.db import Ledger
from sentinel.export.manifest import README_TEXT, ManifestBuilder
from sentinel.export.planner import Planner
from sentinel.recorder import audio
from sentinel.recorder.ffmpeg_cmd import build_record_argv
from sentinel.recorder.supervisor import RecordingSupervisor

# What the bundled FFmpeg (n9.0.2) writes at "-loglevel level+info" for a camera sending L16 (abridged; measured
# 2026-12-12 with a NUT file holding pcm_s16be at 16 kHz, and the RTSP form of the input line).
L16_STDERR = """\
[info] Input #0, rtsp, from 'rtsp://192.0.2.5/stream0':
[info]   Metadata:
[info]     title           : SentinelCam
[info]   Duration: N/A, start: 0.000000, bitrate: N/A
[info]   Stream #0:0: Video: h264 (High), yuv420p(progressive), 1920x1080, 15 fps, 15 tbr, 90k tbn
[info]   Stream #0:1: Audio: pcm_s16be, 16000 Hz, mono, s16, 256 kb/s
[aist#0:1/pcm_s16be @ 000002735ebeadc0] [warning] Guessed Channel Layout: mono
[info] Stream mapping:
[info]   Stream #0:0 -> #0:0 (copy)
[info]   Stream #0:1 -> #0:1 (pcm_s16be (native) -> aac (native))
[info] Press [q] to stop, [?] for help
[segment @ 000002735ebf0900] [info] Opening 'seg_000000.ts' for writing
[info] Output #0, segment, to 'seg_%06d.ts':
[info]   Stream #0:0: Video: h264 (High), yuv420p(progressive), 1920x1080, q=2-31, 15 fps, 15 tbr, 90k tbn
[info]   Stream #0:1: Audio: aac (LC), 16000 Hz, mono, fltp, 96 kb/s
[segment @ 000002735ebf0900] [info] Opening 'seg_000001.ts' for writing
[rtsp @ 000002735ebeb000] [warning] max delay reached. need to consume packet
"""
MULAW_LINE = "[info]   Stream #0:1: Audio: pcm_mulaw, 8000 Hz, mono, s16, 64 kb/s"
AAC_CAMERA = """\
[info] Input #0, rtsp, from 'rtsp://192.0.2.5/stream0':
[info]   Stream #0:0: Video: h264 (Main), yuv420p, 1280x720, 25 fps, 25 tbr, 90k tbn
[info]   Stream #0:1: Audio: aac (LC), 16000 Hz, mono, fltp
[info] Stream mapping:
[info]   Stream #0:0 -> #0:0 (copy)
[info]   Stream #0:1 -> #0:1 (copy)
"""


def _notes(text: str) -> audio.StreamNotes:
    n = audio.StreamNotes()
    for line in text.splitlines():
        level, rest = audio.split_level(line)
        if level in audio.QUIET_LEVELS:
            n.feed(rest)
    return n


# ---------------------------------------------------------------------- reading FFmpeg's description
def test_the_camera_format_is_read_from_the_recorders_ffmpeg() -> None:
    n = _notes(L16_STDERR)
    assert n.camera_sound == {"codec": "pcm_s16be", "sample_rate": 16000, "channel_layout": "mono", "channels": 1,
                              "sample_format": "s16", "bit_rate_kbps": 256, "bits_per_sample": 16}
    assert n.mapping == "pcm_s16be (native) -> aac (native)"
    assert n.stored_sound["codec"] == "aac" and n.stored_sound["profile"] == "LC"
    assert n.stored_sound["sample_rate"] == 16000 and n.stored_sound["channels"] == 1
    mu = _notes(L16_STDERR.replace("[info]   Stream #0:1: Audio: pcm_s16be, 16000 Hz, mono, s16, 256 kb/s",
                                   MULAW_LINE).replace("pcm_s16be (native)", "pcm_mulaw (native)"))
    assert mu.camera_sound["codec"] == "pcm_mulaw" and mu.camera_sound["bits_per_sample"] == 8
    assert mu.camera_sound["sample_rate"] == 8000
    assert audio.parse_stream_description("pcm_s16le, 48000 Hz, 2 channels, s16, 1536 kb/s")["channels"] == 2
    assert audio.parse_stream_description("aac (LC), 48000 Hz, stereo, fltp")["channels"] == 2
    assert audio.split_level("[rtsp @ 0x1] [warning] max delay reached") == \
        ("warning", "[rtsp @ 0x1] max delay reached")
    assert audio.split_level("[info] Stream mapping:") == ("info", "Stream mapping:")
    assert audio.split_level("no tag at all") == (None, "no tag at all")


def test_l16_and_other_pcm_have_plain_words() -> None:
    assert audio.words({"codec": "pcm_s16be", "sample_rate": 16000, "channels": 1}) == \
        "L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel"
    assert audio.camera_sound_sentence({"codec": "pcm_s16be", "sample_rate": 16000, "channels": 1}) == \
        "It sends sound: L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel."
    for codec in ("pcm_s16le", "pcm_s24be", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_u8", "pcm_s8"):
        assert "PCM" in audio.words({"codec": codec}), codec
    assert audio.camera_words(_notes(L16_STDERR).camera_sound) == \
        "L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, 16 bits per sample"


def test_a_run_with_sound_asks_ffmpeg_for_its_stream_description_and_a_run_without_does_not(tmp_path: Path) -> None:
    def level(cfg: Any, action: str | None = None) -> str:
        argv = build_record_argv(cfg, "rtsp://192.0.2.5/stream0", tmp_path / "run", action)
        return argv[argv.index("-loglevel") + 1]

    on = make_config(tmp_path, camera={"include_audio": True})
    assert level(make_config(tmp_path)) == "warning" and level(on, "off") == "warning"      # exactly as before
    assert level(on) == "level+info" and level(on, "copy") == "level+info"


# ---------------------------------------------------------------------- the recording log
def test_the_event_says_what_the_sound_was_converted_from() -> None:
    stored = {"video": True, "codec": "aac", "profile": "LC", "sample_rate": 16000, "channels": 1, "bit_rate": 55012}
    msg, d = audio.source_event("R1", "aac", _notes(L16_STDERR), stored)
    assert msg == ("Sound of this recording run: the camera sent L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, "
                   "16 bits per sample; the recorder converted it to AAC, 16000 Hz, 1 channel (lossy) for the video "
                   "files. The camera's own sound is not kept.")
    assert d["run_id"] == "R1" and d["audio_format"] == "aac" and d["converted_by_recorder"] is True
    assert d["camera_sound"]["codec"] == "pcm_s16be" and d["camera_sound"]["bits_per_sample"] == 16
    assert d["camera_sound"]["sample_rate"] == 16000 and d["camera_sound"]["channels"] == 1
    assert d["ffmpeg_stream_mapping"] == "pcm_s16be (native) -> aac (native)"
    assert d["stored_sound"]["codec"] == "aac" and d["stored_sound"]["bit_rate_requested_kbps"] == 96
    assert d["stored_sound"]["bit_rate_kbps_first_file"] == 55.0 and "bit_rate_kbps" not in d["stored_sound"]
    assert d["camera_sound_kept"] is False and "was not kept" in d["statement"]
    json.dumps(d)                                                  # storable as the event's detail



def test_the_event_says_the_camera_sound_is_kept_when_native_sound_is_on() -> None:
    """0.3.34: with [camera] native_audio on, the run also keeps the camera's own sound unchanged (.mka)."""
    stored = {"video": True, "codec": "aac", "sample_rate": 16000, "channels": 1}
    msg, d = audio.source_event("R1", "aac", _notes(L16_STDERR), stored, native=True)
    assert msg.endswith("The camera's own sound is also kept unchanged, in the run's sound files (aud_NNNNNN.mka).")
    assert d["converted_by_recorder"] is True and d["camera_sound_kept"] is True and d["native_sound_files"] is True
    assert "kept unchanged in the run's sound files (aud_NNNNNN.mka)" in d["statement"]
    assert "was not kept" not in d["statement"]


def test_the_event_says_when_the_sound_is_copied_unchanged() -> None:
    msg, d = audio.source_event("R2", "copy", _notes(AAC_CAMERA), {"video": True, "codec": "aac",
                                                                   "sample_rate": 16000, "channels": 1})
    assert msg == ("Sound of this recording run: the camera sent AAC, 16000 Hz, 1 channel; stored as sent (copied "
                   "unchanged, not converted).")
    assert d["converted_by_recorder"] is False and d["camera_sound_kept"] is True
    assert d["ffmpeg_stream_mapping"] == "copy"
    assert "did not convert it" in d["statement"]
    assert audio.source_event("R3", "aac", audio.StreamNotes(), {"video": True, "codec": None}) is None   # no sound


class _Ledger:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    def add_event(self, *a: Any) -> None:
        self.events.append(a)


def test_the_supervisor_keeps_info_lines_out_of_the_tail_and_writes_one_event_per_run(tmp_path: Path) -> None:
    sup = object.__new__(RecordingSupervisor)
    sup.cfg = make_config(tmp_path, camera={"include_audio": True})
    sup.ledger = _Ledger()
    notes = audio.StreamNotes()
    proc = SimpleNamespace(stderr=[ln.encode() + b"\n" for ln in L16_STDERR.splitlines()])
    tail: deque[str] = deque(maxlen=40)
    sup._read_stderr(proc, tail, "R1", notes)
    # only the warnings, without the level tag: what the tail held before sound was described
    assert list(tail) == ["[aist#0:1/pcm_s16be @ 000002735ebeadc0] Guessed Channel Layout: mono",
                          "[rtsp @ 000002735ebeb000] max delay reached. need to consume packet"]
    assert notes.camera_sound["codec"] == "pcm_s16be"
    sup._note_audio_source("R1", "aac", notes, {"video": True, "codec": "aac", "sample_rate": 16000, "channels": 1})
    sup._note_audio_source("R1", "aac", notes, None)               # the end of the run: already said
    assert [(e[0], e[1], e[2]) for e in sup.ledger.events] == [("info", "recorder", "audio_source")]
    assert sup.ledger.events[0][4]["camera_sound"]["codec"] == "pcm_s16be"
    # a run too short for the sound check is still described at its end
    short = _notes(L16_STDERR)
    sup._note_audio_source("R2", "aac", short, None)
    assert sup.ledger.events[-1][4]["run_id"] == "R2" and sup.ledger.events[-1][4]["stored_sound"]["codec"] == "aac"
    sup._note_audio_source("R3", "off", None, None)
    assert len(sup.ledger.events) == 2
    assert isinstance(notes.lock, type(threading.Lock()))


# ---------------------------------------------------------------------- one statement for every document
def test_one_function_words_the_sound_statement() -> None:
    cam = "L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, 16 bits per sample"
    # (a) + (c): the AAC is a lossy listening copy made by the recorder; the camera's own sound was not kept
    assert audio.sound_statement(True, cam) == (
        "The sound is a lossy AAC listening copy that the recorder made from the camera's sound, which the camera "
        f"sent as {cam}. The camera's own sound was not kept.")
    # (b) hook for the native-sound work: a kept, sealed file of the camera's own sound
    assert audio.sound_statement(True, cam, native_file="aud_000001.mka").endswith(
        "The camera's own sound is kept unchanged in aud_000001.mka, sealed with its own SHA-256.")
    assert "was not kept" not in audio.sound_statement(True, cam, native_file="aud_000001.mka")
    assert audio.sound_statement(False, "AAC, 16000 Hz, 1 channel") == (
        "The sound is the camera's own sound, which the camera sent as AAC, 16000 Hz, 1 channel; it was copied "
        "unchanged into the recording and the recorder did not convert it.")
    unknown = audio.sound_statement(None)
    assert "does not say what format the camera sent" in unknown
    assert "With the setting \"Convert to AAC\" (the default) it is a lossy listening copy" in unknown
    assert "the camera's format is not recorded" in audio.sound_statement(True, "")


# ---------------------------------------------------------------------- the export
T = "2026-11-09T00:00:{:02d}.000000Z"
CAM_L16 = {"codec": "pcm_s16be", "sample_rate": 16000, "channels": 1, "bits_per_sample": 16}


def _seg(sid: str, run: str, source: dict[str, Any] | None, codec: str | None = "aac") -> dict[str, Any]:
    return {"segment_id": sid, "camera_id": "CAM01", "run_id": run, "seq": 0, "rel_path": f"CAM01/{run}/{sid}.ts",
            "state": "FINALIZED", "start_utc": T.format(0), "end_utc": T.format(10), "duration_s": 10.0,
            "time_source": "run_anchor", "sha256": "aa" * 32, "size_bytes": 10, "sealed_utc": T.format(11),
            "video_codec": "h264", "width": 1920, "height": 1080, "pix_fmt": "yuv420p", "content_sha256": "bb" * 32,
            "content_hash_method": "m", "decoded_frame_count": 150, "framehash_rel_path": None,
            "framehash_sha256": None, "packet_count": 1, "keyframe_count": 1, "interrupted": 0, "clock_anomaly": 0,
            "warnings": None, "audio_codec": codec, **({"audio_source": source} if source is not None else {})}


def _items(sid: str) -> list[dict[str, Any]]:
    base = {"sha256": "cc" * 32, "size_bytes": 10, "verified_utc": T.format(20), "verify_method": "m",
            "already_present": 0, "content_sha256": None, "frame_count": None, "content_check": None,
            "content_verified_utc": None, "written_sha256": None}
    return [dict(base, kind="original", dest_rel_path=f"Originals/{sid}.ts", segment_id=sid, sources=None,
                 detail=None),
            dict(base, kind="mp4", dest_rel_path=f"Recordings/{sid}.mp4", segment_id=None,
                 sources=json.dumps([sid]), content_sha256="dd" * 32, frame_count=150, content_check="full",
                 detail=json.dumps({"start_utc": T.format(0), "end_utc": T.format(10)}))]


def _builder(seg: dict[str, Any]) -> ManifestBuilder:
    batch = {"batch_id": "0123456789abcdef", "purpose": "review", "camera_id": "CAM01",
             "manifest_generated_utc": T.format(30), "planned_utc": T.format(29), "interval_start_utc": T.format(0),
             "interval_end_utc": T.format(10), "display_timezone": "UTC", "drive_id": "D", "app_version": "t",
             "ffmpeg_version": "t", "operator_id": "op", "plan": None, "stamp": "2026-11-09_000030_UTC"}
    return ManifestBuilder(batch, _items(seg["segment_id"]), {seg["segment_id"]: seg}, {}, ZoneInfo("UTC"))


def test_the_export_says_the_sound_is_a_lossy_copy_made_by_the_recorder() -> None:
    src = {"converted_by_recorder": True, "audio_format": "aac", "camera_sound": CAM_L16,
           "camera_words": audio.camera_words(CAM_L16), "recorded_in_log": True}
    mb = _builder(_seg("S1", "R1", src))
    raw = mb.manifest([])
    assert raw == mb.manifest([]) and mb.html() == mb.html()       # deterministic
    man = json.loads(raw)
    a = man["derivatives"][0]["audio"]
    assert a["export_step"] == "copy" and a["covered_by_picture_check"] is False
    assert a["made_by"] == ("this MP4's sound is the sound of the original recording files (.ts), copied unchanged "
                            "in this step (-c:a copy); see sound_origin for how that sound was made")
    o = a["sound_origin"][0]
    assert o["made_by_recorder"] is True and o["camera_sound_kept"] is False and o["stored_in_original"] == "aac"
    assert o["camera_sound"] == "L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, 16 bits per sample"
    for text in (a["statement"], man["sound"]["statement"]):
        assert "lossy AAC listening copy that the recorder made from the camera's sound, which the camera sent as " \
               "L16 (uncompressed 16-bit PCM)" in text
        assert "The camera's own sound was not kept." in text
        assert "copied unchanged from the original recording files (.ts)" in text
        assert "does not cover the sound" in text
    assert "copied unchanged (-c:a copy)" not in raw.decode("utf-8")                       # the 0.3.33 wording
    assert man["sound"]["camera_sound_kept"] is False and man["sound"]["covered_by_picture_checks"] is False
    assert man["originals"][0]["sound"]["made_by_recorder"] is True
    assert "pictures only: the sound is not compared" in man["derivatives"][0]["content_check"]["description"]
    assert "stream copy of pictures and sound" in man["derivatives"][0]["made_by"]
    html = mb.html().decode("utf-8")
    assert "<b>Sound.</b> 1 of 1 videos have sound. The sound is a lossy AAC listening copy that the recorder made" \
           in html
    assert "have the sound that was recorded with them" not in html                        # the 0.3.33 wording
    assert "with sound (AAC copy made by the recorder)" in html
    assert "The camera&#x27;s own sound was not kept." in html


def test_the_export_says_when_the_camera_sent_the_aac_itself() -> None:
    cam = {"codec": "aac", "sample_rate": 16000, "channels": 1}
    src = {"converted_by_recorder": False, "audio_format": "copy", "camera_sound": cam,
           "camera_words": audio.camera_words(cam), "recorded_in_log": True}
    man = json.loads(_builder(_seg("S1", "R1", src)).manifest([]))
    o = man["derivatives"][0]["audio"]["sound_origin"][0]
    assert o["made_by_recorder"] is False and o["camera_sound_kept"] is True
    assert "the recorder did not convert it" in man["sound"]["statement"]
    assert "lossy" not in man["sound"]["statement"] and "not kept" not in man["sound"]["statement"]


def test_recordings_from_before_the_source_was_logged_say_that_it_is_not_known() -> None:
    man = json.loads(_builder(_seg("S1", "R1", None)).manifest([]))
    o = man["derivatives"][0]["audio"]["sound_origin"][0]
    assert o["made_by_recorder"] is None and o["camera_format_in_recording_log"] is False
    assert o["camera_sound_kept"] is None and man["sound"]["camera_sound_kept"] is None
    assert "does not say what format the camera sent" in man["sound"]["statement"]


def test_an_export_without_sound_does_not_talk_about_sound() -> None:
    mb = _builder(_seg("S1", "R1", None, codec=None))
    man = json.loads(mb.manifest([]))
    assert "sound" not in man and "sound" not in man["originals"][0]
    d = man["derivatives"][0]
    assert d["audio"]["included"] is False and d["audio"]["sound_origin"] == []
    assert d["made_by"] == "FFmpeg concat demuxer, stream copy (-c copy), -movflags +faststart; no re-encoding"
    assert "<b>Sound.</b>" not in mb.html().decode("utf-8")


def test_the_readme_says_what_the_sound_is() -> None:
    assert "IF A VIDEO HAS SOUND" in README_TEXT and "the camera's own sound was not kept" in README_TEXT
    assert "do not\n  cover the sound" in README_TEXT


def test_the_plan_freezes_what_each_runs_sound_was_made_from(tmp_path: Path) -> None:
    led = Ledger(tmp_path / "s.db")
    try:
        msg, d = audio.source_event("R1", "aac", _notes(L16_STDERR), {"video": True, "codec": "aac"})
        led.add_event("info", "recorder", "audio_source", msg, d)
        led.add_event("info", "recorder", "audio_recorded", "old", {"run_id": "R0", "audio_format": "aac"})
        led.add_event("info", "recorder", "audio_recorded", "old", {"run_id": "R9", "audio_format": "copy"})
        got = Planner(led, tmp_path, "CAM01", ZoneInfo("UTC"))._audio_sources({"R0", "R1", "R9", "R5"})
    finally:
        led.close()
    assert got["R1"]["converted_by_recorder"] is True and got["R1"]["recorded_in_log"] is True
    assert got["R1"]["camera_words"].startswith("L16 (uncompressed 16-bit PCM), 16000 Hz")
    assert got["R0"] == {"converted_by_recorder": True, "audio_format": "aac", "camera_sound": None,
                         "camera_words": "", "recorded_in_log": False}
    assert got["R9"]["converted_by_recorder"] is False and "R5" not in got
