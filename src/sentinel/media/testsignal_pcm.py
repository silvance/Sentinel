"""L16 sound whose every byte is known in advance (development, tests and the self-test; 2026-12-12).

The deployed camera sends its sound as RTP ``L16/16000/1``: linear 16-bit samples, big-endian (network order,
RFC 3551 section 4.5.11), 16000 samples a second, mono. Sentinel keeps those bytes unchanged. To show that
nothing in them was changed, lost, repeated or reordered, the test cameras send sound generated here and the
recorded files are compared with it byte for byte.

The signal: the sweep of ``sentinel.sim.g711`` (300 Hz to 3000 Hz in 10 seconds, amplitude 12000), at 16000
samples a second, as 16-bit big-endian samples; one 10-second sweep is repeated. The first 8 bytes (4 samples) of
every second are a marker (``A5 5A``, the second's number as 4 bytes big-endian, ``C3 3C``), so any stretch of
recorded sound can be placed in the generated sequence, and no two seconds are the same.
"""

from __future__ import annotations

import struct

from . import testsignal_g711 as g711

RATE = 16000
SAMPLE_BYTES = 2
BYTES_PER_SECOND = RATE * SAMPLE_BYTES
PERIOD_S = 10


def generate(seconds: int) -> bytes:
    """``seconds`` of the test signal as L16 (16-bit big-endian, 16000 Hz, mono), markers included."""
    one = g711.linear(PERIOD_S, RATE)
    period = struct.pack(f">{len(one)}h", *one)
    reps = -(-int(seconds) // PERIOD_S)
    b = bytearray((period * reps)[:int(seconds) * BYTES_PER_SECOND])
    for sec in range(int(seconds)):
        b[sec * BYTES_PER_SECOND: sec * BYTES_PER_SECOND + g711.MARKER_LEN] = g711.marker(sec)
    return bytes(b)


def samples(data: bytes) -> list[int]:
    """L16 bytes as sample values (big-endian)."""
    return list(struct.unpack(f">{len(data) // 2}h", data[:len(data) // 2 * 2]))


def locate(recorded: bytes) -> int | None:
    """Where ``recorded`` (a stretch of the test signal) starts in the generated sequence: the byte offset, from
    the first whole marker in it. None if it holds no marker."""
    return g711.locate(recorded, BYTES_PER_SECOND)
