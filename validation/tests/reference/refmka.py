"""Read the sound blocks of a Matroska sound file (Python standard library only; no FFmpeg, no Sentinel code).

Written from the Matroska specification (RFC 9559) and EBML (RFC 8794), for the files Sentinel's recorder
writes (``aud_NNNNNN.mka``): one sound track, SimpleBlocks (or Blocks in BlockGroups) without lacing. A file
that was cut off while being written is read up to its last whole block and marked ``truncated``.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

EBML, SEGMENT, INFO, TRACKS, CLUSTER = 0x1A45DFA3, 0x18538067, 0x1549A966, 0x1654AE6B, 0x1F43B675
TIMESTAMP_SCALE, TRACK_ENTRY, CODEC_ID, AUDIO = 0x2AD7B1, 0xAE, 0x86, 0xE1
SAMPLING_FREQUENCY, CHANNELS, BIT_DEPTH = 0xB5, 0x9F, 0x6264
CLUSTER_TIMESTAMP, SIMPLE_BLOCK, BLOCK_GROUP, BLOCK = 0xE7, 0xA3, 0xA0, 0xA1
TOP_LEVEL = {SEGMENT, INFO, TRACKS, CLUSTER, 0x114D9B74, 0x1C53BB6B, 0x1254C367, 0x1941A469, 0x1043A770}
UNKNOWN = -1


class MkaError(ValueError):
    pass


class _End(Exception):
    """The file ends inside an element."""


@dataclass
class Sound:
    codec_id: str | None = None
    sample_rate: float | None = None
    channels: int | None = None
    bit_depth: int | None = None
    timestamp_scale_ns: int = 1_000_000
    blocks: list[tuple[int, bytes]] = field(default_factory=list)      # (time in scale units, sound bytes)
    truncated: bool = False

    @property
    def payload(self) -> bytes:
        return b"".join(b for _, b in self.blocks)


def _id(d: bytes, p: int) -> tuple[int, int]:
    if p >= len(d):
        raise _End
    first = d[p]
    n = 1
    while n <= 4 and not first & (0x80 >> (n - 1)):
        n += 1
    if n > 4:
        raise MkaError(f"bad element id at byte {p}")
    if p + n > len(d):
        raise _End
    return int.from_bytes(d[p:p + n], "big"), p + n


def _size(d: bytes, p: int) -> tuple[int, int]:
    if p >= len(d):
        raise _End
    first = d[p]
    n = 1
    while n <= 8 and not first & (0x80 >> (n - 1)):
        n += 1
    if n > 8:
        raise MkaError(f"bad element size at byte {p}")
    if p + n > len(d):
        raise _End
    v = int.from_bytes(d[p:p + n], "big") & ((1 << (7 * n)) - 1)
    return (UNKNOWN if v == (1 << (7 * n)) - 1 else v), p + n


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _float(b: bytes) -> float:
    return struct.unpack(">f" if len(b) == 4 else ">d", b)[0]


def read(data: bytes) -> Sound:
    s = Sound()
    try:
        _walk(data, 0, len(data), s, 0, None)
    except _End:
        s.truncated = True
    return s


def read_file(path: str | Path) -> Sound:
    return read(Path(path).read_bytes())


def _walk(d: bytes, p: int, end: int, s: Sound, parent: int, cluster_ts: list[int] | None) -> int:
    """Read the children of one element from ``p`` to ``end``; returns where it stopped."""
    while p < end:
        start = p
        eid, p = _id(d, p)
        size, p = _size(d, p)
        if parent == CLUSTER and eid in TOP_LEVEL:
            return start                               # a cluster of unknown size ends at the next top-level element
        body_end = end if size == UNKNOWN else p + size
        if eid in (SEGMENT, INFO, TRACKS, TRACK_ENTRY, AUDIO, BLOCK_GROUP):
            if size != UNKNOWN and body_end > len(d):
                s.truncated = True
                body_end = len(d)
            p = _walk(d, p, body_end, s, eid, cluster_ts)
            continue
        if eid == CLUSTER:
            ts: list[int] = [0]
            if size != UNKNOWN and body_end > len(d):
                s.truncated = True
                body_end = len(d)
            p = _walk(d, p, body_end, s, CLUSTER, ts)
            continue
        if size == UNKNOWN:
            raise MkaError(f"element {eid:#x} of unknown size at byte {start}")
        if body_end > len(d):
            raise _End
        body = d[p:body_end]
        if eid == TIMESTAMP_SCALE:
            s.timestamp_scale_ns = _uint(body)
        elif eid == CODEC_ID:
            s.codec_id = body.rstrip(b"\x00").decode("ascii", "replace")
        elif eid == SAMPLING_FREQUENCY:
            s.sample_rate = _float(body)
        elif eid == CHANNELS:
            s.channels = _uint(body)
        elif eid == BIT_DEPTH:
            s.bit_depth = _uint(body)
        elif eid == CLUSTER_TIMESTAMP and cluster_ts is not None:
            cluster_ts[0] = _uint(body)
        elif eid in (SIMPLE_BLOCK, BLOCK) and cluster_ts is not None:
            _, q = _size(body, 0)                      # the track number
            rel = struct.unpack(">h", body[q:q + 2])[0]
            flags = body[q + 2]
            if flags & 0x06:
                raise MkaError("laced blocks are not expected in these files")
            s.blocks.append((cluster_ts[0] + rel, bytes(body[q + 3:])))
        p = body_end
    return p
