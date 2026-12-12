"""Minimal MPEG-TS demuxer, Python standard library only (no FFmpeg).

Used by the video validation (TC-VID) for two things that must not depend on FFmpeg:
* splitting the reference stream into per-picture chunks for the paced test camera;
* extracting, from a stored file, every video PES (= one coded picture, as FFmpeg's MPEG-TS muxer writes
  one access unit per PES) with its PTS and the SHA-256 of its elementary-stream bytes, so that the coded
  pictures Sentinel stored can be compared byte for byte with the coded pictures that were sent.

Scope: ISO/IEC 13818-1 transport streams with one program and one video stream, as FFmpeg writes them. It is
not a general demuxer; it raises on what it does not understand rather than guessing.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

TS = 188
VIDEO_STREAM_TYPES = {0x1B: "h264", 0x24: "hevc"}


@dataclass
class Pes:
    index: int                 # order in the file
    first_packet: int          # index of the TS packet holding the PES start
    pts: int | None
    dts: int | None
    random_access: bool        # adaptation-field random_access_indicator on the first packet
    es: bytearray = field(default_factory=bytearray)
    packets: int = 0

    @property
    def sha256(self) -> str:
        return hashlib.sha256(bytes(self.es)).hexdigest()


@dataclass
class TsInfo:
    pmt_pid: int | None
    video_pid: int | None
    codec: str | None
    pes: list[Pes]
    packet_pids: list[int]
    cc_errors: int


def _pts(b: bytes) -> int:
    return (((b[0] >> 1) & 0x07) << 30) | (b[1] << 22) | ((b[2] >> 1) << 15) | (b[3] << 7) | (b[4] >> 1)


def parse(data: bytes) -> TsInfo:
    if len(data) % TS:
        # A file cut mid-packet (a killed writer) keeps its whole packets only.
        data = data[: len(data) - len(data) % TS]
    pmt_pid = video_pid = None
    codec = None
    pes: list[Pes] = []
    cur: Pes | None = None
    pids: list[int] = []
    last_cc: dict[int, int] = {}
    cc_errors = 0
    n = len(data) // TS
    for i in range(n):
        p = data[i * TS:(i + 1) * TS]
        if p[0] != 0x47:
            raise ValueError(f"lost TS sync at packet {i}")
        pusi = bool(p[1] & 0x40)
        pid = ((p[1] & 0x1F) << 8) | p[2]
        afc = (p[3] >> 4) & 0x3
        cc = p[3] & 0x0F
        pids.append(pid)
        off = 4
        rai = False
        if afc & 0x2:
            alen = p[4]
            if alen > 0:
                rai = bool(p[5] & 0x40)
            off = 5 + alen
        if not (afc & 0x1):
            continue                                   # adaptation only, no payload
        if pid in last_cc and pid == video_pid and (last_cc[pid] + 1) & 0xF != cc:
            cc_errors += 1
        last_cc[pid] = cc
        payload = p[off:]
        if pid == 0 and pusi:                          # PAT
            sec = payload[1 + payload[0]:]
            slen = ((sec[1] & 0x0F) << 8) | sec[2]
            body = sec[8:3 + slen - 4]
            for j in range(0, len(body), 4):
                prog = (body[j] << 8) | body[j + 1]
                if prog != 0:
                    pmt_pid = ((body[j + 2] & 0x1F) << 8) | body[j + 3]
            continue
        if pid == pmt_pid and pusi:                    # PMT
            sec = payload[1 + payload[0]:]
            slen = ((sec[1] & 0x0F) << 8) | sec[2]
            pinfo = ((sec[10] & 0x0F) << 8) | sec[11]
            j = 12 + pinfo
            end = 3 + slen - 4
            while j < end:
                st, epid = sec[j], ((sec[j + 1] & 0x1F) << 8) | sec[j + 2]
                eslen = ((sec[j + 3] & 0x0F) << 8) | sec[j + 4]
                if st in VIDEO_STREAM_TYPES and video_pid is None:
                    video_pid, codec = epid, VIDEO_STREAM_TYPES[st]
                j += 5 + eslen
            continue
        if pid != video_pid:
            continue
        if pusi:
            if payload[:3] != b"\x00\x00\x01":
                raise ValueError(f"PES start code missing at packet {i}")
            flags = payload[7]
            hlen = payload[8]
            pts = dts = None
            if flags & 0x80:
                pts = _pts(payload[9:14])
            if flags & 0x40:
                dts = _pts(payload[14:19])
            cur = Pes(index=len(pes), first_packet=i, pts=pts, dts=dts, random_access=rai)
            pes.append(cur)
            cur.es += payload[9 + hlen:]
            cur.packets += 1
        elif cur is not None:
            cur.es += payload
            cur.packets += 1
        # payload before the first PES start of the file (a cut mid-picture) is ignored
    return TsInfo(pmt_pid, video_pid, codec, pes, pids, cc_errors)


def parse_file(path: Path) -> TsInfo:
    return parse(Path(path).read_bytes())


def h264_nal_types(es: bytes) -> list[int]:
    """NAL unit types in an Annex B elementary-stream chunk."""
    out = []
    i = 0
    n = len(es)
    while True:
        j = es.find(b"\x00\x00\x01", i)
        if j < 0 or j + 3 >= n:
            break
        out.append(es[j + 3] & 0x1F)
        i = j + 3
    return out


def picture_chunks(data: bytes, info: TsInfo) -> list[tuple[int, int]]:
    """Byte ranges [start, end) of the stream, one per video PES, such that chunk k starts with the PSI
    packets (PAT/PMT) written immediately before picture k's PES and ends where chunk k+1 starts. Chunk 0
    also carries everything before it. Concatenating all chunks gives the whole stream."""
    starts = []
    for k, pe in enumerate(info.pes):
        p = pe.first_packet
        while p > 0 and info.packet_pids[p - 1] != info.video_pid and k > 0:
            p -= 1
            if p <= info.pes[k - 1].first_packet:
                p += 1
                break
        starts.append(0 if k == 0 else p * TS)
    total = (len(data) // TS) * TS
    return [(s, starts[k + 1] if k + 1 < len(starts) else total) for k, s in enumerate(starts)]
