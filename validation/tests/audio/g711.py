"""ITU-T G.711 mu-law and A-law, Python standard library only (TC-AUD ground truth).

Written for this validation from the algorithm of the ITU-T G.191 Software Tool Library reference code
(g711.c: ulaw_compress / ulaw_expand / alaw_compress / alaw_expand), which implements ITU-T G.711 Tables 1a/1b
and 2a/2b on 16-bit linear samples. It does not use ``audioop`` (removed in Python 3.13) or any part of
Sentinel or FFmpeg.

Conventions (as G.191): input and output are 16-bit two's-complement integers; mu-law works on the top 14
bits, A-law on the top 13 bits; negative inputs are taken as one's complement before the magnitude is
quantised. ``*_expand`` gives the decoder output value of ITU-T G.711 (the centre of each quantisation
interval), scaled to 16 bits: mu-law full scale is +/-32124, A-law full scale is +/-32256.
"""

from __future__ import annotations


def ulaw_compress(x: int) -> int:
    """One 16-bit linear sample -> one mu-law code (0..255)."""
    x = max(-32768, min(32767, int(x)))
    absno = ((~x) >> 2) + 33 if x < 0 else (x >> 2) + 33
    if absno > 0x1FFF:
        absno = 0x1FFF
    i = absno >> 6
    segno = 1
    while i != 0:
        segno += 1
        i >>= 1
    high = 0x8 - segno
    low = 0xF - ((absno >> segno) & 0xF)
    code = (high << 4) | low
    if x >= 0:
        code |= 0x80
    return code & 0xFF


def ulaw_expand(code: int) -> int:
    """One mu-law code -> its 16-bit linear decoder output value."""
    code &= 0xFF
    sign = -1 if code < 0x80 else 1
    m = ~code
    exponent = (m >> 4) & 0x7
    segment = exponent + 1
    mantissa = m & 0xF
    step = 4 << segment
    return sign * ((0x80 << exponent) + step * mantissa + step // 2 - 4 * 33)


def alaw_compress(x: int) -> int:
    """One 16-bit linear sample -> one A-law code (0..255, even bits inverted as transmitted)."""
    x = max(-32768, min(32767, int(x)))
    ix = ((~x) >> 4) if x < 0 else (x >> 4)
    if ix > 15:
        iexp = 1
        while ix > 16 + 15:
            ix >>= 1
            iexp += 1
        ix -= 16
        ix += iexp << 4
    if x >= 0:
        ix |= 0x80
    return (ix ^ 0x55) & 0xFF


def alaw_expand(code: int) -> int:
    """One A-law code -> its 16-bit linear decoder output value."""
    code &= 0xFF
    ix = (code ^ 0x55) & 0x7F
    iexp = ix >> 4
    mant = ix & 0xF
    if iexp > 0:
        mant += 16
    mant = (mant << 4) + 0x8
    if iexp > 1:
        mant <<= iexp - 1
    return mant if code > 127 else -mant


ULAW_TABLE = [ulaw_expand(c) for c in range(256)]
ALAW_TABLE = [alaw_expand(c) for c in range(256)]


def encode(samples: list[int], law: str = "mulaw") -> bytes:
    f = ulaw_compress if law == "mulaw" else alaw_compress
    return bytes(f(s) for s in samples)


def decode(data: bytes, law: str = "mulaw") -> list[int]:
    t = ULAW_TABLE if law == "mulaw" else ALAW_TABLE
    return [t[b] for b in data]


def self_check() -> dict[str, object]:
    """Known values of ITU-T G.711 and structural properties. Returns {"ok": bool, "checks": [...]}"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    # mu-law: G.711 Table 2a decoder outputs, 14-bit values x4 (G.191 16-bit scale).
    chk("ulaw 0x80 -> +32124 (positive full scale, 8031 x 4)", ulaw_expand(0x80) == 32124, str(ulaw_expand(0x80)))
    chk("ulaw 0x00 -> -32124", ulaw_expand(0x00) == -32124, str(ulaw_expand(0x00)))
    chk("ulaw 0xFF -> 0 (+0)", ulaw_expand(0xFF) == 0)
    chk("ulaw 0x7F -> 0 (-0)", ulaw_expand(0x7F) == 0)
    chk("ulaw 0xFE -> +8 (first step, 2 x 4)", ulaw_expand(0xFE) == 8, str(ulaw_expand(0xFE)))
    chk("ulaw 0xF0 -> +120 (end of segment 0: 30 x 4)", ulaw_expand(0xF0) == 120, str(ulaw_expand(0xF0)))
    chk("ulaw 0xEF -> +132 (start of segment 1: 33 x 4)", ulaw_expand(0xEF) == 132, str(ulaw_expand(0xEF)))
    chk("ulaw 0xE0 -> +372 (end of segment 1: 93 x 4)", ulaw_expand(0xE0) == 372, str(ulaw_expand(0xE0)))
    pos = [ulaw_expand(c) for c in range(0xFF, 0x7F, -1)]
    chk("ulaw positive outputs strictly increasing 0xFF..0x80", all(a < b for a, b in zip(pos, pos[1:])))
    chk("ulaw symmetric: expand(c) == -expand(c ^ 0x80)",
        all(ulaw_expand(c) == -ulaw_expand(c ^ 0x80) for c in range(256)))
    rt = [c for c in range(256) if c != 0x7F and ulaw_compress(ulaw_expand(c)) != c]
    chk("ulaw compress(expand(c)) == c for all codes except -0 (0x7F -> 0xFF)", not rt and ulaw_compress(0) == 0xFF,
        str(rt[:8]))
    chk("ulaw clip: +32767 -> 0x80, -32768 -> 0x00", ulaw_compress(32767) == 0x80 and ulaw_compress(-32768) == 0x00)
    # A-law: G.711 Table 1a decoder outputs, 13-bit values x8 (G.191 16-bit scale).
    chk("alaw 0xD5 -> +8 (smallest positive)", alaw_expand(0xD5) == 8, str(alaw_expand(0xD5)))
    chk("alaw 0x55 -> -8", alaw_expand(0x55) == -8)
    chk("alaw 0xAA -> +32256 (positive full scale, 4032 x 8)", alaw_expand(0xAA) == 32256, str(alaw_expand(0xAA)))
    chk("alaw 0x2A -> -32256", alaw_expand(0x2A) == -32256)
    apos = sorted(alaw_expand(c) for c in range(256) if alaw_expand(c) > 0)
    chk("alaw 128 distinct positive outputs", len(set(apos)) == 128)
    rta = [c for c in range(256) if alaw_compress(alaw_expand(c)) != c]
    chk("alaw compress(expand(c)) == c for all 256 codes", not rta, str(rta[:8]))
    return {"ok": all(c[1] for c in checks), "checks": [{"check": n, "ok": o, "detail": d} for n, o, d in checks]}


if __name__ == "__main__":
    import json

    print(json.dumps(self_check(), indent=1))
