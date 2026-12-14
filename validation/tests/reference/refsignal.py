"""The reference sound: L16 whose every byte is known in advance, at any position, for as long as needed.

Python standard library only, so that the reference device needs nothing but Python.

The signal is the one Sentinel's own tests use (``sentinel.media.testsignal_pcm``): a sine sweep from 300 Hz to
3000 Hz in 10 seconds, amplitude 12000, repeated; 16-bit big-endian samples (RFC 3551 section 4.5.11), 16000
samples a second, mono. The first 8 bytes (4 samples) of every second are a marker: ``A5 5A``, the second's
number as 4 bytes big-endian, ``C3 3C``. No two seconds are the same, so any stretch of recorded sound that
holds one marker can be placed in the sequence, and every byte of it can be compared.

It is written again here (not imported) so the reference device and the checker do not depend on the program
under test; ``test_reference_kit.py`` checks that both give the same bytes.

Unlike the test module this one does not build the whole signal in memory: ``read(offset, n)`` gives any part
of it, so a run of days needs no more memory than a run of minutes.
"""

from __future__ import annotations

import math
import struct

RATE = 16000
SAMPLE_BYTES = 2
BYTES_PER_SECOND = RATE * SAMPLE_BYTES
PERIOD_S = 10
MARKER_LEN = 8
PACKET_SAMPLES = 320                      # 20 ms, as the camera sends it
PACKET_BYTES = PACKET_SAMPLES * SAMPLE_BYTES
SECONDS_MAX = 1 << 32                     # the marker holds the second's number in 4 bytes (136 years)


def marker(second: int) -> bytes:
    return bytes([0xA5, 0x5A]) + struct.pack(">I", second & 0xFFFFFFFF) + bytes([0xC3, 0x3C])


def _period() -> bytes:
    out, phase = [], 0.0
    for i in range(PERIOD_S * RATE):
        t = i / RATE
        phase += 2 * math.pi * (300 + 2700 * ((t % 10.0) / 10.0)) / RATE
        out.append(int(12000 * math.sin(phase)))
    return struct.pack(f">{len(out)}h", *out)


class Signal:
    """The endless reference sound. ``read(offset, n)``: ``n`` bytes from byte ``offset``."""

    def __init__(self) -> None:
        self._period = _period()
        self._plen = len(self._period)

    def read(self, offset: int, n: int) -> bytes:
        if offset < 0 or n < 0:
            raise ValueError("offset and length must not be negative")
        if n == 0:
            return b""
        start = offset % self._plen
        reps = (start + n + self._plen - 1) // self._plen
        b = bytearray((self._period * reps)[start:start + n])
        sec = offset // BYTES_PER_SECOND
        while sec * BYTES_PER_SECOND < offset + n:
            m0 = sec * BYTES_PER_SECOND                # the marker's first byte in the signal
            lo, hi = max(m0, offset), min(m0 + MARKER_LEN, offset + n)
            if lo < hi:
                m = marker(sec)
                b[lo - offset:hi - offset] = m[lo - m0:hi - m0]
            sec += 1
        return bytes(b)

    def packet(self, index: int) -> bytes:
        """Sound packet ``index``: 20 ms, 320 samples, 640 bytes."""
        return self.read(index * PACKET_BYTES, PACKET_BYTES)


def locate(recorded: bytes) -> int | None:
    """Where ``recorded`` starts in the signal (a byte offset), from the first whole marker in it whose second
    agrees with the marker one second later when there is one. None if it holds no marker."""
    i = recorded.find(b"\xA5\x5A")
    while i >= 0:
        if i + MARKER_LEN <= len(recorded) and recorded[i + 6:i + 8] == b"\xC3\x3C":
            sec = struct.unpack(">I", recorded[i + 2:i + 6])[0]
            nxt = i + BYTES_PER_SECOND
            if nxt + MARKER_LEN > len(recorded) or recorded[nxt:nxt + MARKER_LEN] == marker(sec + 1):
                return sec * BYTES_PER_SECOND - i
        i = recorded.find(b"\xA5\x5A", i + 1)
    return None
