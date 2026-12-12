"""The camera's own sound kept unchanged as evidence (native sound, 2026-12-11), checked against ground truth, not against FFmpeg.

The camera is ``sentinel.sim.rtsp_camera.RtspG711Camera``: RTSP with RTP over the RTSP connection, as the real
camera, sending H.264 pictures and G.711 sound whose every byte was generated in Python (``sentinel.sim.g711``:
a sweep with a marker at the start of every second). The camera remembers which sound packets it sent on each
connection. The real recorder records it; the native sound files are read with Sentinel's own Matroska reader
(``sentinel.media.mka``), and the sound bytes of each run's files, end to end, are compared with the bytes the
camera sent on that run's connection.

What has to hold:
* every recorded byte is a byte the camera sent, in the order sent, none changed, none twice;
* the only bytes missing are ones the camera did not send (a pause; the camera switched off) or ones in flight
  when the recording stopped (measured and printed: the start and the stop);
* where sound is missing, the files' time stamps show it.
The existing AAC listening copy is measured against the same ground truth (printed; nothing is asserted about
it beyond that it is there).

Run with ``-s`` to see the measurements.
"""

from __future__ import annotations

import math
import struct
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from conftest import requires_ffmpeg
from harness import Harness, wait_for
from sentinel.hashing import sha256_file
from sentinel.ledgerchain import verify_ledger
from sentinel.media import mka
from sentinel.platform import get_platform
from sentinel.sim import g711
from sentinel.sim.rtsp_camera import AUDIO_PACKET, RtspG711Camera

pytestmark = [pytest.mark.integration, requires_ffmpeg]

CAMERA = {"include_audio": True, "input_format": None}
RATE = g711.RATE


def _audio_rows(h: Harness) -> list[dict[str, Any]]:
    return h.q("SELECT a.*, r.rowid AS run_order FROM audio_files a JOIN recording_runs r ON r.run_id=a.run_id "
               "ORDER BY r.rowid, a.seq")


def _by_run(h: Harness) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for r in _audio_rows(h):
        out.setdefault(r["run_id"], []).append(r)
    return out


def _match(cam: RtspG711Camera, payload: bytes) -> tuple[int, int, int]:
    """Which connection and which sent packet the recorded sound starts at, proven byte for byte: returns
    (connection index, index of the first packet, number of packets). Fails unless ``payload`` is exactly the
    camera's sound packets sent on that connection from that packet on, in order (whole packets)."""
    assert payload and len(payload) % AUDIO_PACKET == 0, f"recorded sound is not whole packets: {len(payload)} bytes"
    start = g711.locate(payload)
    assert start is not None, "no second marker in the recorded sound"
    n = len(payload) // AUDIO_PACKET
    for ci, conn in enumerate(cam.connections):
        if start not in conn.sent:
            continue
        j = conn.sent.index(start)
        sent = b"".join(cam.sound[o:o + AUDIO_PACKET] for o in conn.sent[j:j + n])
        assert sent == payload, "the recorded sound differs from what the camera sent"
        return ci, j, n
    raise AssertionError(f"the recorded sound (from byte {start}) was not sent on any connection")


def _check_run(h: Harness, cam: RtspG711Camera, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One run's native sound files against what the camera sent; their seal; their continuity."""
    plat = get_platform()
    infos = []
    for r in rows:
        p = h.cfg.spool_path / r["rel_path"]
        sha, size = sha256_file(p)
        assert (sha, size) == (r["sha256"], r["size_bytes"]), r["rel_path"]
        assert plat.is_read_only(p), f"{r['rel_path']} is not read-only"
        info = mka.read_file(p)
        assert info.codec == r["codec"] and int(info.sample_rate or 0) == r["sample_rate"] == RATE
        assert len(info.payload) == r["payload_bytes"] and len(info.blocks) == r["block_count"]
        infos.append(info)
    payload = b"".join(i.payload for i in infos)
    ci, j, n = _match(cam, payload)
    # The time stamps: one block per packet; each block's time stamp is its packet's place in the camera's sound
    # (RTP time), relative to the run's first; a step in them is exactly the sound the camera did not send.
    blocks = [b for i in infos for b in i.blocks]
    sent = cam.connections[ci].sent[j:j + n]
    assert len(blocks) == len(sent)
    for b, off in zip(blocks, sent):
        assert len(b.data) == AUDIO_PACKET
        expect_ms = (off - sent[0]) * 1000.0 / RATE + blocks[0].ts_ms
        assert abs(b.ts_ms - expect_ms) <= 1.0, f"block at {b.ts_ms} ms, camera time says {expect_ms:.1f} ms"
    return {"connection": ci, "first_packet": j, "packets": n, "sent_on_connection": len(cam.connections[ci].sent),
            "first_byte": sent[0], "end_byte": sent[-1] + AUDIO_PACKET, "files": len(rows)}


def _decode_aac(ffmpeg: str, files: list[Path]) -> list[int]:
    cp = subprocess.run([ffmpeg, "-v", "error", "-i", "concat:" + "|".join(str(f) for f in files), "-map", "0:a:0",
                         "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-"], capture_output=True, timeout=120)
    return list(struct.unpack(f"<{len(cp.stdout) // 2}h", cp.stdout))


def _aac_against_ground_truth(h: Harness, cam: RtspG711Camera, run_id: str, first_byte: int, law: str,
                              seconds: float) -> dict[str, float]:
    """The AAC copy in the video files of one run, decoded, against the G.711 the camera sent (decoded by the
    G.711 rules): the offset that lines them up best and the signal-to-noise ratio there."""
    segs = [h.cfg.spool_path / s["rel_path"] for s in h.q("SELECT rel_path FROM segments WHERE run_id=? ORDER BY seq",
                                                           (run_id,))]
    aac = _decode_aac(h.cfg.tools.ffmpeg, segs)
    dec = g711.mulaw_to_linear if law == "mulaw" else g711.alaw_to_linear
    ref = [dec(b) for b in cam.sound[first_byte:first_byte + int(seconds * RATE)]]
    base, window = RATE, 2 * RATE
    best = max(range(-1600, 2400), key=lambda off: sum(ref[base + i] * aac[base + i + off]
                                                       for i in range(0, window, 4) if 0 <= base + i + off < len(aac)))
    sig = noise = 0.0
    for i in range(base, len(ref)):
        k = i + best
        if 0 <= k < len(aac):
            sig += ref[i] * ref[i]
            noise += (ref[i] - aac[k]) ** 2
    return {"offset_samples": best, "offset_s": best / RATE, "snr_db": round(10 * math.log10(sig / max(noise, 1.0)), 1)}


# ---------------------------------------------------------------------- µ-law: pause, camera off and on
def test_mulaw_native_sound_is_exactly_what_the_camera_sent(tmp_path: Path) -> None:
    with RtspG711Camera(law="mulaw", ffmpeg="ffmpeg") as cam:
        h = Harness(tmp_path, cam.url, camera=CAMERA, recording={"segment_seconds": 4}).start()
        try:
            wait_for(lambda: len(_audio_rows(h)) >= 1, 40, what="a sealed native sound file")
            time.sleep(2)
            cam.pause(2.0)                                     # connection open, nothing sent for 2 s
            time.sleep(6)
            off_at = cam.sample_now()
            cam.go_offline()                                   # camera switched off ...
            time.sleep(3)
            cam.go_online()                                    # ... and on again
            on_at = cam.sample_now()
            wait_for(lambda: len(_by_run(h)) >= 2, 60, what="a second recording run with sound")
            time.sleep(6)
        finally:
            h.stop()
        runs = _by_run(h)
        assert len(runs) >= 2
        measured = {rid: _check_run(h, cam, rows) for rid, rows in runs.items()}
        first, second = list(measured.values())[:2]
        rid1 = list(runs)[0]
        aac = _aac_against_ground_truth(h, cam, rid1, first["first_byte"], "mulaw", 4.0)
    print("\nnative sound, mu-law, per run:", measured)
    print("camera off at sample", off_at, "on at", on_at)
    print("AAC copy against the ground truth (run 1, first 4 s):", aac)

    # Start: the recording begins with the first sound packet the camera sent on the connection.
    assert first["first_packet"] == 0 and second["first_packet"] == 0
    # Stop at the outage: what is missing at the end of run 1 is only what was in flight (printed above).
    assert first["sent_on_connection"] - first["packets"] <= 25           # at most 0.5 s
    # Nothing twice, nothing out of order: run 2 starts after run 1 ended, in the camera's own sound.
    assert second["first_byte"] >= first["end_byte"]
    assert second["first_byte"] >= off_at                                # recorded after the camera came back
    # The 2 s pause inside run 1 is visible in the time stamps (between or inside files) and in the log.
    rows1 = runs[rid1]
    import json

    holes = [json.loads(r["validation_detail"]) for r in rows1]
    missing = sum(d.get("missing_s", 0.0) for d in holes) + sum(max(0.0, d.get("after_previous_file_s", 0.0))
                                                                  for d in holes)
    assert 1.8 <= missing <= 2.3, holes
    assert h.events("audio_missing_between_files") or h.events("audio_missing_in_file")
    # Each file is sealed like the video: states, the log (Harness.stop checked it is INTACT), the files.
    assert {r["state"] for r in _audio_rows(h)} <= {"FINALIZED", "INTERRUPTED"}
    assert all(r["segment_id"] for r in _audio_rows(h))
    rep = verify_ledger(h.cfg.data_path / "sentinel.db", spool_path=h.cfg.spool_path, check_files=True)
    assert rep.ok and rep.files_checked == len(h.segments()) + len(_audio_rows(h)), rep.render_text()
    # The video is recorded exactly as before, its AAC copy included.
    cmd = h.runs()[0]["command_redacted"]
    assert "-c:v copy -c:a aac -b:a 96k" in cmd and "-c:a copy -f segment -segment_format matroska" in cmd
    assert aac["snr_db"] > 10


# ---------------------------------------------------------------------- A-law
def test_alaw_native_sound_is_exactly_what_the_camera_sent(tmp_path: Path) -> None:
    with RtspG711Camera(law="alaw", ffmpeg="ffmpeg") as cam:
        h = Harness(tmp_path, cam.url, camera=CAMERA, recording={"segment_seconds": 4}).start()
        try:
            wait_for(lambda: len(_audio_rows(h)) >= 2, 40, what="two sealed native sound files")
        finally:
            h.stop()
        runs = _by_run(h)
        measured = {rid: _check_run(h, cam, rows) for rid, rows in runs.items()}
        aac = _aac_against_ground_truth(h, cam, list(runs)[0], list(measured.values())[0]["first_byte"], "alaw", 4.0)
    print("\nnative sound, A-law:", measured, "\nAAC copy against the ground truth:", aac)
    assert len(runs) == 1 and list(measured.values())[0]["first_packet"] == 0
    assert {r["codec"] for r in _audio_rows(h)} == {"pcm_alaw"}
    last = list(measured.values())[0]
    print("packets not recorded at the stop:", last["sent_on_connection"] - last["packets"])


# ---------------------------------------------------------------------- FFmpeg killed mid-file
def test_a_native_sound_file_cut_off_by_a_kill_is_exact_up_to_the_cut(tmp_path: Path) -> None:
    with RtspG711Camera(law="mulaw", ffmpeg="ffmpeg") as cam:
        h = Harness(tmp_path, cam.url, camera=CAMERA, recording={"segment_seconds": 4}).start()
        try:
            wait_for(lambda: len(_audio_rows(h)) >= 1, 40, what="a sealed native sound file")
            time.sleep(1.3)                                 # into the middle of a file
            proc = h.svc.supervisor.current_proc            # type: ignore[union-attr]
            killed_at = cam.sample_now()
            proc.kill()
            wait_for(lambda: len(_by_run(h)) >= 2, 60, what="recording again after the kill")
            time.sleep(3)
        finally:
            h.stop()
        runs = _by_run(h)
        rid1, rows1 = next(iter(runs.items()))
        m = _check_run(h, cam, rows1)
    cut = rows1[-1]
    lag_s = (killed_at - m["end_byte"]) / RATE
    print(f"\nkilled at camera sample {killed_at}; the cut-off file ends at {m['end_byte']}: "
          f"{lag_s:.3f} s before the kill; state {cut['state']}; detail {cut['validation_detail']}")
    assert cut["state"] == "INTERRUPTED" and cut["interrupted"] == 1
    assert {r["state"] for r in rows1[:-1]} == {"FINALIZED"}
    assert lag_s <= 0.3
    assert h.runs()[0]["end_reason"] in ("ffmpeg_killed", "ffmpeg_error")     # Windows: exit status 1
