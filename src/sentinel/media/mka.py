"""A small Matroska (EBML) reader for the native sound files (``aud_NNNNNN.mka``; native sound 2026-12-11).

It reads what the recorder needs to know about a native sound file without FFmpeg: the track's codec (Matroska
CodecID, and for G.711 the WAVE format tag in CodecPrivate), sample rate, channels and bit depth, and every block
of sound with its time stamp. Linear PCM (``A_PCM/INT/BIG``, ``A_PCM/INT/LIT``; 2026-12-12, the L16 a camera sends
as RTP ``L16``) is read as it is stored: the block bytes are the samples, in the byte order the CodecID names. The bytes of a block are the camera's sound exactly as it was sent (``-c:a copy``).

Written from the Matroska / EBML specifications (RFC 8794, the Matroska element table), not from FFmpeg, so that
the self-test and the tests can check FFmpeg's output against a reader that does not share its code. It reads
files written live: elements of unknown size (a file cut off by a crash or power loss) and a cut-off last element
(``truncated``). Laced blocks (several frames in one block, which FFmpeg's Matroska writer does not use for sound)
are reported, not split.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

EBML = 0x1A45DFA3
SEGMENT = 0x18538067
CLUSTER = 0x1F43B675
TRACKS = 0x1654AE6B
TRACK_ENTRY = 0xAE
INFO = 0x1549A966
TIMESTAMP_SCALE = 0x2AD7B1
CLUSTER_TIMESTAMP = 0xE7
SIMPLE_BLOCK = 0xA3
BLOCK_GROUP = 0xA0
BLOCK = 0xA1
CODEC_ID = 0x86
CODEC_PRIVATE = 0x63A2
TRACK_TYPE = 0x83
AUDIO = 0xE1
SAMPLING_FREQUENCY = 0xB5
CHANNELS = 0x9F
BIT_DEPTH = 0x6264
TOP_LEVEL = (SEGMENT, CLUSTER, TRACKS, INFO, 0x1C53BB6B, 0x1254C367, 0x114D9B74, 0x1941A469, 0x1043A770)

# WAVE format tags carried in CodecPrivate of A_MS/ACM (Matroska's way of holding G.711)
WAVE_TAGS = {0x0001: "pcm_s16le", 0x0006: "pcm_alaw", 0x0007: "pcm_mulaw"}
CODEC_IDS = {"A_AAC": "aac", "A_OPUS": "opus", "A_MPEG/L2": "mp2", "A_MPEG/L3": "mp3", "A_AC3": "ac3"}
# Linear PCM in Matroska: integer samples, big- or little-endian, of BitDepth bits (FFmpeg's names). 8-bit
# little-endian PCM is unsigned (Matroska codec table).
PCM_CODECS = {("A_PCM/INT/BIG", 16): "pcm_s16be", ("A_PCM/INT/BIG", 24): "pcm_s24be", ("A_PCM/INT/BIG", 32): "pcm_s32be",
              ("A_PCM/INT/LIT", 8): "pcm_u8", ("A_PCM/INT/LIT", 16): "pcm_s16le", ("A_PCM/INT/LIT", 24): "pcm_s24le",
              ("A_PCM/INT/LIT", 32): "pcm_s32le"}
G711 = ("pcm_mulaw", "pcm_alaw")


class MkaError(ValueError):
    pass


@dataclass
class Block:
    ts_ms: int            # time stamp in milliseconds (the file's TimestampScale is checked to be 1 ms)
    data: bytes
    laced: bool = False


@dataclass
class MkaInfo:
    codec_id: str | None = None
    codec_private: bytes = b""
    sample_rate: float | None = None
    channels: int | None = None
    bit_depth: int | None = None
    timestamp_scale_ns: int = 1_000_000
    blocks: list[Block] = field(default_factory=list)
    truncated: bool = False          # the file ends inside an element (cut off while being written)
    finalized: bool = False          # the Segment has a known size (the writer closed the file normally)

    @property
    def codec(self) -> str | None:
        """FFmpeg-style codec name: pcm_mulaw / pcm_alaw for G.711 in A_MS/ACM; pcm_s16be etc. for linear PCM
        (A_PCM/INT/BIG or LIT with its BitDepth; without a BitDepth the CodecID itself); else from the CodecID."""
        if self.codec_id == "A_MS/ACM" and len(self.codec_private) >= 2:
            tag = struct.unpack("<H", self.codec_private[:2])[0]
            return WAVE_TAGS.get(tag, f"wave_0x{tag:04x}")
        if self.codec_id and self.codec_id.startswith("A_PCM/"):
            return PCM_CODECS.get((self.codec_id, self.bit_depth or 0), self.codec_id)
        return CODEC_IDS.get(self.codec_id or "", self.codec_id)

    @property
    def payload(self) -> bytes:
        return b"".join(b.data for b in self.blocks)

    def frame_bytes(self) -> int | None:
        """Bytes per sample frame (one sample of every channel) for codecs whose bytes are samples: G.711 one byte
        per sample, linear PCM BitDepth / 8. None for any other codec (its bytes do not map to time)."""
        codec = self.codec
        if codec in G711:
            per_sample = 1
        elif codec in PCM_CODECS.values() and self.bit_depth:
            per_sample = self.bit_depth // 8
        else:
            return None
        return per_sample * int(self.channels or 1)

    def bytes_per_second(self) -> float | None:
        """For constant-rate codecs whose bytes map to time (G.711, linear PCM)."""
        fb = self.frame_bytes()
        if fb and self.sample_rate:
            return float(self.sample_rate) * fb
        return None


def _vint(buf: bytes, pos: int, marker: bool) -> tuple[int, int, bool]:
    if pos >= len(buf):
        raise EOFError
    first = buf[pos]
    if first == 0:
        raise MkaError(f"invalid variable-length number at byte {pos}")
    length = 1
    mask = 0x80
    while not (first & mask):
        mask >>= 1
        length += 1
    if pos + length > len(buf):
        raise EOFError
    val = first if marker else first & (mask - 1)
    for k in range(1, length):
        val = (val << 8) | buf[pos + k]
    unknown = (not marker) and val == (1 << (7 * length)) - 1
    return val, length, unknown


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big") if b else 0


def read(data: bytes) -> MkaInfo:
    """Read a whole file's bytes. Raises MkaError if it is not Matroska."""
    info = MkaInfo()
    pos = 0
    try:
        eid, il, _ = _vint(data, 0, True)
        size, sl, _ = _vint(data, il, False)
    except EOFError:
        raise MkaError("too short for a Matroska file") from None
    if eid != EBML:
        raise MkaError("not a Matroska file (no EBML header)")
    pos = il + sl + size
    while pos < len(data):
        try:
            eid, il, _ = _vint(data, pos, True)
            size, sl, unknown = _vint(data, pos + il, False)
        except EOFError:
            info.truncated = True
            break
        body = pos + il + sl
        if eid == SEGMENT:
            info.finalized = not unknown
            end = len(data) if unknown else min(body + size, len(data))
            if not unknown and body + size > len(data):
                info.truncated = True
            _segment(data, body, end, info)
            pos = end
        else:
            pos = body + (0 if unknown else size)
    if info.timestamp_scale_ns != 1_000_000:
        raise MkaError(f"unexpected TimestampScale {info.timestamp_scale_ns} ns (1 ms expected)")
    return info


def read_file(path: str | Path) -> MkaInfo:
    return read(Path(path).read_bytes())


def _segment(data: bytes, pos: int, end: int, info: MkaInfo) -> None:
    while pos < end:
        try:
            eid, il, _ = _vint(data, pos, True)
            size, sl, unknown = _vint(data, pos + il, False)
        except EOFError:
            info.truncated = True
            return
        body = pos + il + sl
        if eid == CLUSTER:
            pos = _cluster(data, body, end if unknown else min(body + size, end), info)
            if not unknown and body + size > end:
                info.truncated = True
            continue
        el_end = end if unknown else body + size
        if el_end > end:
            info.truncated = True
            el_end = end
        if eid == INFO:
            _info(data, body, el_end, info)
        elif eid == TRACKS:
            _tracks(data, body, el_end, info)
        pos = el_end


def _info(data: bytes, pos: int, end: int, info: MkaInfo) -> None:
    for eid, body, el_end in _children(data, pos, end):
        if eid == TIMESTAMP_SCALE:
            info.timestamp_scale_ns = _uint(data[body:el_end])


def _tracks(data: bytes, pos: int, end: int, info: MkaInfo) -> None:
    entries = [(b, e) for eid, b, e in _children(data, pos, end) if eid == TRACK_ENTRY]
    if len(entries) != 1:
        raise MkaError(f"{len(entries)} tracks; a native sound file has exactly one")
    for eid, body, el_end in _children(data, *entries[0]):
        if eid == CODEC_ID:
            info.codec_id = data[body:el_end].decode("ascii", "replace").rstrip("\x00")
        elif eid == CODEC_PRIVATE:
            info.codec_private = bytes(data[body:el_end])
        elif eid == TRACK_TYPE and _uint(data[body:el_end]) != 2:
            raise MkaError("the track is not sound")
        elif eid == AUDIO:
            for aid, ab, ae in _children(data, body, el_end):
                if aid == SAMPLING_FREQUENCY:
                    n = ae - ab
                    info.sample_rate = struct.unpack(">d" if n == 8 else ">f", data[ab:ae])[0] if n in (4, 8) else None
                elif aid == CHANNELS:
                    info.channels = _uint(data[ab:ae])
                elif aid == BIT_DEPTH:
                    info.bit_depth = _uint(data[ab:ae])


def _children(data: bytes, pos: int, end: int):  # noqa: ANN202
    while pos < end:
        try:
            eid, il, _ = _vint(data, pos, True)
            size, sl, unknown = _vint(data, pos + il, False)
        except EOFError:
            return
        body = pos + il + sl
        el_end = end if unknown else min(body + size, end)
        yield eid, body, el_end
        pos = el_end


def _cluster(data: bytes, pos: int, end: int, info: MkaInfo) -> int:
    """Read one cluster from ``pos``; returns where the next top-level element starts."""
    cts = 0
    while pos < end:
        try:
            eid, il, _ = _vint(data, pos, True)
            size, sl, unknown = _vint(data, pos + il, False)
        except EOFError:
            info.truncated = True
            return len(data)
        if eid in TOP_LEVEL:            # the next cluster (after a cluster of unknown size)
            return pos
        body = pos + il + sl
        if unknown:
            raise MkaError(f"element 0x{eid:x} of unknown size inside a cluster")
        el_end = body + size
        if el_end > len(data):
            info.truncated = True
            return len(data)
        if eid == CLUSTER_TIMESTAMP:
            cts = _uint(data[body:el_end])
        elif eid == SIMPLE_BLOCK:
            info.blocks.append(_block(data, body, el_end, cts))
        elif eid == BLOCK_GROUP:
            for gid, gb, ge in _children(data, body, el_end):
                if gid == BLOCK:
                    info.blocks.append(_block(data, gb, ge, cts))
        pos = el_end
    return pos


def _block(data: bytes, pos: int, end: int, cluster_ts: int) -> Block:
    track, tl, _ = _vint(data, pos, False)
    rel = struct.unpack(">h", data[pos + tl:pos + tl + 2])[0]
    flags = data[pos + tl + 2]
    return Block(cluster_ts + rel, bytes(data[pos + tl + 3:end]), laced=bool(flags & 0x06))
