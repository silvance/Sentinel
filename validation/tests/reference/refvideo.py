"""H.264 helpers shared by the reference kit (Python standard library only).

* splitting an Annex-B byte stream into NAL units and pictures (access units);
* the picture counter: one small SEI NAL unit (user data unregistered, ITU-T H.264 annex D.1.6) that the
  reference camera puts before the coded slice of every picture it sends. It carries the picture's number
  since the reference camera started, so every coded picture on the wire is different from every other and
  can be recognised in a recording from its own bytes, without relying on time stamps or on order. Decoders
  ignore it. It is ASCII only, so it never needs emulation-prevention bytes;
* a canonical hash of a coded picture (each NAL unit preceded by its length), which does not depend on how
  the NAL units were delimited (start codes of 3 or 4 bytes, RTP packets, PES);
* reading the picture size and profile from a sequence parameter set, for the format probe;
* loading a reference data set written by ``make_reference.py``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

NAL_SLICE, NAL_IDR, NAL_SEI, NAL_SPS, NAL_PPS, NAL_AUD = 1, 5, 6, 7, 8, 9
COUNTER_UUID = b"SentinelRefCam-1"            # 16 bytes, no zero byte
_COUNTER_TEXT = 18                            # b"n=" + 16 hex digits
COUNTER_NAL_LEN = 1 + 1 + 1 + 16 + _COUNTER_TEXT + 1


def nal_units(stream: bytes) -> list[bytes]:
    """The NAL units of an Annex-B byte stream, without start codes."""
    starts = []
    i = stream.find(b"\x00\x00\x01")
    while i >= 0:
        starts.append(i + 3)
        i = stream.find(b"\x00\x00\x01", i + 3)
    out = []
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else len(stream)
        nal = stream[s:e].rstrip(b"\x00")      # a NAL unit never ends in a zero byte; zeros belong to what follows
        if nal:
            out.append(bytes(nal))
    return out


def nal_type(nal: bytes) -> int:
    return nal[0] & 0x1F


def is_vcl(nal: bytes) -> bool:
    return nal_type(nal) in (NAL_SLICE, NAL_IDR)


def starts_picture(nal: bytes) -> bool:
    """A coded slice whose first_mb_in_slice is 0 (its first bit, ue(v) = 0, is a one)."""
    return is_vcl(nal) and len(nal) > 1 and bool(nal[1] & 0x80)


def access_units(nals: list[bytes], keep_aud: bool = False) -> list[list[bytes]]:
    """Pictures as lists of NAL units. Parameter sets and SEI before a picture's first slice belong to it."""
    out: list[list[bytes]] = []
    pending: list[bytes] = []
    for nal in nals:
        t = nal_type(nal)
        if t == NAL_AUD and not keep_aud:
            continue
        if is_vcl(nal):
            if starts_picture(nal) or not out:
                out.append(pending + [nal])
                pending = []
            else:
                out[-1].append(nal)             # a further slice of the same picture
        else:
            pending.append(nal)
    if pending and out:
        out[-1].extend(pending)                 # trailing non-picture units (end of stream)
    return out


def au_sha256(nals: list[bytes]) -> str:
    h = hashlib.sha256()
    for nal in nals:
        h.update(len(nal).to_bytes(4, "big"))
        h.update(nal)
    return h.hexdigest()


def is_key(nals: list[bytes]) -> bool:
    return any(nal_type(n) == NAL_IDR for n in nals)


def counter_nal(n: int) -> bytes:
    payload = COUNTER_UUID + b"n=%016x" % n
    return bytes([NAL_SEI, 5, len(payload)]) + payload + b"\x80"


def read_counter(nal: bytes) -> int | None:
    if len(nal) != COUNTER_NAL_LEN or nal[0] != NAL_SEI or nal[1] != 5 or nal[3:19] != COUNTER_UUID:
        return None
    try:
        return int(nal[21:37], 16)
    except ValueError:
        return None


def with_counter(nals: list[bytes], n: int) -> list[bytes]:
    """The picture as the reference camera sends it: the counter before its first coded slice."""
    for i, nal in enumerate(nals):
        if is_vcl(nal):
            return nals[:i] + [counter_nal(n)] + nals[i:]
    return nals + [counter_nal(n)]


def split_counter(nals: list[bytes]) -> tuple[int | None, list[bytes]]:
    """(the counter or None, the picture without its counter)."""
    n, rest = None, []
    for nal in nals:
        c = read_counter(nal) if nal_type(nal) == NAL_SEI else None
        if c is not None and n is None:
            n = c
        else:
            rest.append(nal)
    return n, rest


# ------------------------------------------------------------------ sequence parameter set
class _Bits:
    def __init__(self, data: bytes) -> None:
        self.d, self.p = data, 0

    def u(self, n: int) -> int:
        v = 0
        for _ in range(n):
            v = (v << 1) | ((self.d[self.p >> 3] >> (7 - (self.p & 7))) & 1)
            self.p += 1
        return v

    def ue(self) -> int:
        z = 0
        while self.u(1) == 0:
            z += 1
            if z > 32:
                raise ValueError("bad exp-Golomb code")
        return (1 << z) - 1 + (self.u(z) if z else 0)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def _rbsp(nal: bytes) -> bytes:
    out, zeros = bytearray(), 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def sps_info(sps: bytes) -> dict:
    """profile_idc, constraint flags, level_idc, width, height and the stated picture rate (if any)."""
    b = _Bits(_rbsp(sps[1:]) + b"\x00" * 8)
    profile, constraints, level = b.u(8), b.u(8), b.u(8)
    b.ue()
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = b.ue()
        if chroma == 3:
            b.u(1)
        b.ue()
        b.ue()
        b.u(1)
        if b.u(1):
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    last, nxt = 8, 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + b.se()) % 256
                        last = nxt or last
    b.ue()
    poc = b.ue()
    if poc == 0:
        b.ue()
    elif poc == 1:
        b.u(1)
        b.se()
        b.se()
        for _ in range(b.ue()):
            b.se()
    refs = b.ue()
    b.u(1)
    mbw, mbh = b.ue() + 1, b.ue() + 1
    frame_mbs_only = b.u(1)
    if not frame_mbs_only:
        b.u(1)
    b.u(1)
    cl = cr = ct = cb = 0
    if b.u(1):
        cl, cr, ct, cb = b.ue(), b.ue(), b.ue(), b.ue()
    sub_w, sub_h = (2, 2) if chroma == 1 else (2, 1) if chroma == 2 else (1, 1)
    if chroma == 0:
        sub_w = sub_h = 1
    width = mbw * 16 - sub_w * (cl + cr)
    height = (2 - frame_mbs_only) * mbh * 16 - sub_h * (2 - frame_mbs_only) * (ct + cb)
    info = {"profile_idc": profile, "constraint_flags": f"{constraints:02x}", "level_idc": level,
            "width": width, "height": height, "ref_frames": refs, "frame_mbs_only": bool(frame_mbs_only)}
    try:
        if b.u(1):                                   # vui_parameters_present_flag
            if b.u(1) and b.u(8) == 255:
                b.u(32)
            if b.u(1):
                b.u(1)
            if b.u(1):
                b.u(4)
                if b.u(1):
                    b.u(24)
            if b.u(1):
                b.ue()
                b.ue()
            if b.u(1):
                units, scale = b.u(32), b.u(32)
                if units:
                    info["stated_pictures_per_second"] = scale / (2 * units)
    except (IndexError, ValueError):
        pass
    return info


# ------------------------------------------------------------------ the data set
@dataclass
class Reference:
    folder: Path
    truth: dict
    pictures: list[list[bytes]]          # NAL units of each picture of the loop, in order
    sps: bytes
    pps: bytes

    @property
    def fps(self) -> int:
        return int(self.truth["pictures_per_second"])

    @property
    def loop(self) -> int:
        return len(self.pictures)


def load_reference(folder: str | Path, verify: bool = True) -> Reference:
    folder = Path(folder)
    truth = json.loads((folder / "truth.json").read_text("utf-8"))
    data = (folder / truth["video_file"]).read_bytes()
    if verify and hashlib.sha256(data).hexdigest() != truth["video_sha256"]:
        raise ValueError(f"{truth['video_file']} is not the file truth.json describes (SHA-256 differs)")
    pictures = access_units(nal_units(data))
    if len(pictures) != len(truth["pictures"]):
        raise ValueError("the video file does not hold the pictures truth.json lists")
    if verify:
        for k, (au, t) in enumerate(zip(pictures, truth["pictures"])):
            if au_sha256(au) != t["sha256"]:
                raise ValueError(f"picture {k} is not the picture truth.json describes")
    sps = next(n for au in pictures for n in au if nal_type(n) == NAL_SPS)
    pps = next(n for au in pictures for n in au if nal_type(n) == NAL_PPS)
    return Reference(folder, truth, pictures, sps, pps)
