"""The camera's own sound, kept unchanged beside the video (2026-12-11; docs/branches/audio-recording.md).

With sound switched on, the recorder's FFmpeg also copies the camera's sound stream, unchanged (``-c:a copy``),
into Matroska files ``aud_NNNNNN.mka`` in the run's folder (``ffmpeg_cmd.native_audio_args``). The AAC sound in
the video files stays as before: a listening copy made by the recorder. These native files are the original.

Each native sound file is evidence like a video file: when FFmpeg has finished with it, the finaliser reads it
back (with :mod:`sentinel.media.mka`, not FFmpeg), fsyncs it, hashes it (SHA-256 of the file, and of the sound
bytes alone), makes it read-only and records it in the recording log in one transaction (table ``audio_files``,
chain format 2). It is archived, listed, removed by the retention rule and exported with the video file it goes
with (``segment_id``).

What is checked at sealing (``validation_detail``): the codec and its parameters, the number of blocks and sound
bytes, the time stamps of the first and last block, and, for G.711 and linear PCM such as L16 (whose bytes are
samples), every place where the time stamps say sound is missing or doubled inside the file (``holes``). That
check counts samples: each block holds (its bytes / bytes per sample frame) samples, so the next block should
start that many samples later; Matroska time stamps are whole milliseconds, so a step of up to
``HOLE_TOLERANCE_MS`` is rounding. Nothing is repaired: the file is kept as it was written.

The sound bytes are hashed as stored (``payload_sha256``): for L16 the big-endian samples exactly as the camera
sent them in its RTP packets (2026-12-12). Nothing here or in the recorder converts, resamples, filters or
changes the level of the native sound.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..media import mka

AUDIO_RE = re.compile(r"^aud_(\d{6,})\.mka$")
HOLE_TOLERANCE_MS = 2.0          # Matroska time stamps are whole milliseconds: a block may be off by under 1 ms
MAX_HOLES_LISTED = 20


@dataclass(frozen=True)
class AudioJob:
    """Seal one native sound file (finaliser queue). ``kind``: "closed" (FFmpeg listed it, with its times on the
    run's timeline) or "interrupted" (the writer ended without listing it)."""
    run_id: str
    filename: str
    kind: str
    stream_start_s: float | None = None
    stream_end_s: float | None = None


@dataclass
class Inspection:
    readable: bool
    reason: str | None = None
    codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    block_count: int = 0
    payload_bytes: int = 0
    payload_sha256: str | None = None
    first_ts_s: float | None = None
    end_ts_s: float | None = None          # end of the last block (G.711, PCM) or its start (other codecs)
    holes: list[dict[str, float]] | None = None
    hole_count: int = 0
    missing_s: float = 0.0
    overlap_s: float = 0.0
    samples: int | None = None             # sample frames in the file (codecs whose bytes are samples)
    missing_samples: int = 0
    overlap_samples: int = 0
    partial_blocks: int = 0                # blocks whose bytes are not a whole number of sample frames
    truncated: bool = False
    finalized: bool = False
    laced: bool = False
    durations_known: bool = False

    @property
    def duration_s(self) -> float | None:
        if self.first_ts_s is None or self.end_ts_s is None:
            return None
        return round(self.end_ts_s - self.first_ts_s, 6)

    def warnings(self) -> list[str]:
        w = []
        if not self.readable:
            w.append("audio_unreadable")
        if self.readable and self.block_count == 0:
            w.append("audio_empty")
        if self.truncated:
            w.append("audio_file_cut_off")
        if self.hole_count:
            w.append("audio_missing_in_file")
        if self.overlap_s:
            w.append("audio_time_overlap")
        if self.laced:
            w.append("audio_laced_blocks")
        if self.partial_blocks:
            w.append("audio_partial_sample")
        return w

    def detail(self) -> dict[str, Any]:
        d: dict[str, Any] = {"reader": "sentinel.media.mka", "readable": self.readable}
        if self.reason:
            d["reason"] = self.reason
        if self.readable:
            d.update({"codec": self.codec, "sample_rate": self.sample_rate, "channels": self.channels,
                      "blocks": self.block_count, "payload_bytes": self.payload_bytes,
                      "first_ts_s": self.first_ts_s, "end_ts_s": self.end_ts_s,
                      "container_finalized": self.finalized, "container_cut_off": self.truncated,
                      "durations_known": self.durations_known})
            if self.durations_known:
                d.update({"holes": self.holes or [], "hole_count": self.hole_count,
                          "missing_s": round(self.missing_s, 3), "overlap_s": round(self.overlap_s, 3),
                          "samples": self.samples, "missing_samples": self.missing_samples,
                          "overlap_samples": self.overlap_samples})
                if self.partial_blocks:
                    d["partial_sample_blocks"] = self.partial_blocks
        return d


def inspect(path: Path) -> Inspection:
    """Read a native sound file (it may have been cut off by a crash) and describe it."""
    try:
        info = mka.read_file(path)
    except (OSError, mka.MkaError, ValueError, IndexError) as exc:
        return Inspection(readable=False, reason=f"{type(exc).__name__}: {exc}"[:300])
    blocks = info.blocks
    payload = info.payload
    rate = int(info.sample_rate) if info.sample_rate else None
    ins = Inspection(readable=True, codec=info.codec, sample_rate=rate, channels=info.channels,
                     block_count=len(blocks), payload_bytes=len(payload),
                     payload_sha256=hashlib.sha256(payload).hexdigest(), truncated=info.truncated,
                     finalized=info.finalized, laced=any(b.laced for b in blocks))
    if not blocks:
        return ins
    fb = info.frame_bytes()
    ins.durations_known = bool(fb and rate) and not ins.laced
    ins.first_ts_s = blocks[0].ts_ms / 1000.0
    if ins.durations_known and fb and rate:
        # In samples (2026-12-12): where each block starts, from its time stamp, and how many samples it holds.
        tol = max(1, round(HOLE_TOLERANCE_MS * rate / 1000.0))
        starts = [round(b.ts_ms * rate / 1000.0) for b in blocks]
        counts = [len(b.data) // fb for b in blocks]
        ins.partial_blocks = sum(1 for b in blocks if len(b.data) % fb)
        ins.samples = sum(counts)
        holes: list[dict[str, float]] = []
        for k in range(len(blocks) - 1):
            expected = starts[k] + counts[k]
            step = starts[k + 1] - expected
            if step > tol:
                ins.hole_count += 1
                ins.missing_samples += step
                if len(holes) < MAX_HOLES_LISTED:
                    holes.append({"after_s": round(expected / rate, 3), "missing_s": round(step / rate, 3),
                                  "missing_samples": step})
            elif step < -tol:
                ins.overlap_samples += -step
        ins.missing_s = ins.missing_samples / rate
        ins.overlap_s = ins.overlap_samples / rate
        ins.holes = holes
        ins.end_ts_s = round((starts[-1] + counts[-1]) / rate, 6)
    else:
        ins.end_ts_s = blocks[-1].ts_ms / 1000.0
    return ins


# Bytes per sample of the codecs whose bytes are samples (FFmpeg's names), for the storage the native sound needs.
SAMPLE_BYTES = {"pcm_mulaw": 1, "pcm_alaw": 1, "pcm_u8": 1, "pcm_s16be": 2, "pcm_s16le": 2, "pcm_s24be": 3,
                "pcm_s24le": 3, "pcm_s32be": 4, "pcm_s32le": 4}


def sound_bytes_per_second(info: dict[str, Any] | None) -> float | None:
    """The camera's sound in bytes a second, from what it sends (``{"codec", "sample_rate", "channels"}``, as
    ``recorder.audio.camera_streams`` gives it); None when that is not known or the codec's size varies. L16 at
    16000 Hz, mono: 32000 bytes a second (about 115 MB an hour). The Matroska file adds a little (measured: about
    44 bytes per 20 ms block)."""
    if not info:
        return None
    per = SAMPLE_BYTES.get(str(info.get("codec") or ""))
    try:
        rate, ch = int(info.get("sample_rate") or 0), int(info.get("channels") or 1)
    except (TypeError, ValueError):
        return None
    return float(per * rate * ch) if per and rate > 0 and ch > 0 else None


def associated_segment(ledger: Any, run_id: str, seq: int) -> str | None:
    """The video file a native sound file goes with: the run's video file of the same number, else the run's last
    one before it, else its first one (None: the run has no video file)."""
    rows = ledger.query("SELECT segment_id, seq FROM segments WHERE run_id=? ORDER BY seq", (run_id,))
    if not rows:
        return None
    same = [r for r in rows if r["seq"] == seq]
    if same:
        return str(same[0]["segment_id"])
    before = [r for r in rows if r["seq"] < seq]
    return str((before[-1] if before else rows[0])["segment_id"])


def tie_is_settled(sound_seq: int, video_seqs: Iterable[int], closed_after: int) -> bool:
    """Whether a closed sound file can be sealed now, so that the video file it is tied to
    (:func:`associated_segment`) does not depend on which of FFmpeg's two outputs reached the disk first.

    FFmpeg writes the sound output at once and the video output after interleaving it with the AAC copy, so a
    sound file can be listed as closed a moment before the video file of its number exists; sealed then, it was
    tied to the video file before, and the video file of its number had no sound file (validation O-2, 0.3.38:
    seen with 2-second files, where the two events are 0.4 s apart). Settled: the video file of its number, or a
    later one, is in the recording log. If neither comes, the wait ends when the next sound file has closed too
    (``closed_after``: the closed sound files listed after this one), so a sound file is never left unsealed for
    more than one file's length; a run's end seals all that are left (every video file is registered by then)."""
    return closed_after > 0 or any(v >= sound_seq for v in video_seqs)


def files_in(run_dir: Path) -> list[Path]:
    try:
        return sorted(p for p in run_dir.iterdir() if AUDIO_RE.match(p.name))
    except OSError:
        return []


__all__ = ["AUDIO_RE", "AudioJob", "Inspection", "SAMPLE_BYTES", "associated_segment", "files_in", "inspect",
           "sound_bytes_per_second", "tie_is_settled"]
