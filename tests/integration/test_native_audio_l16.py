"""The deployed camera's L16 sound kept unchanged (2026-12-12), checked against ground truth, not against FFmpeg.

The deployed camera (SentinelCam firmware 0.17.0) sends ``a=rtpmap:97 L16/16000/1``: 16-bit big-endian samples,
16000 Hz, mono, RTP interleaved on the RTSP connection, 20 ms (320 samples, 640 bytes) per packet. The test camera
``sentinel.sim.rtsp_camera.RtspCamera(law="l16")`` does the same with sound generated in Python
(``sentinel.sim.pcm``) and remembers which packets it sent on each connection. The real recorder records it; the
native sound files are read with Sentinel's own Matroska reader and compared byte for byte with what was sent.

The acceptance criteria were written before these tests were run:
validation/results/native-audio-l16/ACCEPTANCE_CRITERIA.md. With ``SENTINEL_L16_RESULTS=<folder>`` (and
``SENTINEL_L16_RUN=<name>``) each test also writes what it measured there as JSON. Run with ``-s`` to see it.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import struct
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from conftest import requires_ffmpeg
from harness import Harness, wait_for
from sentinel.clock import parse_iso_utc
from sentinel.hashing import sha256_file
from sentinel.ledgerchain import verify_ledger
from sentinel.media import mka
from sentinel.platform import get_platform
from sentinel.sim import pcm
from sentinel.sim.rtsp_camera import L16_PACKET, RtspCamera

pytestmark = [pytest.mark.integration, requires_ffmpeg]

CAMERA = {"include_audio": True, "input_format": None}
RATE = pcm.RATE
BPS = pcm.BYTES_PER_SECOND
TOL_SAMPLES = 16            # Matroska time stamps are whole milliseconds: 1 ms = 16 samples


def _report(name: str, data: dict[str, Any]) -> None:
    print(f"\n{name}: {json.dumps(data, default=str)}")
    out = os.environ.get("SENTINEL_L16_RESULTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        run = os.environ.get("SENTINEL_L16_RUN", "r")
        (Path(out) / f"{name}_{run}.json").write_text(json.dumps(data, indent=1, default=str), "utf-8")


def _audio_rows(h: Harness) -> list[dict[str, Any]]:
    return h.q("SELECT a.* FROM audio_files a JOIN recording_runs r ON r.run_id=a.run_id ORDER BY r.rowid, a.seq")


def _by_run(h: Harness) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for r in _audio_rows(h):
        out.setdefault(r["run_id"], []).append(r)
    return out


def _check_run(h: Harness, cam: RtspCamera, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One run's native sound files against what the camera sent on that run's connection: sealed, hashed,
    read-only; their sound bytes, end to end, exactly the packets sent from some packet on, in order; each block's
    time stamp the packet's place in the camera's sound; each file boundary without loss or repetition."""
    plat = get_platform()
    infos, files = [], []
    for r in rows:
        p = h.cfg.spool_path / r["rel_path"]
        sha, size = sha256_file(p)
        assert (sha, size) == (r["sha256"], r["size_bytes"]), r["rel_path"]
        assert plat.is_read_only(p), f"{r['rel_path']} is not read-only"
        info = mka.read_file(p)
        assert (info.codec_id, info.codec, info.bit_depth, info.channels) == ("A_PCM/INT/BIG", "pcm_s16be", 16, 1)
        assert info.codec == r["codec"] and int(info.sample_rate or 0) == r["sample_rate"] == RATE
        assert len(info.payload) == r["payload_bytes"] and len(info.blocks) == r["block_count"]
        assert hashlib.sha256(info.payload).hexdigest() == r["payload_sha256"]
        infos.append(info)
    payload = b"".join(i.payload for i in infos)
    assert payload and len(payload) % L16_PACKET == 0, f"not whole packets: {len(payload)} bytes"
    start = pcm.locate(payload)
    assert start is not None, "no second marker in the recorded sound"
    n = len(payload) // L16_PACKET
    for ci, conn in enumerate(cam.connections):
        if start in conn.sent:
            break
    else:
        raise AssertionError(f"the recorded sound (from byte {start}) was not sent on any connection")
    j = conn.sent.index(start)
    sent = conn.sent[j:j + n]
    assert len(sent) == n, "more sound recorded than the camera sent on that connection"
    assert b"".join(cam.sound[o:o + L16_PACKET] for o in sent) == payload, "differs from what the camera sent"
    blocks = [b for i in infos for b in i.blocks]
    assert all(len(b.data) == L16_PACKET for b in blocks)
    worst = 0.0
    for b, off in zip(blocks, sent):
        expect_ms = (off - sent[0]) * 1000.0 / BPS + blocks[0].ts_ms
        worst = max(worst, abs(b.ts_ms - expect_ms))
    assert worst <= 1.0, f"a block's time stamp is {worst:.1f} ms from the camera's time"
    # File boundaries: the first byte of each file follows the last byte of the one before, by content (the camera
    # offsets) and by the files' own time stamps.
    boundaries, k = [], 0
    for a, b in zip(infos, infos[1:]):
        k += len(a.blocks)
        last_off, next_off = sent[k - 1], sent[k]
        boundaries.append({"bytes_between": next_off - (last_off + L16_PACKET),
                           "ts_step_ms": b.blocks[0].ts_ms - a.blocks[-1].ts_ms})
    camera_skipped = sum(b - (a + L16_PACKET) for a, b in zip(sent, sent[1:])) // pcm.SAMPLE_BYTES
    details = [json.loads(r["validation_detail"]) for r in rows]
    marked = sum(d.get("missing_samples", 0) for d in details) + \
        sum(max(0, d.get("after_previous_file_samples", 0)) for d in details)
    return {"connection": ci, "first_packet": j, "packets": n, "sent_on_connection": len(conn.sent),
            "first_byte": sent[0], "end_byte": sent[-1] + L16_PACKET, "files": len(rows),
            "bytes": len(payload), "seconds": len(payload) / BPS, "worst_ts_error_ms": worst,
            "boundaries": boundaries, "camera_skipped_samples": camera_skipped, "logged_missing_samples": marked,
            "after_previous_file_samples": [d.get("after_previous_file_samples") for d in details],
            "states": [r["state"] for r in rows], "warnings": [json.loads(r["warnings"]) for r in rows]}


def _aac_fidelity(h: Harness, cam: RtspCamera, run_id: str, first_byte: int, seconds: float = 6.0) -> dict[str, Any]:
    """The AAC listening copy in one run's video files, decoded by FFmpeg, against the L16 the camera sent: the
    offset that lines them up best, the normalised correlation there (1.0: the same sound) and the SNR."""
    segs = [str(h.cfg.spool_path / s["rel_path"]) for s in
            h.q("SELECT rel_path FROM segments WHERE run_id=? ORDER BY seq", (run_id,))]
    cp = subprocess.run([h.cfg.tools.ffmpeg, "-v", "error", "-i", "concat:" + "|".join(segs), "-map", "0:a:0",
                         "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-"], capture_output=True, timeout=120)
    aac = list(struct.unpack(f"<{len(cp.stdout) // 2}h", cp.stdout))
    ref = pcm.samples(cam.sound[first_byte:first_byte + int(seconds * BPS)])
    base, window = RATE, RATE

    def corr(off: int, step: int) -> float:
        return sum(ref[base + i] * aac[base + i + off] for i in range(0, window, step)
                   if 0 <= base + i + off < len(aac))

    coarse = max(range(-4000, 4000, 2), key=lambda o: corr(o, 16))
    best = max(range(coarse - 4, coarse + 5), key=lambda o: corr(o, 1))
    sig = noise = sxy = sxx = syy = 0.0
    for i in range(base, len(ref)):
        k = i + best
        if 0 <= k < len(aac):
            x, y = ref[i], aac[k]
            sig += x * x
            noise += (x - y) ** 2
            sxy, sxx, syy = sxy + x * y, sxx + x * x, syy + y * y
    return {"offset_samples": best, "offset_ms": round(best * 1000 / RATE, 2),
            "correlation": round(sxy / math.sqrt(max(sxx * syy, 1.0)), 4),
            "snr_db": round(10 * math.log10(sig / max(noise, 1.0)), 1), "seconds_compared": seconds - 1,
            "aac_codec_line": h.q("SELECT command_redacted FROM recording_runs WHERE run_id=?",
                                  (run_id,))[0]["command_redacted"].count("-c:a aac")}


def _seal_and_log(h: Harness) -> dict[str, Any]:
    rows = _audio_rows(h)
    assert {r["state"] for r in rows} <= {"FINALIZED", "INTERRUPTED"}
    assert all(r["segment_id"] for r in rows)
    rep = verify_ledger(h.cfg.data_path / "sentinel.db", spool_path=h.cfg.spool_path, check_files=True)
    assert rep.ok and rep.files_checked == len(h.segments()) + len(rows), rep.render_text()
    return {"log": "INTACT", "files_checked": rep.files_checked}


# ---------------------------------------------------------------------- L16-1: clean run and file boundaries
def test_l16_clean_run_is_byte_exact_across_file_boundaries(tmp_path: Path) -> None:
    with RtspCamera(law="l16", ffmpeg="ffmpeg", seconds_of_sound=240) as cam:
        h = Harness(tmp_path, cam.url, camera=CAMERA, recording={"segment_seconds": 4}).start()
        try:
            wait_for(lambda: len(_audio_rows(h)) >= 4, 60, what="four sealed native sound files")
            stop_byte = cam.byte_now()
        finally:
            h.stop()
        runs = _by_run(h)
        assert len(runs) == 1, f"{len(runs)} runs: the camera did not stay connected"
        rid, rows = next(iter(runs.items()))
        m = _check_run(h, cam, rows)
        aac = _aac_fidelity(h, cam, rid, m["first_byte"])
        log = _seal_and_log(h)
        cmd = h.runs()[0]["command_redacted"]
        m["native_on_events"] = len(h.events("audio_native_on"))
        m["native_off_events"] = len(h.events("audio_native_off"))
        m["file_bytes"] = sum(r["size_bytes"] for r in rows)
    m.update({"stop_requested_at_byte": stop_byte, "aac": aac, **log,
              "start_loss_packets": m["first_packet"],
              "stop_loss_packets": m["sent_on_connection"] - m["first_packet"] - m["packets"]})
    _report("clean", m)
    assert m["first_packet"] == 0                                   # from the first packet sent
    assert m["camera_skipped_samples"] == 0 and m["logged_missing_samples"] == 0
    assert all(b == {"bytes_between": 0, "ts_step_ms": 20} for b in m["boundaries"]), m["boundaries"]
    assert all(x in (None, 0) for x in m["after_previous_file_samples"]), m["after_previous_file_samples"]
    assert m["files"] >= 4 and all(w == [] for w in m["warnings"][:-1])
    assert m["stop_loss_packets"] <= 25                              # at most 0.5 s in flight at the stop
    assert "-c:v copy -c:a aac -b:a 96k" in cmd and "-map 0:a:0? -c:a copy -f segment -segment_format matroska" in cmd
    assert aac["aac_codec_line"] == 1 and aac["correlation"] >= 0.9   # the AAC copy is made from the same sound
    assert m["native_on_events"] == 1 and m["native_off_events"] == 0         # the decision is in the log


# ---------------------------------------------------------------------- L16-2: pause, camera off and on
def test_l16_outage_is_visible_and_nothing_is_repeated_or_reordered(tmp_path: Path) -> None:
    with RtspCamera(law="l16", ffmpeg="ffmpeg", seconds_of_sound=300) as cam:
        h = Harness(tmp_path, cam.url, camera=CAMERA, recording={"segment_seconds": 4}).start()
        try:
            wait_for(lambda: len(_audio_rows(h)) >= 1, 60, what="a sealed native sound file")
            time.sleep(1.5)
            cam.pause(2.0)                                     # connection open, nothing sent for 2 s
            time.sleep(6)
            off_at = cam.byte_now()
            cam.go_offline()                                   # camera switched off ...
            time.sleep(4)
            on_at = cam.byte_now()
            cam.go_online()                                    # ... and on again
            wait_for(lambda: len(_by_run(h)) >= 2, 60, what="a second recording run with sound")
            time.sleep(6)
        finally:
            h.stop()
        runs = _by_run(h)
        assert len(runs) >= 2
        measured = [_check_run(h, cam, rows) for rows in runs.values()]
        first, second = measured[:2]
        rows1, rows2 = list(runs.values())[:2]
        gaps = h.gaps()
        log = _seal_and_log(h)
    utc_gap_s = parse_iso_utc(rows2[0]["start_utc"]) - parse_iso_utc(rows1[-1]["end_utc"])
    sound_gap_s = (second["first_byte"] - first["end_byte"]) / BPS
    covering = [g for g in gaps if g["start_utc"] and g["end_utc"] and
                parse_iso_utc(g["start_utc"]) <= parse_iso_utc(rows1[-1]["end_utc"]) + 1.0 and
                parse_iso_utc(g["end_utc"]) >= parse_iso_utc(rows2[0]["start_utc"]) - 1.0]
    out = {"runs": measured, "camera_off_at_byte": off_at, "camera_on_at_byte": on_at,
           "camera_off_s": (on_at - off_at) / BPS, "sound_missing_between_runs_s": sound_gap_s,
           "utc_between_runs_s": utc_gap_s, "gap_rows": [{k: g[k] for k in ("kind", "reason", "start_utc", "end_utc")}
                                                         for g in covering],
           "pause_events": len(h.events("audio_missing_in_file")) + len(h.events("audio_missing_between_files")),
           **log}
    _report("outage", out)
    assert first["first_packet"] == 0 and second["first_packet"] == 0
    # The 2 s pause inside run 1: in the Matroska time stamps (inside or between files), sample-exact with what
    # the camera skipped, and in the log as an event.
    assert 1.9 * RATE <= first["camera_skipped_samples"] <= 2.1 * RATE
    assert abs(first["logged_missing_samples"] - first["camera_skipped_samples"]) <= TOL_SAMPLES
    assert out["pause_events"] >= 1
    # Camera off and on: nothing twice, nothing out of order; the missing time is in the log as a gap and in the
    # files' times.
    assert second["first_byte"] >= first["end_byte"] and second["first_byte"] >= off_at
    assert second["camera_skipped_samples"] == 0
    assert covering, gaps
    assert abs(utc_gap_s - sound_gap_s) <= 1.0, (utc_gap_s, sound_gap_s)
    assert first["sent_on_connection"] - first["packets"] <= 25


# ---------------------------------------------------------------------- L16-3: FFmpeg killed mid-file
def test_l16_file_cut_off_by_a_kill_is_byte_exact_up_to_the_cut(tmp_path: Path) -> None:
    with RtspCamera(law="l16", ffmpeg="ffmpeg", seconds_of_sound=240) as cam:
        h = Harness(tmp_path, cam.url, camera=CAMERA, recording={"segment_seconds": 4}).start()
        try:
            wait_for(lambda: len(_audio_rows(h)) >= 1, 60, what="a sealed native sound file")
            time.sleep(1.3)                                 # into the middle of a file
            proc = h.svc.supervisor.current_proc            # type: ignore[union-attr]
            killed_at = cam.byte_now()
            proc.kill()
            wait_for(lambda: len(_by_run(h)) >= 2, 60, what="recording again after the kill")
            time.sleep(3)
        finally:
            h.stop()
        runs = _by_run(h)
        (rid1, rows1), (rid2, rows2) = list(runs.items())[:2]
        m1 = _check_run(h, cam, rows1)
        m2 = _check_run(h, cam, rows2)
        log = _seal_and_log(h)
        end_reason = h.runs()[0]["end_reason"]
    cut = rows1[-1]
    loss_ms = (killed_at - m1["end_byte"]) * 1000.0 / BPS
    out = {"run1": m1, "run2": m2, "killed_at_byte": killed_at, "loss_ms": round(loss_ms, 1),
           "cut_file": {"state": cut["state"], "interrupted": cut["interrupted"],
                        "detail": json.loads(cut["validation_detail"]), "warnings": json.loads(cut["warnings"])},
           "end_reason": end_reason, **log}
    _report("kill", out)
    assert cut["state"] == "INTERRUPTED" and cut["interrupted"] == 1
    assert {r["state"] for r in rows1[:-1]} == {"FINALIZED"}
    assert m1["first_packet"] == 0 and m1["camera_skipped_samples"] == 0
    assert loss_ms <= 300
    assert m2["first_byte"] >= m1["end_byte"]
    assert end_reason in ("ffmpeg_killed", "ffmpeg_error")     # Windows: exit status 1


# ---------------------------------------------------------------------- [camera] native_audio = false
def test_l16_with_native_audio_off_is_the_aac_copy_only(tmp_path: Path) -> None:
    """Switched off (2026-12-12): exactly the 0.3.33 recording: the AAC copy in the video files, no Matroska
    files, no native sound rows; the decision is in the log."""
    with RtspCamera(law="l16", ffmpeg="ffmpeg", seconds_of_sound=120) as cam:
        h = Harness(tmp_path, cam.url, camera={**CAMERA, "native_audio": False},
                    recording={"segment_seconds": 4}).start()
        try:
            h.wait_sealed(3, 60)
        finally:
            h.stop()
        cmd = h.runs()[0]["command_redacted"]
        mka_files = list(h.cfg.spool_path.rglob("*.mka")) + list(h.cfg.spool_path.rglob("audio.csv"))
        rows = _audio_rows(h)
        on, off = h.events("audio_native_on"), h.events("audio_native_off")
        rid = h.runs()[0]["run_id"]
        aac = _aac_fidelity(h, cam, rid, cam.connections[-1].sent[0], seconds=4.0)
        log = verify_ledger(h.cfg.data_path / "sentinel.db", spool_path=h.cfg.spool_path, check_files=True)
        connections = len(cam.connections)
    _report("native_off", {"command_has_matroska": "matroska" in cmd, "mka_files": len(mka_files),
                           "audio_rows": len(rows), "on_events": len(on), "off_events": len(off), "aac": aac,
                           "connections": connections, "log_ok": log.ok})
    assert "-c:v copy -c:a aac -b:a 96k" in cmd and "matroska" not in cmd and "aud_" not in cmd
    assert not mka_files and not rows
    assert len(off) == 1 and not on
    assert connections == 1                         # no extra connection to ask about the sound first
    assert log.ok and log.files_checked == len(h.segments())
    assert aac["correlation"] >= 0.9
