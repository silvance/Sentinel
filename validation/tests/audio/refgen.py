"""Reference sound for TC-AUD: what a G.711 camera would send, every sample known in advance.

Python standard library only. Nothing here uses Sentinel or FFmpeg.

The programme is a sequence of 1-second frames at 8000 samples/s. Frame N (N = 0, 1, 2, ...; "second N"):

  samples    0..  31   marker click: 2000 Hz burst, Hann window, peak 29000 (alignment and audio/video marker)
  samples  160..2079   second counter: 12 bits, most significant first, 160 samples (20 ms) each;
                       bit 0 = 1200 Hz, bit 1 = 2400 Hz, amplitude 16384, 16-sample raised-cosine edges
  samples 2400..7599   test content, chosen by N mod 16 (CONTENT below), 80-sample (10 ms) raised-cosine edges
  everything else      digital silence (linear 0 -> mu-law 0xFF, A-law 0xD5)

dBFS: a sine of peak amplitude 32768 is 0 dBFS.

Three ground truths per law:
  ideal   the linear 16-bit programme before G.711 (rounded floats)
  codes   the G.711 byte stream (what the camera sends; one byte per sample)
  pcm     the exact linear values those codes decode to (ITU-T G.711 decoder output, 16-bit scale)
The camera "says" ``codes``; ``pcm`` is the exact sound that represents. TC-AUD compares the recording with
``pcm``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from array import array
from pathlib import Path

import g711

FS = 8000
CLICK = (0, 32)
COUNTER = (160, 2080)
BIT_LEN = 160
BITS = 12
F_BIT = (1200.0, 2400.0)
CONTENT_SPAN = (2400, 7600)
CONTENT_RAMP = 80

# (kind, parameters); level in dBFS
CONTENT: list[dict] = [
    {"kind": "sweep", "f0": 50.0, "f1": 3900.0, "dbfs": -6.0},
    {"kind": "silence"},
    {"kind": "tone", "f": 100.0, "dbfs": -20.0},
    {"kind": "tone", "f": 250.0, "dbfs": -20.0},
    {"kind": "tone", "f": 500.0, "dbfs": -20.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 2000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 3000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 3600.0, "dbfs": -20.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -3.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -10.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -30.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -40.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -60.0},
    {"kind": "twotone", "f": 697.0, "f2": 1209.0, "dbfs": -12.0},
    {"kind": "tone", "f": 3900.0, "dbfs": -20.0},
]


CONTENT_8K = CONTENT
# 16 kHz (the SentinelCam L16 stream, 2026-12-11): the same frame layout in time, tones up to 7.8 kHz
CONTENT_16K: list[dict] = [
    {"kind": "sweep", "f0": 50.0, "f1": 7900.0, "dbfs": -6.0},
    {"kind": "silence"},
    {"kind": "tone", "f": 100.0, "dbfs": -20.0},
    {"kind": "tone", "f": 250.0, "dbfs": -20.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 2000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 3000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 4000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 5000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 6000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 7000.0, "dbfs": -20.0},
    {"kind": "tone", "f": 7800.0, "dbfs": -20.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -3.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -10.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -30.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -40.0},
    {"kind": "tone", "f": 1000.0, "dbfs": -60.0},
    {"kind": "twotone", "f": 697.0, "f2": 1209.0, "dbfs": -12.0},
]
EDGE = 16


def set_rate(fs: int) -> None:
    """Switch the programme to 8000 or 16000 samples/s: the same layout in time, scaled in samples."""
    global FS, CLICK, COUNTER, BIT_LEN, CONTENT_SPAN, CONTENT_RAMP, CONTENT, EDGE
    k = fs // 8000
    FS = fs
    CLICK = (0, 32 * k)
    COUNTER = (160 * k, 2080 * k)
    BIT_LEN = 160 * k
    CONTENT_SPAN = (2400 * k, 7600 * k)
    CONTENT_RAMP = 80 * k
    EDGE = 16 * k
    CONTENT = CONTENT_8K if fs == 8000 else CONTENT_16K


def amp(dbfs: float) -> float:
    return 32768.0 * 10 ** (dbfs / 20.0)


def _ramp(i: int, n: int, r: int) -> float:
    if i < r:
        return 0.5 - 0.5 * math.cos(math.pi * (i + 0.5) / r)
    if i >= n - r:
        return 0.5 - 0.5 * math.cos(math.pi * (n - i - 0.5) / r)
    return 1.0


def content_of(n: int) -> dict:
    return CONTENT[n % len(CONTENT)]


def second_frame(n: int) -> list[float]:
    """The 8000 ideal samples of second ``n`` (floats, 16-bit scale)."""
    x = [0.0] * FS
    a, b = CLICK
    for i in range(a, b):
        w = 0.5 - 0.5 * math.cos(2 * math.pi * (i - a + 0.5) / (b - a))
        x[i] = 29000.0 * w * math.sin(2 * math.pi * 2000.0 * (i - a) / FS)
    for k in range(BITS):
        bit = (n >> (BITS - 1 - k)) & 1
        f = F_BIT[bit]
        s0 = COUNTER[0] + k * BIT_LEN
        for j in range(BIT_LEN):
            x[s0 + j] = 16384.0 * _ramp(j, BIT_LEN, EDGE) * math.sin(2 * math.pi * f * j / FS)
    c = content_of(n)
    s0, s1 = CONTENT_SPAN
    m = s1 - s0
    if c["kind"] == "tone":
        A, f = amp(c["dbfs"]), c["f"]
        for j in range(m):
            x[s0 + j] = A * _ramp(j, m, CONTENT_RAMP) * math.sin(2 * math.pi * f * j / FS)
    elif c["kind"] == "twotone":
        A = amp(c["dbfs"])
        for j in range(m):
            x[s0 + j] = A * _ramp(j, m, CONTENT_RAMP) * (math.sin(2 * math.pi * c["f"] * j / FS)
                                                           + math.sin(2 * math.pi * c["f2"] * j / FS))
    elif c["kind"] == "sweep":
        A, f0, f1 = amp(c["dbfs"]), c["f0"], c["f1"]
        T = m / FS
        k_ = math.log(f1 / f0)
        for j in range(m):
            t = j / FS
            phase = 2 * math.pi * f0 * T / k_ * (math.exp(t / T * k_) - 1.0)
            x[s0 + j] = A * _ramp(j, m, CONTENT_RAMP) * math.sin(phase)
    return x


def sweep_freq(j: int) -> float:
    """Instantaneous frequency of the sweep at content sample j."""
    c = CONTENT[0]
    m = CONTENT_SPAN[1] - CONTENT_SPAN[0]
    return c["f0"] * math.exp(j / m * math.log(c["f1"] / c["f0"]))


def ideal(seconds: int) -> list[int]:
    out: list[int] = []
    for n in range(seconds):
        out.extend(max(-32768, min(32767, round(v))) for v in second_frame(n))
    return out


def build(outdir: Path, seconds: int) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    lin = ideal(seconds)
    files: dict[str, dict] = {}

    def save(name: str, data: bytes) -> None:
        (outdir / name).write_bytes(data)
        files[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    save("ideal_s16le.raw", array("h", lin).tobytes())
    for law in ("mulaw", "alaw"):
        codes = g711.encode(lin, law)
        pcm = g711.decode(codes, law)
        save(f"ref_{law}.raw", codes)
        save(f"ref_{law}_pcm_s16le.raw", array("h", pcm).tobytes())
        err = sum((a - b) ** 2 for a, b in zip(lin, pcm))
        sig = sum(a * a for a in lin)
        files[f"ref_{law}.raw"]["g711_quantisation_snr_db"] = round(10 * math.log10(sig / err), 2)
    meta = {"sample_rate": FS, "seconds": seconds, "samples": len(lin), "layout": {
        "click": CLICK, "counter": COUNTER, "bit_len": BIT_LEN, "bits": BITS, "bit_freqs": F_BIT,
        "content_span": CONTENT_SPAN, "content_ramp": CONTENT_RAMP}, "content_cycle": CONTENT, "files": files,
        "generator": "validation/tests/audio/refgen.py (Python standard library; G.711 per ITU-T G.191 g711.c)"}
    (outdir / "reference.json").write_text(json.dumps(meta, indent=1), "utf-8")
    return meta


def build_l16(outdir: Path, seconds: int) -> dict:
    """16 kHz linear PCM: the ideal programme rounded to 16 bits IS the ground truth (L16 is lossless).
    Wire form: big-endian (network order, RFC 3551 L16)."""
    set_rate(16000)
    try:
        outdir.mkdir(parents=True, exist_ok=True)
        lin = ideal(seconds)
        a = array("h", lin)
        le = a.tobytes()
        a.byteswap()
        be = a.tobytes()
        (outdir / "ref16_s16le.raw").write_bytes(le)
        (outdir / "ref16_l16_be.raw").write_bytes(be)
        meta = {"sample_rate": 16000, "seconds": seconds, "samples": len(lin), "layout": {
            "click": CLICK, "counter": COUNTER, "bit_len": BIT_LEN, "bits": BITS, "bit_freqs": F_BIT,
            "content_span": CONTENT_SPAN, "content_ramp": CONTENT_RAMP}, "content_cycle": CONTENT,
            "files": {"ref16_s16le.raw": {"bytes": len(le), "sha256": hashlib.sha256(le).hexdigest()},
                      "ref16_l16_be.raw": {"bytes": len(be), "sha256": hashlib.sha256(be).hexdigest()}},
            "generator": "validation/tests/audio/refgen.py build_l16 (Python standard library)"}
        (outdir / "reference16.json").write_text(json.dumps(meta, indent=1), "utf-8")
        return meta
    finally:
        set_rate(8000)


def load_l16(outdir: Path) -> array:
    a = array("h")
    a.frombytes((outdir / "ref16_s16le.raw").read_bytes())
    return a


def load_pcm(outdir: Path, law: str = "mulaw") -> array:
    a = array("h")
    a.frombytes((outdir / f"ref_{law}_pcm_s16le.raw").read_bytes())
    return a


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Generate the TC-AUD reference sound")
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--seconds", type=int, default=400)
    a = ap.parse_args()
    print(json.dumps(build(a.outdir, a.seconds)["files"], indent=1))
