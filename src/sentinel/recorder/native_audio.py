"""The camera's own sound, kept unchanged beside the video (native sound, 2026-12-11; docs/branches/audio-recording.md).

With sound switched on, the recorder's FFmpeg also copies the camera's sound stream, unchanged (``-c:a copy``),
into Matroska files ``aud_NNNNNN.mka`` in the run's folder (``ffmpeg_cmd.native_audio_args``). The AAC sound in
the video files stays as before: a listening copy made by the recorder. These native files are the original.

Each native sound file is evidence like a video file: when FFmpeg has finished with it, the finaliser reads it
back (with :mod:`sentinel.media.mka`, not FFmpeg), fsyncs it, hashes it (SHA-256 of the file, and of the sound
bytes alone), makes it read-only and records it in the recording log in one transaction (table ``audio_files``,
chain format 2). It is archived, listed, removed by the retention rule and exported with the video file it goes
with (``segment_id``).

What is checked at sealing (``validation_detail``): the codec and its parameters, the number of blocks and sound
bytes, the time stamps of the first and last block, and, for G.711 (whose bytes are samples), every place where
the time stamps say sound is missing or doubled inside the file (``holes``). Nothing is repaired: the file is
kept as it was written.
"""

from __future__ import annotations

import hashlib
import re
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
    end_ts_s: float | None = None          # end of the last block (G.711) or its start (other codecs)
    holes: list[dict[str, float]] | None = None
    hole_count: int = 0
    missing_s: float = 0.0
    overlap_s: float = 0.0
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
                          "missing_s": round(self.missing_s, 3), "overlap_s": round(self.overlap_s, 3)})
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
    bps = info.bytes_per_second()
    ins.durations_known = bps is not None and not ins.laced
    ins.first_ts_s = blocks[0].ts_ms / 1000.0
    if ins.durations_known and bps:
        ms_per_byte = 1000.0 / bps
        holes: list[dict[str, float]] = []
        for a, b in zip(blocks, blocks[1:]):
            expected = a.ts_ms + len(a.data) * ms_per_byte
            step = b.ts_ms - expected
            if step > HOLE_TOLERANCE_MS:
                ins.hole_count += 1
                ins.missing_s += step / 1000.0
                if len(holes) < MAX_HOLES_LISTED:
                    holes.append({"after_s": round(expected / 1000.0, 3), "missing_s": round(step / 1000.0, 3)})
            elif step < -HOLE_TOLERANCE_MS:
                ins.overlap_s += -step / 1000.0
        ins.holes = holes
        last = blocks[-1]
        ins.end_ts_s = round((last.ts_ms + len(last.data) * ms_per_byte) / 1000.0, 6)
    else:
        ins.end_ts_s = blocks[-1].ts_ms / 1000.0
    return ins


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


def files_in(run_dir: Path) -> list[Path]:
    try:
        return sorted(p for p in run_dir.iterdir() if AUDIO_RE.match(p.name))
    except OSError:
        return []


__all__ = ["AUDIO_RE", "AudioJob", "Inspection", "associated_segment", "files_in", "inspect"]
