"""The last minute of the recording, to play now (owner request 2026-12-10, 0.3.31).

A recording file is finished only at the end of its 15 minutes or hour, and is copied to the archive drive
after that, so checking what the recorder really writes meant waiting. "Test picture and sound"
(:mod:`sentinel.avtest`) does not answer it either: it is a connection of its own to the camera, not the
recorder's file. This copies the last ``seconds`` of the newest recording file, also while the recorder is
still writing it, into a small clip that any player opens. Settings > Camera > "Play the last minute of the
recording", or ``Sentinel.exe last-minute``.

* **The recording is not changed.** FFmpeg only reads it (the recorder goes on writing; measured 2026-12-10:
  the file was sealed and checked as usual afterwards). The clip is a copy: it never enters the recordings,
  the recording log or an archive drive, and **it is not evidence.**
* The clip is the video as recorded (copied, not converted), starting at the key frame at or before
  ``seconds`` from the end. Sound, if the recording has it, is converted to AAC so that the clip plays in any
  player. It is kept in the user's temporary folder and replaced by the next one; the window deletes it when
  the Camera page is left, as it does the test clip.
* It is the newest file in the camera's recording folder. While the recorder records, that is the file being
  written; otherwise it is the last one it finished, and the message says so (and when it ended).
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .avtest import _run, clip_argv, picture_sentence

DEFAULT_SECONDS = 60.0
MIN_SECONDS = 5.0
MAX_SECONDS = 300.0
BEING_WRITTEN_S = 15.0          # written to this recently: the recorder is still writing it
FOLDER = "Sentinel-recording-check"
CLIP_NAME = "last-minute.mp4"
SEGMENT_GLOB = "*/seg_*.ts"     # <spool>/<camera>/<run>/seg_NNNNNN.ts (recorder/ffmpeg_cmd.py)


def clip_path() -> Path:
    return Path(tempfile.gettempdir()) / FOLDER / CLIP_NAME


def delete_clip() -> bool:
    """Remove the clip and its folder. False if a player still holds it (tried again next time)."""
    clip = clip_path()
    try:
        clip.unlink(missing_ok=True)
        if clip.parent.is_dir():
            clip.parent.rmdir()
        return True
    except OSError:
        return False


def newest_recording(camera_dir: Path) -> Path | None:
    """The recording file written to last in the camera's folder (None: none, or the folder cannot be read)."""
    best: tuple[float, Path] | None = None
    try:
        for p in Path(camera_dir).glob(SEGMENT_GLOB):
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if best is None or m > best[0]:
                best = (m, p)
    except OSError:
        return None
    return best[1] if best else None


def video_codec_argv(ffprobe: str, src: Path) -> list[str]:
    return [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
            "-of", "default=nw=1:nk=1", str(src)]


def cut_argv(ffmpeg: str, src: Path, clip: Path, seconds: float, hevc: bool = False) -> list[str]:
    """The last ``seconds`` of ``src`` (from the key frame at or before that point), video copied, sound to AAC.
    ``-sseof`` past the start of a shorter file is ignored by FFmpeg: the whole file is then taken."""
    return [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "error", "-nostdin", "-y",
            "-sseof", f"-{seconds:g}", "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?", "-dn", "-sn",
            "-c:v", "copy", *(["-tag:v", "hvc1"] if hevc else []), "-c:a", "aac",
            "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(clip)]


def _when(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%H:%M:%S on %d %b %Y")


def last_minute(ffmpeg: str, ffprobe: str, camera_dir: Path, seconds: float = DEFAULT_SECONDS,
                out: Callable[[str], None] = print, now: Callable[[], float] = time.time) -> tuple[int, Path | None]:
    """Make the clip. Returns (exit code, clip): 0 = a clip with a picture, 4 = no recording or no clip."""
    from .credentials import redact

    seconds = min(max(float(seconds), MIN_SECONDS), MAX_SECONDS)
    delete_clip()
    try:
        next(iter(Path(camera_dir).iterdir()), None)
    except FileNotFoundError:
        out(f"No recording was found in {camera_dir}.")
        return 4, None
    except OSError as exc:
        out(f"The recordings folder {camera_dir} cannot be read from this account ({type(exc).__name__}).")
        return 4, None
    src = newest_recording(camera_dir)
    if src is None:
        out(f"No recording was found in {camera_dir}.")
        return 4, None
    try:
        written = src.stat().st_mtime
    except OSError as exc:
        out(f"The newest recording cannot be read ({type(exc).__name__}).")
        return 4, None
    name = f"{src.parent.name}/{src.name}"
    if now() - written <= BEING_WRITTEN_S:
        out(f"From {name}, which the recorder is writing now.")
    else:
        out(f"From {name}. The recorder is not writing to it now: it ended at {_when(written)}.")
    clip = clip_path()
    try:
        hevc = _run(video_codec_argv(ffprobe, src), 30.0).stdout.decode("ascii", "replace").strip() == "hevc"
        clip.parent.mkdir(parents=True, exist_ok=True)
        cp = _run(cut_argv(ffmpeg, src, clip, seconds, hevc), 120.0)
    except (OSError, subprocess.SubprocessError) as exc:
        out(f"The clip could not be made ({type(exc).__name__}).")
        delete_clip()
        return 4, None
    if not clip.is_file() or clip.stat().st_size == 0:
        tail = redact(cp.stderr.decode("utf-8", "replace").strip().splitlines()[-1]) if cp.stderr.strip() else ""
        out("No clip could be made from it." + (f" ({tail})" if tail else ""))
        delete_clip()
        return 4, None
    try:
        facts = json.loads(_run(clip_argv(ffprobe, clip), 30.0).stdout.decode("utf-8", "replace") or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        facts = {}
    streams = facts.get("streams", [])
    out(picture_sentence(facts).replace(" received ", " in the clip ", 1))
    out("Sound: recorded with the video." if any(s.get("codec_type") == "audio" for s in streams)
        else "Sound: none in the recording.")
    out(f"Clip: {clip}")
    out("It is a copy, not evidence; the recording itself is not changed. The next one replaces it.")
    return (0 if any(s.get("codec_type") == "video" for s in streams) else 4), clip


def run_last_minute(cfg: Any, seconds: float = DEFAULT_SECONDS, out: Callable[[str], None] = print) -> int:
    """``Sentinel.exe last-minute``: the clip from the recordings of the configured camera."""
    if cfg.camera.pending:
        out("No camera has been added yet, so there is no recording.")
        return 2
    code, clip = last_minute(cfg.tools.ffmpeg, cfg.tools.ffprobe, cfg.spool_path / cfg.camera.id, seconds, out)
    if clip is not None:
        out("Open that file to watch it (double-click it in the file manager), and delete it when you have: from "
            "the command line nothing removes it until the next one.")
    return code

