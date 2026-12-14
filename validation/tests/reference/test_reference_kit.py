"""Tests of the reference kit itself (no FFmpeg, no camera).

    python -m pytest validation/tests/reference/test_reference_kit.py -q -p no:cacheprovider

The kit is the yardstick for the real-camera campaign, so its own parts are tested here against things that do
not depend on it: the sound against Sentinel's test signal, the readers against bytes built by hand, and the
reference camera against a small RTSP client that puts the packets back together.
"""

from __future__ import annotations

import json
import os
import random
import struct
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2] / "src"))

import format_probe  # noqa: E402
import refcam  # noqa: E402
import refcheck  # noqa: E402
import refmka  # noqa: E402
import refsignal  # noqa: E402
import refvideo  # noqa: E402


# ------------------------------------------------------------------ sound
def test_the_sound_is_sentinels_test_signal_byte_for_byte() -> None:
    testsignal = pytest.importorskip("sentinel.media.testsignal_pcm")
    want = testsignal.generate(25)
    sig = refsignal.Signal()
    assert sig.read(0, len(want)) == want
    rng = random.Random(1)
    for _ in range(200):
        off = rng.randrange(0, len(want) - 5000)
        n = rng.randrange(1, 5000)
        assert sig.read(off, n) == want[off:off + n]
    assert b"".join(sig.packet(m) for m in range(100)) == want[:100 * refsignal.PACKET_BYTES]


def test_sound_far_into_a_long_run_is_placed_by_its_marker() -> None:
    sig = refsignal.Signal()
    off = 72 * 3600 * refsignal.BYTES_PER_SECOND + 12346            # three days in, mid-second
    piece = sig.read(off, 3 * refsignal.BYTES_PER_SECOND)
    assert refsignal.locate(piece) == off
    assert refsignal.locate(piece[:1000]) is None                    # no marker in it


# ------------------------------------------------------------------ pictures
def _nal(kind: int, body: bytes) -> bytes:
    return bytes([0x60 | kind if kind in (5, 7, 8) else kind]) + body


def _fake_pictures(n: int, gop: int = 5) -> tuple[list[list[bytes]], bytes, bytes]:
    rng = random.Random(7)
    sps, pps = _nal(7, b"\x42\xc0\x1e" + b"\xaa" * 9), _nal(8, b"\xce\x3c\x80")
    pics = []
    for k in range(n):
        size = 6000 if k % gop == 0 else rng.randrange(40, 3200)
        body = b"\x88" + bytes(rng.randrange(1, 255) for _ in range(size))     # first bit set: first_mb_in_slice 0
        pics.append(([sps, pps] if k % gop == 0 else []) + [_nal(5 if k % gop == 0 else 1, body)])
    return pics, sps, pps


def test_annex_b_splitting_and_the_canonical_hash() -> None:
    pics, _, _ = _fake_pictures(7)
    three = b"".join(b"\x00\x00\x01" + x for au in pics for x in au)
    four = b"".join(b"\x00\x00\x00\x01" + x for au in pics for x in au)
    aud = b"".join(b"\x00\x00\x00\x01\x09\xf0" + b"".join(b"\x00\x00\x01" + x for x in au) for au in pics)
    for stream in (three, four, aud):
        got = refvideo.access_units(refvideo.nal_units(stream))
        assert got == pics
    assert refvideo.au_sha256(pics[0]) != refvideo.au_sha256(pics[1])


def test_the_counter_goes_in_and_comes_out_unchanged() -> None:
    pics, _, _ = _fake_pictures(3)
    for n in (0, 1, 123456789, 2**40 + 5):
        sent = refvideo.with_counter(pics[0], n)
        assert len(sent) == len(pics[0]) + 1 and refvideo.is_vcl(sent[-1])
        assert b"\x00\x00" not in refvideo.counter_nal(n)             # never needs emulation prevention
        assert refvideo.split_counter(sent) == (n, pics[0])
    assert refvideo.split_counter(pics[1]) == (None, pics[1])


# ------------------------------------------------------------------ Matroska reader
def _el(eid: int, body: bytes, unknown: bool = False) -> bytes:
    idb = eid.to_bytes((eid.bit_length() + 7) // 8, "big")
    size = b"\x01\xff\xff\xff\xff\xff\xff\xff" if unknown else (0x100000000000000 | len(body)).to_bytes(8, "big")
    return idb + size + body


def _mka(blocks: list[tuple[int, bytes]], unknown: bool = False) -> bytes:
    audio = _el(0xB5, struct.pack(">d", 16000.0)) + _el(0x9F, b"\x01") + _el(0x6264, b"\x10")
    tracks = _el(0x1654AE6B, _el(0xAE, _el(0x86, b"A_PCM/INT/BIG") + _el(0xE1, audio)))
    info = _el(0x1549A966, _el(0x2AD7B1, (1_000_000).to_bytes(3, "big")))
    clusters = b""
    for i in range(0, len(blocks), 3):
        base = blocks[i][0]
        body = _el(0xE7, base.to_bytes(4, "big"))
        for ts, data in blocks[i:i + 3]:
            body += _el(0xA3, b"\x81" + struct.pack(">h", ts - base) + b"\x80" + data)
        clusters += _el(0x1F43B675, body, unknown)
    return _el(0x1A45DFA3, b"") + _el(0x18538067, info + tracks + clusters, unknown)


@pytest.mark.parametrize("unknown", [False, True])
def test_the_matroska_reader_returns_the_blocks(unknown: bool) -> None:
    sig = refsignal.Signal()
    blocks = [(20 * m, sig.packet(m)) for m in range(10)]
    s = refmka.read(_mka(blocks, unknown))
    assert (s.codec_id, s.sample_rate, s.channels, s.bit_depth) == ("A_PCM/INT/BIG", 16000.0, 1, 16)
    assert s.blocks == blocks and not s.truncated
    cut = refmka.read(_mka(blocks, unknown)[:-100])
    assert cut.truncated and cut.blocks == blocks[:-1]


# ------------------------------------------------------------------ ranges
def test_range_arithmetic() -> None:
    assert refcheck.minus([[0, 9]], [[3, 4], [8, 20]]) == [[0, 2], [5, 7]]
    assert refcheck.minus([[0, 9]], []) == [[0, 9]]
    assert refcheck.minus([[5, 6]], [[0, 9]]) == []
    assert refcheck.count_in([[0, 9], [20, 29]], 5, 24) == 10
    assert refcheck.clip([[0, 9], [20, 29]], 5, 24) == [[5, 9], [20, 24]]


# ------------------------------------------------------------------ the reference camera, end to end
class _Client(format_probe.Rtsp):
    """Plays the stream and puts pictures (lists of NAL units) and sound packets back together (RFC 6184)."""

    def play(self, seconds: float) -> tuple[list[tuple[int, list[bytes]]], list[tuple[int, bytes]], list[int]]:
        assert self.request("DESCRIBE", self.url)["code"] == 200
        for track, ch in ((0, "0-1"), (1, "2-3")):
            r = self.request("SETUP", f"{self.url}/trackID={track}", {"Transport": f"RTP/AVP/TCP;interleaved={ch}"})
            assert r["code"] == 200, r
        assert self.request("PLAY", self.url)["code"] == 200
        pictures: list[tuple[int, list[bytes]]] = []
        sound, rtcp_kinds = [], []
        part = b""
        for _, ch, pkt in self.packets(seconds):
            if ch in (1, 3):
                rtcp_kinds.append(pkt[1])
                continue
            marker, ts, payload = bool(pkt[1] & 0x80), struct.unpack(">I", pkt[4:8])[0], pkt[12:]
            if ch == 2:
                sound.append((ts, payload))
                continue
            if not pictures or pictures[-1][0] != ts:
                pictures.append((ts, []))
            kind = payload[0] & 0x1F
            if kind == 28:
                if payload[1] & 0x80:
                    part = bytes([(payload[0] & 0xE0) | (payload[1] & 0x1F)])
                part += payload[2:]
                assert len(payload) <= 1400
                if payload[1] & 0x40:
                    pictures[-1][1].append(part)
                    assert marker == refvideo.is_vcl(part)
            else:
                pictures[-1][1].append(payload)
        return pictures, sound, rtcp_kinds


def _camera(tmp_path: Path, **kw: object) -> refcam.RefCam:
    pics, sps, pps = _fake_pictures(30, gop=5)
    truth = {"pictures_per_second": 30, "video_sha256": "0" * 64, "width": 64, "height": 64,
             "pictures": [{"k": k, "key": refvideo.is_key(au), "sha256": refvideo.au_sha256(au)}
                          for k, au in enumerate(pics)]}
    ref = refvideo.Reference(tmp_path, truth, pics, sps, pps)
    return refcam.RefCam(ref, tmp_path / "sent.jsonl", port=0, **kw)  # type: ignore[arg-type]


def _log(tmp_path: Path) -> list[dict]:
    return [json.loads(x) for x in (tmp_path / "sent.jsonl").read_text("utf-8").splitlines()]


def test_what_a_viewer_receives_is_what_the_log_says_was_sent(tmp_path: Path) -> None:
    cam = _camera(tmp_path).start()
    try:
        time.sleep(0.4)
        c = _Client(cam.url, "sentinel", "")
        pictures, sound, rtcp_kinds = c.play(2.5)
        c.sock.close()
        time.sleep(0.3)
    finally:
        cam.stop()
    ref, sig = cam.ref, refsignal.Signal()
    numbers = []
    for (ts, nals), (ts_next, _) in zip(pictures, pictures[1:]):      # the last one may be cut off
        n, rest = refvideo.split_counter(nals)
        assert n is not None and rest == ref.pictures[n % ref.loop]
        numbers.append((n, ts, ts_next))
    assert refvideo.is_key(pictures[0][1]), "a viewer starts at a key picture"
    assert all(b[0] == a[0] + 1 for a, b in zip(numbers, numbers[1:]))
    assert all((nxt - ts) & 0xFFFFFFFF == 3000 for _, ts, nxt in numbers)
    assert len(numbers) >= 60
    close = next(r for r in _log(tmp_path) if r["e"] == "close")
    m0 = close["sound_ranges"][0][0]
    for i, (ts, payload) in enumerate(sound):
        assert payload == sig.packet(m0 + i), f"sound packet {i}"
        assert (ts - sound[0][0]) & 0xFFFFFFFF == 320 * i
    assert close["picture_ranges"][0][0] == numbers[0][0]
    assert close["picture_ranges"][0][1] >= numbers[-1][0]
    assert 200 in rtcp_kinds and close["sound_packets"] >= len(sound)


def test_login_udp_and_unknown_methods_are_answered_as_the_firmware_does(tmp_path: Path) -> None:
    cam = _camera(tmp_path, user="sentinel", password="correct horse").start()
    try:
        wrong = format_probe.Rtsp(cam.url, "sentinel", "not it")
        assert wrong.request("OPTIONS", wrong.url)["code"] == 200           # OPTIONS needs no login
        r = wrong.request("DESCRIBE", wrong.url)
        assert r["code"] == 401 and "Digest realm=" in r["headers"]["www-authenticate"]
        wrong.sock.close()
        good = format_probe.Rtsp(cam.url, "sentinel", "correct horse")
        r = good.request("DESCRIBE", good.url)
        assert r["code"] == 200 and "a=rtpmap:97 L16/16000/1" in r["body"] and "a=framerate:30" in r["body"]
        assert good.request("SETUP", good.url + "/trackID=0", {"Transport": "RTP/AVP;unicast;client_port=5000-5001"})["code"] == 461
        assert good.request("SETUP", good.url + "/trackID=7", {"Transport": "RTP/AVP/TCP;interleaved=0-1"})["code"] == 404
        r = good.request("RECORD", good.url)
        assert r["code"] == 501 and "DESCRIBE" in r["headers"]["allow"]
        assert good.request("PLAY", good.url)["code"] == 454               # no session yet
        r = good.request("DESCRIBE", "rtsp://127.0.0.1/other")
        assert r["code"] == 404
        good.sock.close()
    finally:
        cam.stop()
    text = (tmp_path / "sent.jsonl").read_text("utf-8")
    assert "correct horse" not in text and "not it" not in text


def test_faults_are_in_the_log_and_in_what_is_sent(tmp_path: Path) -> None:
    cam = _camera(tmp_path)
    cam.script = [(1.0, "freeze 0.5"), (2.0, "audio-drop 0.2")]
    cam.start()
    try:
        c = _Client(cam.url, "sentinel", "")
        c.play(3.0)
        c.sock.close()
        time.sleep(0.3)
    finally:
        cam.stop()
    recs = _log(tmp_path)
    close = next(r for r in recs if r["e"] == "close")
    assert len(close["picture_ranges"]) == 2 and len(close["sound_ranges"]) == 2
    (a0, a1), (b0, _) = close["picture_ranges"]
    assert 14 <= b0 - a1 - 1 <= 21 and b0 % 5 == 0                      # 0.5 s of pictures, resumed at a key picture
    (s0, s1), (t0, _) = close["sound_ranges"]
    assert 9 <= t0 - s1 - 1 <= 13                                         # 0.2 s of sound packets (10), late by a loop at most
    kinds = [(r["e"], r.get("kind")) for r in recs if r["e"].startswith("fault")]
    assert ("fault", "freeze") in kinds and ("fault_end", "freeze") in kinds and ("fault", "audio-drop") in kinds
    assert os.path.getsize(tmp_path / "sent.jsonl") > 0


# ------------------------------------------------------------------ the checker's sound time-stamp rule (REF-S4)
def test_sound_time_stamps_are_judged_by_place(tmp_path: Path) -> None:
    sig = refsignal.Signal()

    def check(blocks: list[tuple[int, int]]) -> refcheck.SoundCheck:
        """``blocks``: (packet number, time stamp in ms)."""
        path = tmp_path / f"s{len(list(tmp_path.iterdir()))}.mka"
        path.write_bytes(_mka([(ts, sig.packet(m)) for m, ts in blocks]))
        sc = refcheck.SoundCheck()
        sc.new_run()
        sc.file(path, path.name)
        return sc

    # After sound was left out the checker finds its place again by the next second's marker, so the parts are
    # a few seconds long, as in a recording.
    whole = check([(m, 20 * m) for m in range(120)])
    assert (whole.ts_off, whole.left_out_places) == (0, 0) and whole.different_bytes == whole.unplaced_bytes == 0
    # Five packets left out, and the time stamps step by those 100 ms: the excepted place, and exact.
    left = check([(m, 20 * m) for m in range(60)] + [(m, 20 * m) for m in range(65, 200)])
    assert (left.ts_off, left.left_out_places, left.left_out_exact) == (0, 1, 1)
    assert left.unplaced_bytes == 0
    # The same place with time stamps that run on as if nothing were missing: excepted, but reported as not exact.
    closed = check([(m, 20 * m) for m in range(60)] + [(m, 20 * (m - 5)) for m in range(65, 200)])
    assert (closed.ts_off, closed.left_out_places, closed.left_out_exact) == (0, 1, 0)
    # A step in the time stamps where no sound is missing is off, however many places were left out elsewhere.
    off = check([(m, 20 * m) for m in range(60)] + [(m, 20 * m + 7) for m in range(60, 90)]
                + [(m, 20 * m + 7) for m in range(95, 230)])
    assert (off.ts_off, off.left_out_places, off.left_out_exact) == (1, 1, 1) and off.ts_worst == 7.0
