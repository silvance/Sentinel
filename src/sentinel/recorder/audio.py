"""Recording the camera's sound (``[camera] include_audio``, off by default).

Requirement change 2026-11-18: sound must be recordable. Whether it MAY be recorded is a
collection-scope decision of the deployment (docs/00 R5, docs/02 A7); the default stays off.

What is stored. The video is copied unchanged, as always. The sound is, by default, converted to AAC
(``audio_format = "aac"``): the deployed camera sends uncompressed PCM (RTP L16, 16 kHz, mono; FFmpeg reads
it as ``pcm_s16be``) and many cameras send G.711; the recording format (MPEG-TS) can hold neither as sound
(measured with the bundled FFmpeg 2026-11-18: ``pcm_alaw`` copied into ``.ts`` comes back as ``bin_data``).
The AAC in the video files is therefore a lossy copy made by the recorder; the recording log says what it was
made from (``audio_source``, below) and the export says so in words (:func:`sound_statement`).
``audio_format = "copy"`` keeps the camera's own sound stream in the video files, for cameras that send AAC;
the check below says when that did not work.
Native sound (0.3.34, ``[camera] native_audio``, on by default with sound): whatever the camera sends is ALSO
kept unchanged, in Matroska files beside the video files (recorder/native_audio.py); the sound in the video
files is then a listening copy, and :func:`sound_statement` names the native file.

Sound never costs the video (:class:`AudioGuard`). A camera that announces a sound stream but sends none
keeps FFmpeg waiting for it, and nothing is written. Two recording attempts in a row that got nothing
while the camera itself answered are followed by one without sound; if that one records, sound stays
off until the recorder is restarted and the status says so (N-002).

What was really stored (:func:`stored_audio`). A few seconds into every run the first file is read back:
the status shows the sound format in the file, or N-001 when sound is switched on and there is none.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from typing import Any

ACTIONS = ("off", "aac", "copy")
FORMATS = ("aac", "copy")
AAC_BITRATE = "96k"                # FFmpeg lowers it by itself where the sample rate allows less (8 kHz: 48 kbit/s)
CHECK_AFTER_S = 10.0               # read the first file back this long after the run's media started
SUSPECT_RUNS = 2                   # attempts with sound that got nothing while the camera answered
CODEC_WORDS = {"aac": "AAC", "pcm_alaw": "G.711 A-law", "pcm_mulaw": "G.711 µ-law", "adpcm_g726": "G.726",
               "adpcm_g726le": "G.726", "adpcm_g722": "G.722", "mp2": "MP2", "mp3": "MP3", "opus": "Opus",
               "ac3": "AC-3",
               # Uncompressed PCM (validation 2026-12-12, F-AUD-5): the deployed camera sends RTP L16, which
               # FFmpeg reads as pcm_s16be.
               "pcm_s16be": "L16 (uncompressed 16-bit PCM)", "pcm_s16le": "uncompressed 16-bit PCM",
               "pcm_u16be": "uncompressed 16-bit PCM (unsigned)", "pcm_u16le": "uncompressed 16-bit PCM (unsigned)",
               "pcm_s24be": "L24 (uncompressed 24-bit PCM)", "pcm_s24le": "uncompressed 24-bit PCM",
               "pcm_s32be": "uncompressed 32-bit PCM", "pcm_s32le": "uncompressed 32-bit PCM",
               "pcm_f32be": "uncompressed 32-bit floating-point PCM",
               "pcm_f32le": "uncompressed 32-bit floating-point PCM",
               "pcm_s8": "uncompressed 8-bit PCM", "pcm_u8": "uncompressed 8-bit PCM"}
# Bits per sample of the camera's sound as sent, for the formats that have one (PCM and G.711); compressed
# formats such as AAC have none.
PCM_BITS = {"pcm_s16be": 16, "pcm_s16le": 16, "pcm_u16be": 16, "pcm_u16le": 16, "pcm_s24be": 24, "pcm_s24le": 24,
            "pcm_s32be": 32, "pcm_s32le": 32, "pcm_f32be": 32, "pcm_f32le": 32, "pcm_s8": 8, "pcm_u8": 8,
            "pcm_mulaw": 8, "pcm_alaw": 8}


def wanted_action(cfg: Any) -> str:
    """"off", "aac" or "copy" from the settings."""
    cam = cfg.camera
    return cam.audio_format if cam.include_audio else "off"


def record_args(action: str) -> list[str]:
    """FFmpeg output options that choose the streams and how each is stored (the video is always copied)."""
    if action == "copy":
        return ["-map", "0:a:0?", "-dn", "-sn", "-c", "copy"]
    if action == "aac":
        return ["-map", "0:a:0?", "-dn", "-sn", "-c:v", "copy", "-c:a", "aac", "-b:a", AAC_BITRATE]
    return ["-an", "-dn", "-sn", "-c", "copy"]


def words(info: dict[str, Any] | None) -> str:
    """"AAC, 8000 Hz, 1 channel" for a sound stream description; "" for none."""
    if not info or not info.get("codec"):
        return ""
    parts = [CODEC_WORDS.get(str(info["codec"]), str(info["codec"]))]
    if info.get("sample_rate"):
        parts.append(f"{int(info['sample_rate'])} Hz")
    if info.get("channels"):
        n = int(info["channels"])
        parts.append("1 channel" if n == 1 else f"{n} channels")
    return ", ".join(parts)


def status_text(action: str, stored: dict[str, Any] | None, suspended: bool, native: bool | None = None) -> str:
    """One line for the status page, when sound is switched on in the settings. ``native`` (review 2026-12-12,
    0.3.36): True = the current recording also keeps the camera's own sound unchanged; False = that is switched on
    but the current recording does not keep it (alert N-003); None = it is switched off, and nothing is said."""
    if suspended:
        return "Switched off: recording with sound failed. Video continues"
    if action == "off":
        return "Not in the current recording (checking whether sound stops the video)"
    if stored is None:
        return "Switched on; checking the recording…"
    if stored.get("codec"):
        how = "converted by the recorder" if action == "aac" else "as sent by the camera"
        text = f"Recorded ({words(stored)}; {how})"
        if native is True:
            return text + ". The camera's own sound is kept unchanged as well"
        if native is False:
            return text + ". The camera's own sound is NOT being kept"
        return text
    if stored.get("other"):
        return "NOT recorded: the camera's sound format cannot be kept as it is"
    return "NOT recorded: the camera sends no sound"


class AudioGuard:
    """Decides whether the next recording attempt includes sound. Pure: fed with how each attempt ended."""

    def __init__(self, wanted: str) -> None:
        self.wanted = wanted if wanted in ACTIONS else "off"
        self.suspects = 0             # attempts with sound, no media, camera answering: in a row
        self.trial = False            # the next attempt is made without sound, to find the cause
        self.suspended = False        # sound is off until the recorder is restarted

    def next_action(self) -> str:
        return "off" if (self.suspended or self.trial) else self.wanted

    def needs_camera_check(self, used: str, media_seconds: float, planned: bool) -> bool:
        """After an attempt with sound that recorded nothing: ask the camera whether it is there at all."""
        return used != "off" and media_seconds <= 0 and not planned and not self.suspended

    def after_run(self, used: str, media_seconds: float, planned: bool, camera_answers: bool | None = None) -> str | None:
        """Tell the guard how an attempt ended. ``planned``: ended on purpose (stop, schedule, no motion) or
        for a reason that has nothing to do with the camera. Returns "suspended" the moment sound is given up."""
        if self.wanted == "off" or self.suspended:
            return None
        if self.trial:
            if media_seconds > 0:
                self.trial, self.suspended = False, True
                return "suspended"
            if not planned:                   # no video without sound either: the camera, not the sound
                self.trial, self.suspects = False, 0
            return None
        if used == "off":
            return None
        if media_seconds > 0:
            self.suspects = 0
        elif not planned:
            self.suspects = self.suspects + 1 if camera_answers else 0
            if self.suspects >= SUSPECT_RUNS:
                self.trial = True
        return None


# ---------------------------------------------------------------------- reading streams (FFprobe)
def _streams(argv: list[str], timeout: float, popen_kwargs: dict[str, Any] | None = None) -> list[dict[str, Any]] | None:
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "capture_output": True, "timeout": timeout, "check": False,
                          **(popen_kwargs or {})}
    if sys.platform == "win32":
        kw["creationflags"] = kw.get("creationflags", 0) | 0x08000000        # CREATE_NO_WINDOW
    try:
        cp = subprocess.run(argv, **kw)
        data = json.loads(cp.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None
    streams = data.get("streams")
    return list(streams) if isinstance(streams, list) and (cp.returncode == 0 or streams) else None


def _summary(streams: list[dict[str, Any]], detail: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"video": any(s.get("codec_type") == "video" for s in streams), "codec": None}
    for s in streams:
        if s.get("codec_type") == "audio":
            out["codec"] = s.get("codec_name")
            for key in ("sample_rate", "channels", *(("bit_rate",) if detail else ())):
                try:
                    out[key] = int(s[key])
                except (KeyError, TypeError, ValueError):
                    pass
            if detail and s.get("profile"):
                out["profile"] = str(s["profile"])
            break
    other = sorted({str(s.get("codec_name") or s.get("codec_type")) for s in streams
                    if s.get("codec_type") not in ("video", "audio")})
    if other:
        out["other"] = other           # e.g. "bin_data": sound stored in a form nothing reads back
    return out


SHOW = ["-show_entries", "stream=codec_type,codec_name,profile,sample_rate,channels,bit_rate", "-of", "json"]


def stored_audio(path: Any, ffprobe: str = "ffprobe", timeout: float = 30.0,
                 detail: bool = False) -> dict[str, Any] | None:
    """Sound in a recorded file, which may still be being written (read-only): ``{"video", "codec",
    "sample_rate", "channels", "other"}``; ``codec`` is None when the file has no sound stream. None when the
    file cannot be read. ``detail``: also FFprobe's ``profile`` and ``bit_rate`` (its estimate) of the sound,
    for the recording log's ``audio_source`` event; the note sealed with a recording does not carry them."""
    streams = _streams([ffprobe, "-v", "error", *SHOW, str(path)], timeout)
    return None if streams is None else _summary(streams, detail)


def camera_argv(ffprobe: str, url: str, transport: str = "tcp", input_format: str | None = None,
                io_timeout_s: float = 8.0) -> list[str]:
    from urllib.parse import urlsplit

    scheme = urlsplit(url).scheme
    io_us = str(int(io_timeout_s * 1_000_000))
    argv = [ffprobe, "-v", "error"]
    if scheme in ("rtsp", "rtsps"):
        argv += ["-rtsp_transport", transport, "-timeout", io_us]
    elif scheme == "tcp":
        argv += ["-rw_timeout", io_us]
    if input_format:
        argv += ["-f", input_format]
    return [*argv, *SHOW, url]


def camera_streams(ffprobe: str, url: str, transport: str = "tcp", input_format: str | None = None,
                   timeout: float = 12.0, popen_kwargs: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """What the camera sends right now (one short connection): as :func:`stored_audio`; None when it does not
    answer. ``url`` may carry the account: it is never logged here."""
    streams = _streams(camera_argv(ffprobe, url, transport, input_format, min(8.0, timeout)), timeout, popen_kwargs)
    if streams is None:
        return None
    info = _summary(streams)
    return info if info["video"] else None


def camera_sound_sentence(info: dict[str, Any] | None) -> str:
    """For the connection test on the Camera page."""
    if info is None:
        return ""
    if info.get("codec"):
        return f"It sends sound: {words(info)}."
    return "It sends no sound."


# ---------------------------------------------------------------------- what the sound was made from
# (validation 2026-12-12, findings F-AUD-3/4.) The recording log and the export must say what the camera sent,
# not only what was stored: with audio_format "aac" the stored AAC is a lossy copy the recorder made from the
# camera's sound (for the deployed camera: lossless L16 PCM), and the camera's own sound is not kept.
#
# The camera's format is read from the recorder's own FFmpeg: for a run with sound it is started with
# "-loglevel level+info" (ffmpeg_cmd), so its stderr carries its description of the input streams and of the
# stream mapping (e.g. "pcm_s16be (native) -> aac (native)"). No second connection to the camera is made.
# Those info lines are read here and are neither logged nor kept in the run's stderr tail.

LEVEL_FLAG_LOGLEVEL = "level+info"     # -loglevel for a run with sound
_LEVEL_RE = re.compile(r"^(?P<ctx>\[[^\]]*\] )?\[(?P<lvl>trace|debug|verbose|info|warning|error|fatal|panic)\] ?")
QUIET_LEVELS = frozenset({"trace", "debug", "verbose", "info"})
_STREAM_RE = re.compile(r"^\s*Stream #(\d+):(\d+)\S*: (Audio|Video|Data|Subtitle|Attachment): (.*)$")
_MAP_RE = re.compile(r"^\s*Stream #(\d+):(\d+) -> #(\d+):(\d+) \((.*)\)\s*$")
_LAYOUT_CHANNELS = {"mono": 1, "stereo": 2, "2.1": 3, "3.0": 3, "quad": 4, "4.0": 4, "5.0": 5, "5.1": 6,
                    "6.1": 7, "7.1": 8, "downmix": 2}
_SAMPLE_FMTS = frozenset({"u8", "s16", "s32", "s64", "flt", "dbl", "u8p", "s16p", "s32p", "s64p", "fltp", "dblp"})


def split_level(line: str) -> tuple[str | None, str]:
    """``("info", line without the level tag)`` for a line FFmpeg wrote with ``-loglevel level+...``;
    ``(None, line)`` when it carries no level tag (the line is then treated as before: kept)."""
    m = _LEVEL_RE.match(line)
    if not m:
        return None, line
    return m.group("lvl"), (m.group("ctx") or "") + line[m.end():]


def _parts(desc: str) -> list[str]:
    """Split FFmpeg's stream description at the commas that are not inside brackets."""
    out, depth, cur = [], 0, ""
    for ch in desc:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def parse_stream_description(desc: str) -> dict[str, Any]:
    """FFmpeg's description of an audio stream, e.g. ``pcm_s16be, 16000 Hz, mono, s16, 256 kb/s``, as a dict:
    codec, profile, sample_rate, channels, channel_layout, sample_format, bits_per_sample, bit_rate_kbps."""
    parts = _parts(desc)
    out: dict[str, Any] = {}
    if not parts:
        return out
    head = parts[0]
    out["codec"] = head.split(" ", 1)[0]
    prof = re.search(r"\(([^()/]+)\)", head)
    if prof:
        out["profile"] = prof.group(1).strip()
    for p in parts[1:]:
        if m := re.fullmatch(r"(\d+) Hz", p):
            out["sample_rate"] = int(m.group(1))
        elif m := re.fullmatch(r"(\d+) channels?(?: \(.*\))?", p):
            out["channels"] = int(m.group(1))
        elif p.split(" ", 1)[0] in _LAYOUT_CHANNELS and "channels" not in out:
            out["channel_layout"] = p.split(" ", 1)[0]
            out["channels"] = _LAYOUT_CHANNELS[out["channel_layout"]]
        elif p.split(" ", 1)[0] in _SAMPLE_FMTS:
            out["sample_format"] = p.split(" ", 1)[0]
            if m := re.search(r"\((\d+) bit\)", p):
                out["bits_per_raw_sample"] = int(m.group(1))
        elif m := re.fullmatch(r"(\d+) kb/s", p):
            out["bit_rate_kbps"] = int(m.group(1))
    bits = PCM_BITS.get(out["codec"])
    if bits:
        out["bits_per_sample"] = bits
    return out


class StreamNotes:
    """What the recorder's FFmpeg says, at its start, about the camera's streams and what it does with them.
    Fed with the info lines of its stderr (one run); read by the sound check. Values are replaced whole, so
    a reader in another thread sees either nothing or a complete entry."""

    def __init__(self) -> None:
        self.camera_sound: dict[str, Any] | None = None     # first audio stream of the input (what -map 0:a:0 takes)
        self.stored_sound: dict[str, Any] | None = None     # first audio stream of the output
        self.mapping: str | None = None                     # "pcm_s16be (native) -> aac (native)" or "copy"
        self._section: str | None = None
        self._input_audio: tuple[str, str] | None = None
        self.lock = threading.Lock()
        self.reported = False                               # the run's audio_source event is written

    def feed(self, line: str) -> None:
        text = line.split("] ", 1)[1] if line.startswith("[") and "] " in line else line
        if text.startswith("Input #"):
            self._section = "input" if text.startswith("Input #0,") else None
            return
        if text.startswith("Output #"):
            self._section = "output" if text.startswith("Output #0,") else None
            return
        if text.startswith("Stream mapping:"):
            self._section = "mapping"
            return
        if m := _STREAM_RE.match(text):
            if m.group(3) != "Audio":
                return
            if self._section == "input" and self.camera_sound is None:
                self._input_audio = (m.group(1), m.group(2))
                self.camera_sound = parse_stream_description(m.group(4))
            elif self._section == "output" and self.stored_sound is None:
                self.stored_sound = parse_stream_description(m.group(4))
            return
        # Only the mapping into output #0, the video files (review 2026-12-12): with native sound the same input
        # stream is also mapped, as "copy", into output #1, and that line must never be read as "not converted".
        if ((m := _MAP_RE.match(text)) and self._input_audio == (m.group(1), m.group(2)) and m.group(3) == "0"
                and self.mapping is None):
            self.mapping = m.group(5).strip()


def converted(action: str, mapping: str | None) -> bool:
    """Whether the recorder converted the sound (FFmpeg's own mapping line wins over the setting)."""
    if mapping:
        return mapping.strip() != "copy"
    return action == "aac"


def camera_words(cam: dict[str, Any] | None) -> str:
    """"L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, 16 bits per sample"; "" when unknown."""
    w = words(cam)
    if w and cam and cam.get("bits_per_sample"):
        w += f", {int(cam['bits_per_sample'])} bits per sample"
    return w


def sound_statement(made_by_recorder: bool | None, camera: str = "", stored: str = "AAC",
                    native_file: str | None = None, native_elsewhere: str | None = None) -> str:
    """THE sentence about where recorded sound comes from, for the recording log and every export document
    (one place, so they never disagree).

    ``made_by_recorder``: True = the recorder converted the camera's sound (audio_format "aac"); False = the
    camera sent AAC and it is stored as sent ("copy"); None = the recording log does not say (recordings made
    before 0.3.34). ``camera``: the camera's format in words (:func:`camera_words`), "" if not recorded.

    ``native_file``: where the camera's own sound is kept unchanged (native sound, 0.3.34): a file name in an
    export, :data:`NATIVE_FILES_WORDS` in the recording log. None: the camera's own sound was not kept.

    ``native_elsewhere``: the sentences of :func:`elsewhere_words`, for a recording file that has no sound file of
    its own in a run whose camera sound was kept (0.3.38)."""
    if made_by_recorder is False:
        return (f"The sound is the camera's own sound, which the camera sent as {camera or stored}; it was copied "
                "unchanged into the recording and the recorder did not convert it.")
    if made_by_recorder is None:
        return (f"The sound is {stored}. The recording log does not say what format the camera sent or whether "
                "the recorder converted it. With the setting \"Convert to AAC\" (the default) it is a lossy "
                "listening copy made by the recorder from the camera's sound, and the camera's own sound was not "
                "kept.")
    else:
        sent = f", which the camera sent as {camera}" if camera else " (the camera's format is not recorded)"
        first = f"The sound is a lossy {stored} listening copy that the recorder made from the camera's sound{sent}."
    if native_file:
        return first + f" The camera's own sound is kept unchanged in {native_file}, sealed with its own SHA-256."
    if native_elsewhere:
        return first + " " + native_elsewhere
    return first + " The camera's own sound was not kept."


def elsewhere_words(recording: str, files: list[dict[str, Any]]) -> str:
    """For an export: a recording file that has no native sound file of its own, in a run whose camera sound was
    kept (0.3.38, validation O-2). A sound file goes with the run's video file of the same number; the two kinds
    are cut at different moments, so a run that ends just after a video file began can leave that video file
    without one. Its sound was kept all the same, and "was not kept" would be false.

    ``recording``: the recording file's name in the export. ``files``: the run's sealed sound files that cover its
    time, each ``{"file", "sha256", "exported_path"}`` (``exported_path`` None: not part of this export)."""
    start = ("The camera's own sound was kept for this recording run, unchanged, in sound files (.mka) sealed "
             f"with their own SHA-256. None of them goes with the recording file {recording}, because sound files "
             "and video files are cut at different moments.")
    if not files:
        return start + " The recording log lists no sound file of the run that covers this recording file's time."
    here = [str(f["exported_path"]) for f in files if f.get("exported_path")]
    away = [f"{f.get('file')} (SHA-256 {f.get('sha256')})" for f in files if not f.get("exported_path")]
    parts = []
    if here:
        parts.append(f"{_listed(here)}, exported here with the recording file{'s' if len(here) > 1 else ''} "
                     f"{'they go' if len(here) > 1 else 'it goes'} with")
    if away:
        parts.append(f"{_listed(away)}, which {'are' if len(away) > 1 else 'is'} not part of this export")
    return start + " The camera's own sound for its time is in " + "; and in ".join(parts) + "."


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


NATIVE_FILES_WORDS = "the run's sound files (aud_NNNNNN.mka) beside its video files"


def source_event(run_id: str, action: str, notes: StreamNotes,
                 stored: dict[str, Any] | None, native: bool = False) -> tuple[str, dict[str, Any]] | None:
    """Message and detail of the run's ``audio_source`` event; None when the run carries no sound at all.
    ``native``: the run also keeps the camera's own sound unchanged (``[camera] native_audio``)."""
    cam = notes.camera_sound
    if not cam and not (stored and stored.get("codec")):
        return None
    conv = converted(action, notes.mapping)
    out = {k: v for k, v in (notes.stored_sound or {}).items() if k != "bit_rate_kbps"}   # that is the target
    if stored and stored.get("codec"):
        for k in ("codec", "profile", "sample_rate", "channels"):
            if stored.get(k) is not None:
                out[k] = stored[k]
        if stored.get("bit_rate"):
            out["bit_rate_kbps_first_file"] = round(int(stored["bit_rate"]) / 1000, 1)
    if conv:
        out["bit_rate_requested_kbps"] = int(AAC_BITRATE.rstrip("k"))
    stored_words = words(out) or "AAC"
    detail: dict[str, Any] = {
        "run_id": run_id, "audio_format": action,
        "camera_sound": dict(cam, words=words(cam)) if cam else None,
        "camera_sound_read_from": "the recorder's FFmpeg: its description of the camera's stream" if cam else None,
        "ffmpeg_stream_mapping": notes.mapping,
        "converted_by_recorder": conv,
        "stored_sound": out or None,
        "camera_sound_kept": (not conv) or native,
        "native_sound_files": native,
        "statement": sound_statement(conv, camera_words(cam), "AAC" if conv else (words({"codec": out.get("codec")})
                                                                                 or "AAC"),
                                     NATIVE_FILES_WORDS if (native and conv) else None),
    }
    if conv:
        msg = (f"Sound of this recording run: the camera sent {camera_words(cam) or 'sound in a format not read'}; "
               f"the recorder converted it to {stored_words} (lossy) for the video files. "
               + ("The camera's own sound is also kept unchanged, in the run's sound files (aud_NNNNNN.mka)."
                  if native else "The camera's own sound is not kept."))
    else:
        msg = (f"Sound of this recording run: the camera sent {camera_words(cam) or stored_words}; stored as sent "
               "(copied unchanged, not converted).")
    return msg, detail


__all__ = ["ACTIONS", "FORMATS", "AudioGuard", "StreamNotes", "camera_sound_sentence", "camera_streams",
           "camera_words", "converted", "parse_stream_description", "record_args", "sound_statement",
           "source_event", "split_level", "stored_audio", "wanted_action", "words"]
