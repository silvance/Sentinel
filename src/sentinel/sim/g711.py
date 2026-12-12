"""G.711 sound whose every byte is known in advance (development, tests and the self-test).

Native camera sound (2026-12-11, docs/branches/audio-recording.md) is kept as the camera sent it. To show that
nothing in it was changed, lost, repeated or reordered, the test cameras send sound generated here and the
recorded files are compared with it byte for byte. The encoders are written from ITU-T G.711 (the segment /
quantisation rules), not taken from FFmpeg, so the comparison does not rest on the tool under test.

The signal: a sine sweep from 300 Hz to 3000 Hz every 10 seconds, at 8000 samples a second. The first 8 bytes of
every second are a marker (``A5 5A``, the second's number as 4 bytes big-endian, ``C3 3C``), so any stretch of
recorded sound can be placed in the generated sequence without searching for the sweep.
"""

from __future__ import annotations

import math
import struct

RATE = 8000
MARKER_LEN = 8
_BIAS = 0x84
_CLIP = 32635


def mulaw(sample: int) -> int:
    """One 16-bit linear sample as a G.711 µ-law byte."""
    sign = 0x80 if sample < 0 else 0
    if sample < 0:
        sample = -sample
    sample = min(sample, _CLIP) + _BIAS
    exp, mask = 7, 0x4000
    while exp > 0 and not (sample & mask):
        exp -= 1
        mask >>= 1
    mant = (sample >> (exp + 3)) & 0x0F
    return (~(sign | (exp << 4) | mant)) & 0xFF


def alaw(sample: int) -> int:
    """One 16-bit linear sample as a G.711 A-law byte."""
    sign = 0x80 if sample >= 0 else 0
    if sample < 0:
        sample = -sample - 1
    sample = min(sample, 32767)
    if sample >= 256:
        exp, mask = 7, 0x4000
        while exp > 1 and not (sample & mask):
            exp -= 1
            mask >>= 1
        code = (exp << 4) | ((sample >> (exp + 3)) & 0x0F)
    else:
        code = sample >> 4
    return (sign | code) ^ 0x55


def mulaw_to_linear(b: int) -> int:
    b = ~b & 0xFF
    t = (((b & 0x0F) << 3) + _BIAS) << ((b & 0x70) >> 4)
    return (_BIAS - t) if b & 0x80 else (t - _BIAS)


def alaw_to_linear(b: int) -> int:
    b ^= 0x55
    t = (b & 0x0F) << 4
    seg = (b & 0x70) >> 4
    if seg == 0:
        t += 8
    elif seg == 1:
        t += 0x108
    else:
        t = (t + 0x108) << (seg - 1)
    return t if b & 0x80 else -t


def linear(seconds: float, rate: int = RATE, start_sample: int = 0) -> list[int]:
    """The sweep as 16-bit samples (phase continuous from sample 0)."""
    out, phase = [], 0.0
    n0 = int(start_sample)
    for i in range(n0 + int(seconds * rate)):
        t = i / rate
        phase += 2 * math.pi * (300 + 2700 * ((t % 10.0) / 10.0)) / rate
        if i >= n0:
            out.append(int(12000 * math.sin(phase)))
    return out


def generate(seconds: int, law: str = "mulaw", rate: int = RATE) -> bytes:
    """``seconds`` of the test signal as G.711 bytes (``law``: "mulaw" or "alaw"), markers included."""
    if law not in ("mulaw", "alaw"):
        raise ValueError("law must be 'mulaw' or 'alaw'")
    enc = mulaw if law == "mulaw" else alaw
    table = {}
    b = bytearray()
    for s in linear(seconds, rate):
        c = table.get(s)
        if c is None:
            c = table[s] = enc(s)
        b.append(c)
    for sec in range(int(seconds)):
        b[sec * rate: sec * rate + MARKER_LEN] = marker(sec)
    return bytes(b)


def marker(second: int) -> bytes:
    return bytes([0xA5, 0x5A]) + struct.pack(">I", second) + bytes([0xC3, 0x3C])


def locate(recorded: bytes, rate: int = RATE) -> int | None:
    """Where ``recorded`` (a stretch of the test signal) starts in the generated sequence: the byte offset, from
    the first whole marker in it. None if it holds no marker."""
    i = recorded.find(b"\xA5\x5A")
    while i >= 0:
        if i + MARKER_LEN <= len(recorded) and recorded[i + 6:i + 8] == b"\xC3\x3C":
            sec = struct.unpack(">I", recorded[i + 2:i + 6])[0]
            return sec * rate - i
        i = recorded.find(b"\xA5\x5A", i + 1)
    return None
