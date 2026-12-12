"""FFmpeg argv construction (pure functions, unit-tested).

The recorder never re-encodes the video: ``-c copy`` into the segment muxer with MPEG-TS segments. Sound, when
switched on, is converted to AAC in the video files (or copied for cameras that send AAC): see recorder.audio.

With sound switched on and ``[camera] native_audio`` on (the default), the same FFmpeg process also writes the
camera's own sound, unchanged (``-c:a copy``), into a second series of files: Matroska sound files beside the
video files ("native sound"; docs/branches/audio-recording.md). The video files do not change.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from ..config import AppConfig
from ..credentials import redact
from .audio import LEVEL_FLAG_LOGLEVEL, record_args, wanted_action

SEGMENT_PATTERN = "seg_%06d.ts"
SEGMENT_LIST_NAME = "segments.csv"
AUDIO_PATTERN = "aud_%06d.mka"
AUDIO_LIST_NAME = "audio.csv"
# Matroska written live: every block of sound is its own cluster (cluster_time_limit=0), and each is written
# through to the operating system at once (flush_packets=1). Measured 2026-12-11 with the bundled FFmpeg 9.0.2 and
# an RTSP camera sending G.711 in 20 ms packets, FFmpeg killed at random moments: what was written reads back
# byte for byte, and it ends at most 0.065 s before the kill (5 of 5). With FFmpeg's default clusters (up to 5 s
# held in memory) it ended up to 2.4 s before the kill; with 200 ms clusters up to 0.21 s. Cost: about 44 bytes per
# block (some 2 kB a second at 50 blocks a second, beside 8 kB a second of G.711 sound).
AUDIO_MUX_OPTIONS = "flush_packets=1:cluster_time_limit=0"


def build_record_argv(cfg: AppConfig, input_url: str, run_dir: Path, audio: str | None = None,
                      native: bool | None = None) -> list[str]:
    """``audio``: "off", "aac" or "copy" for this run (recorder.audio); None = what the settings say.
    ``native``: also keep the camera's own sound in Matroska files (``aud_NNNNNN.mka``); None = whenever sound is
    recorded and ``[camera] native_audio`` is on (the default). Only for a camera that sends sound: FFmpeg refuses to start an output with nothing in it."""
    cam, rec = cfg.camera, cfg.recording
    action = wanted_action(cfg) if audio is None else audio
    keep_native = (action != "off" and cam.native_audio) if native is None else (native and action != "off")
    scheme = urlsplit(input_url).scheme
    io_us = str(int(rec.io_timeout_s * 1_000_000))
    action = wanted_action(cfg) if audio is None else audio
    # With sound, FFmpeg's description of the camera's streams (info level, each line tagged with its level)
    # is how the recording log learns what the sound was converted from (recorder.audio.StreamNotes,
    # validation 2026-12-12 F-AUD-3). The supervisor keeps only warning and worse lines, as before.
    loglevel = "warning" if action == "off" else LEVEL_FLAG_LOGLEVEL
    argv: list[str] = [cfg.tools.ffmpeg, "-hide_banner", "-nostats", "-loglevel", loglevel]

    if scheme in ("rtsp", "rtsps"):
        argv += ["-rtsp_transport", cam.transport, "-timeout", io_us]
    elif scheme == "tcp":                       # development sources only (config enforces)
        argv += ["-rw_timeout", io_us]
    if cam.input_format:
        argv += ["-f", cam.input_format]
    argv += ["-i", input_url]

    # Stream selection: first video stream, always copied unchanged; sound only by explicit
    # collection-scope decision, then converted to AAC or kept as sent (recorder.audio).
    argv += ["-map", "0:v:0", *record_args(action)]

    argv += [
        "-f", "segment",
        "-segment_format", "mpegts",
        # Write each packet through to the OS immediately so a hard kill or power loss loses
        # at most the last packet, not FFmpeg's ~256 KB I/O buffer. (Measured: the global
        # -flush_packets option does not reach the segment muxer's inner muxer; this does.)
        "-segment_format_options", "flush_packets=1",
        "-segment_time", _fmt(rec.segment_seconds),
        "-reset_timestamps", "0",
        "-segment_list", str(run_dir / SEGMENT_LIST_NAME),
        "-segment_list_type", "csv",
    ]
    if rec.align_to_clock:
        argv += ["-segment_atclocktime", "1"]
    argv += ["-progress", "pipe:1", "-stats_period", "1"]
    argv.append(str(run_dir / SEGMENT_PATTERN))
    if keep_native:
        argv += native_audio_args(cfg, run_dir)
    return argv


def native_audio_args(cfg: AppConfig, run_dir: Path) -> list[str]:
    """The second output: the camera's sound stream copied unchanged into segmented Matroska files, cut on the same
    clock as the video files (FFmpeg cuts them on their own: a sound file at the first sound packet past the cut
    time, a video file at the first key picture past it; their own list says where each starts and ends)."""
    rec = cfg.recording
    argv = ["-map", "0:a:0?", "-c:a", "copy",
            "-f", "segment", "-segment_format", "matroska", "-segment_format_options", AUDIO_MUX_OPTIONS,
            "-segment_time", _fmt(rec.segment_seconds), "-reset_timestamps", "0",
            "-segment_list", str(run_dir / AUDIO_LIST_NAME), "-segment_list_type", "csv"]
    if rec.align_to_clock:
        argv += ["-segment_atclocktime", "1"]
    argv.append(str(run_dir / AUDIO_PATTERN))
    return argv


def redacted_command(argv: list[str]) -> str:
    return redact(" ".join(_quote(a) for a in argv))


def _fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.3f}"


def _quote(a: str) -> str:
    return f'"{a}"' if (" " in a or not a) else a
