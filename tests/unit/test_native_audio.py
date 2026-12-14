"""Native camera sound kept unchanged (2026-12-11): the parts that need no camera.

* the G.711 ground truth the test cameras send (encoders against the reference points of ITU-T G.711), and the L16
  ground truth (16-bit big-endian, 16000 Hz, mono: what the deployed camera sends; 2026-12-12);
* Sentinel's own Matroska reader, on files built here byte by byte (finished, written live, cut off mid-block);
* what the finaliser checks and records when it seals a native sound file, and startup recovery after a crash;
* the FFmpeg command, and the fall-back when FFmpeg cannot start the native sound output;
* chain format 2 (docs/12): which entries are format 2, what verification accepts and what it reports.

The recorder end to end, against ground truth, is tests/integration/test_native_audio_recording.py.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path
from typing import Any

import pytest

from conftest import make_config
from sentinel import ledgerchain as lc
from sentinel.db import Ledger
from sentinel.hashing import sha256_file
from sentinel.media import mka
from sentinel.platform import get_platform
from sentinel.recorder import native_audio
from sentinel.recorder.ffmpeg_cmd import AUDIO_MUX_OPTIONS, build_record_argv
from sentinel.recorder.finalizer import Finalizer
from sentinel.recorder.native_audio import AudioJob
from sentinel.recorder.supervisor import _native_output_failed
from sentinel.sim import g711, pcm


# ---------------------------------------------------------------------- a Matroska writer for the tests
def _el(eid: int, body: bytes, unknown: bool = False) -> bytes:
    idb = eid.to_bytes((eid.bit_length() + 7) // 8, "big")
    size = b"\x01\xff\xff\xff\xff\xff\xff\xff" if unknown else (0x0100000000000000 | len(body)).to_bytes(8, "big")
    return idb + size + body


def _uint(eid: int, v: int) -> bytes:
    return _el(eid, v.to_bytes(max(1, (v.bit_length() + 7) // 8), "big"))


def make_mka(blocks: list[tuple[int, bytes]], tag: int = 7, rate: int = 8000, unknown: bool = False,
             laced: bool = False, tracks: int = 1, pcm_id: str | None = None, bits: int | None = 16) -> bytes:
    """A Matroska sound file as FFmpeg writes G.711 (A_MS/ACM, WAVE format tag 7 µ-law / 6 A-law), one block per
    cluster. ``unknown``: Segment and Clusters of unknown size, as in a file still being written. ``pcm_id``
    ("A_PCM/INT/BIG" or "A_PCM/INT/LIT"): linear PCM of ``bits`` bits instead, as FFmpeg writes L16."""
    ebml = _el(0x1A45DFA3, _el(0x4282, b"matroska"))
    info = _el(0x1549A966, _uint(0x2AD7B1, 1_000_000))
    if pcm_id:
        audio = _el(0xE1, _el(0xB5, struct.pack(">d", float(rate))) + _uint(0x9F, 1)
                    + (_uint(0x6264, bits) if bits else b""))
        codec = _el(0x86, pcm_id.encode())
    else:
        private = struct.pack("<HHIIHH", tag, 1, rate, rate, 1, 8) + b"\x00\x00"
        audio = _el(0xE1, _el(0xB5, struct.pack(">d", float(rate))) + _uint(0x9F, 1))
        codec = _el(0x86, b"A_MS/ACM") + _el(0x63A2, private)
    entry = _el(0xAE, _uint(0xD7, 1) + _uint(0x83, 2) + codec + audio)
    clusters = b"".join(_el(0x1F43B675, _uint(0xE7, ts) + _el(0xA3, b"\x81" + struct.pack(">hB", 0, 0x80 | (
        0x02 if laced else 0)) + data), unknown=unknown) for ts, data in blocks)
    return ebml + _el(0x18538067, info + _el(0x1654AE6B, entry * tracks) + clusters, unknown=unknown)


def packets(first_byte: int, n: int, law: str = "mulaw", gap_after: int | None = None,
            gap_packets: int = 0) -> list[tuple[int, bytes]]:
    """``n`` 20 ms packets of the test signal from byte ``first_byte``, with time stamps (ms); optionally
    ``gap_packets`` packets left out after packet ``gap_after`` (the camera did not send them)."""
    sound = g711.generate(30, law)
    out, k = [], 0
    for i in range(n + gap_packets):
        if gap_after is not None and gap_after < i <= gap_after + gap_packets:
            continue
        off = first_byte + 160 * i
        out.append((i * 20, sound[off:off + 160]))
        k += 1
    return out


def l16_packets(first_byte: int, n: int, gap_after: int | None = None, gap_packets: int = 0,
                size: int = 640) -> list[tuple[int, bytes]]:
    """``n`` 20 ms L16 packets (320 samples, 640 bytes) of the test signal from byte ``first_byte``, with time
    stamps (ms), as the deployed camera sends them; optionally ``gap_packets`` left out after packet ``gap_after``."""
    sound = pcm.generate(30)
    out = []
    for i in range(n + gap_packets):
        if gap_after is not None and gap_after < i <= gap_after + gap_packets:
            continue
        off = first_byte + size * i
        out.append((i * 20, sound[off:off + size]))
    return out


# ---------------------------------------------------------------------- ground truth
def test_g711_encoders_give_the_reference_codes() -> None:
    # ITU-T G.711: µ-law 0 -> FF, full scale -> 80 / 00, -1 -> 7F; A-law 0 -> D5, -1 -> 55, full scale -> AA / 2A
    assert [g711.mulaw(x) for x in (0, 32767, -32768, -1)] == [0xFF, 0x80, 0x00, 0x7F]
    assert [g711.alaw(x) for x in (0, 32767, -32768, -1)] == [0xD5, 0xAA, 0x2A, 0x55]
    for x in (-30000, -1000, -10, 0, 10, 1000, 30000):     # decoding gives back the sample within one step
        assert abs(g711.mulaw_to_linear(g711.mulaw(x)) - x) <= max(8, abs(x) // 16)
        assert abs(g711.alaw_to_linear(g711.alaw(x)) - x) <= max(16, abs(x) // 16)
    assert all(g711.mulaw_to_linear(b) == g711.mulaw_to_linear(g711.mulaw(g711.mulaw_to_linear(b))) for b in range(256))


def test_the_test_signal_can_be_placed_from_any_stretch_of_it() -> None:
    s = g711.generate(5, "alaw")
    assert len(s) == 5 * 8000 and s[8000:8008] == g711.marker(1)
    for start in (0, 1, 7999, 12345):
        assert g711.locate(s[start:start + 9000]) == start
    assert g711.locate(s[100:7000]) is None                 # no whole marker in it


def test_the_l16_test_signal_is_big_endian_16_bit_and_can_be_placed() -> None:
    s = pcm.generate(12)
    assert len(s) == 12 * 32000 and s[32000:32008] == g711.marker(1) and s[11 * 32000:11 * 32000 + 8] == g711.marker(11)
    ref = g711.linear(1, 16000)                                # the sweep, sample by sample, big-endian
    assert s[8:200] == struct.pack(">96h", *ref[4:100])
    assert pcm.samples(s[8:12]) == ref[4:6]
    for start in (0, 2, 31998, 64000 + 640 * 7):
        assert pcm.locate(s[start:start + 40000]) == start
    assert pcm.locate(s[100:30000]) is None
    assert len({s[k * 32000:(k + 1) * 32000] for k in range(12)}) == 12   # no second repeats another


# ---------------------------------------------------------------------- the Matroska reader
def test_reader_gives_the_blocks_and_their_bytes_exactly(tmp_path: Path) -> None:
    pk = packets(8000, 50)
    p = tmp_path / "a.mka"
    p.write_bytes(make_mka(pk))
    info = mka.read_file(p)
    assert (info.codec, info.sample_rate, info.channels) == ("pcm_mulaw", 8000.0, 1)
    assert [b.ts_ms for b in info.blocks] == [t for t, _ in pk] and info.payload == b"".join(d for _, d in pk)
    assert info.finalized and not info.truncated
    assert mka.read(make_mka(pk, tag=6)).codec == "pcm_alaw"


def test_reader_reads_a_file_cut_off_while_being_written(tmp_path: Path) -> None:
    pk = packets(0, 20)
    live = make_mka(pk, unknown=True)                           # segment and clusters of unknown size
    info = mka.read(live)
    assert not info.finalized and not info.truncated and info.payload == b"".join(d for _, d in pk)
    cut = mka.read(live[:-50])                                 # power cut inside the last block
    assert cut.truncated and cut.payload == b"".join(d for _, d in pk[:-1])
    assert mka.read(live[:200]).blocks == []                   # only the start of the header
    with pytest.raises(mka.MkaError):
        mka.read(b"RIFF....WAVEfmt ")
    with pytest.raises(mka.MkaError):
        mka.read(make_mka(pk, tracks=2))                        # a native sound file has one track
    assert all(b.laced for b in mka.read(make_mka(pk[:2], laced=True)).blocks)


def test_reader_gives_l16_as_stored_big_endian_samples(tmp_path: Path) -> None:
    pk = l16_packets(32000, 50)
    p = tmp_path / "l16.mka"
    p.write_bytes(make_mka(pk, rate=16000, pcm_id="A_PCM/INT/BIG"))
    info = mka.read_file(p)
    assert (info.codec_id, info.codec, info.sample_rate, info.channels, info.bit_depth) == \
        ("A_PCM/INT/BIG", "pcm_s16be", 16000.0, 1, 16)
    assert info.payload == pcm.generate(3)[32000:32000 + 50 * 640]         # the bytes, not converted
    assert (info.frame_bytes(), info.bytes_per_second()) == (2, 32000.0)
    assert mka.read(make_mka(pk, rate=16000, pcm_id="A_PCM/INT/LIT")).codec == "pcm_s16le"
    assert mka.read(make_mka(pk, rate=16000, pcm_id="A_PCM/INT/LIT", bits=8)).codec == "pcm_u8"
    assert mka.read(make_mka(pk, rate=16000, pcm_id="A_PCM/INT/BIG", bits=24)).frame_bytes() == 3
    nobits = mka.read(make_mka(pk, rate=16000, pcm_id="A_PCM/INT/BIG", bits=None))
    assert nobits.codec == "A_PCM/INT/BIG" and nobits.frame_bytes() is None     # no bit depth: not guessed


def test_l16_inspection_counts_samples(tmp_path: Path) -> None:
    p = tmp_path / "l16.mka"
    p.write_bytes(make_mka(l16_packets(0, 30, gap_after=9, gap_packets=25), rate=16000, pcm_id="A_PCM/INT/BIG"))
    ins = native_audio.inspect(p)
    assert ins.readable and ins.durations_known and ins.codec == "pcm_s16be" and ins.sample_rate == 16000
    assert ins.samples == 30 * 320 and ins.hole_count == 1 and ins.missing_samples == 25 * 320
    assert ins.holes == [{"after_s": 0.2, "missing_s": 0.5, "missing_samples": 8000}]
    assert ins.duration_s == pytest.approx(30 * 0.02 + 0.5)
    d = ins.detail()
    assert (d["samples"], d["missing_samples"], d["overlap_samples"]) == (9600, 8000, 0)
    assert ins.payload_sha256 == __import__("hashlib").sha256(
        b"".join(x for _, x in l16_packets(0, 30, gap_after=9, gap_packets=25))).hexdigest()
    pk = l16_packets(0, 10)
    pk[5] = (pk[4][0], pk[5][1])                               # a packet repeating the time of the one before
    p.write_bytes(make_mka(pk, rate=16000, pcm_id="A_PCM/INT/BIG"))
    ins = native_audio.inspect(p)
    assert ins.overlap_samples == 320 and ins.overlap_s == pytest.approx(0.02) and "audio_time_overlap" in ins.warnings()
    p.write_bytes(make_mka(l16_packets(0, 10), rate=16000, pcm_id="A_PCM/INT/BIG"))
    clean = native_audio.inspect(p)
    assert clean.hole_count == 0 and clean.overlap_samples == 0 and clean.warnings() == []
    assert clean.end_ts_s == pytest.approx(0.2) and clean.samples == 3200
    p.write_bytes(make_mka(l16_packets(0, 3, size=641), rate=16000, pcm_id="A_PCM/INT/BIG"))   # half a sample
    assert "audio_partial_sample" in native_audio.inspect(p).warnings()


def test_inspection_finds_missing_and_doubled_sound(tmp_path: Path) -> None:
    p = tmp_path / "gap.mka"
    p.write_bytes(make_mka(packets(0, 30, gap_after=9, gap_packets=25)))      # 0.5 s not sent
    ins = native_audio.inspect(p)
    assert ins.readable and ins.durations_known and ins.hole_count == 1 and abs(ins.missing_s - 0.5) < 0.001
    assert ins.holes == [{"after_s": 0.2, "missing_s": 0.5, "missing_samples": 4000}]
    assert "audio_missing_in_file" in ins.warnings()
    assert ins.duration_s == pytest.approx(30 * 0.02 + 0.5)
    pk = packets(0, 10)
    pk[5] = (pk[4][0], pk[5][1])                               # a block that repeats the time of the one before
    p.write_bytes(make_mka(pk))
    assert native_audio.inspect(p).overlap_s == pytest.approx(0.02)
    p.write_bytes(make_mka([]))
    assert native_audio.inspect(p).warnings() == ["audio_empty"]
    p.write_bytes(b"")
    bad = native_audio.inspect(p)
    assert not bad.readable and bad.warnings() == ["audio_unreadable"]


# ---------------------------------------------------------------------- the FFmpeg command
def test_the_native_output_is_added_only_with_sound_and_writes_live(tmp_path: Path) -> None:
    on = make_config(tmp_path, camera={"include_audio": True}, recording={"segment_seconds": 600})
    argv = build_record_argv(on, "rtsp://192.0.2.5/s", tmp_path / "run")
    i = argv.index(str(tmp_path / "run" / "seg_%06d.ts"))
    video, native = argv[:i + 1], argv[i + 1:]
    assert native == ["-map", "0:a:0?", "-c:a", "copy", "-f", "segment", "-segment_format", "matroska",
                      "-segment_format_options", AUDIO_MUX_OPTIONS, "-segment_time", "600", "-reset_timestamps", "0",
                      "-segment_list", str(tmp_path / "run" / "audio.csv"), "-segment_list_type", "csv",
                      str(tmp_path / "run" / "aud_%06d.mka")]
    assert AUDIO_MUX_OPTIONS == "flush_packets=1:cluster_time_limit=0"
    # the video output is exactly what it was without the native output
    assert video == build_record_argv(on, "rtsp://192.0.2.5/s", tmp_path / "run", native=False)
    clock = make_config(tmp_path, camera={"include_audio": True}, recording={"align_to_clock": True})
    assert build_record_argv(clock, "rtsp://192.0.2.5/s", tmp_path)[-3:-1] == ["-segment_atclocktime", "1"]
    off = make_config(tmp_path)
    assert "aud_%06d.mka" not in " ".join(build_record_argv(off, "rtsp://192.0.2.5/s", tmp_path, native=True))
    assert "aud_%06d.mka" not in " ".join(build_record_argv(on, "rtsp://192.0.2.5/s", tmp_path, "off"))


def test_the_native_output_changes_nothing_in_the_sound(tmp_path: Path) -> None:
    """The camera's sound is stored exactly as received (owner, 2026-12-12): on the native output only
    ``-c:a copy``; no filter, resampling, channel or sample-format conversion, level change or encoder option, and
    nothing global that would apply to it."""
    changing = {"-af", "-filter:a", "-filter", "-filter_complex", "-lavfi", "-ar", "-ar:a", "-ac", "-ac:a",
                "-sample_fmt", "-sample_fmt:a", "-channel_layout", "-ch_layout", "-vol", "-b:a", "-q:a", "-aq",
                "-acodec", "-codec:a", "-c", "-codec", "-audio_service_type", "-bsf:a", "-absf"}
    for over in ({"include_audio": True}, {"include_audio": True, "audio_format": "copy"}):
        for rec in ({"segment_seconds": 600}, {"segment_seconds": 10, "align_to_clock": True}):
            cfg = make_config(tmp_path, camera=over, recording=rec)
            argv = build_record_argv(cfg, "rtsp://192.0.2.5/s", tmp_path / "run")
            i = argv.index(str(tmp_path / "run" / "seg_%06d.ts"))
            native = argv[i + 1:]
            assert native[:4] == ["-map", "0:a:0?", "-c:a", "copy"]
            opts = [a for a in native if a.startswith("-")]
            assert not set(opts) & changing, opts
            assert [a for a in opts if a.startswith(("-c:", "-codec:", "-acodec"))] == ["-c:a"]
            assert all(not a.startswith(("-af", "-filter", "-ar", "-ac", "-sample_fmt")) for a in opts), opts
            # nothing before the first output that would apply to every output
            first_output = argv.index("-map")
            assert not set(argv[:first_output]) & {"-af", "-filter_complex", "-lavfi", "-ar", "-ac", "-sample_fmt"}
            # the Matroska options only make the writer write through at once; they do not touch the samples
            assert native[native.index("-segment_format_options") + 1] == "flush_packets=1:cluster_time_limit=0"


def test_ffmpeg_refusing_the_native_output_is_recognised() -> None:
    assert _native_output_failed(["[out#1/segment @ 000001] Output file does not contain any stream",
                                  "Error opening output file C:\\x\\aud_%06d.mka."])
    assert _native_output_failed(["Output file does not contain any stream"])
    assert not _native_output_failed(["[in#0 @ 0] Error opening input: Connection refused"])
    assert not _native_output_failed([])


# ---------------------------------------------------------------------- sealing and recovery
def _run(led: Ledger, run_id: str = "20261211T000000Z-0000abcd", anchor: str | None = "2026-12-11T00:00:00.000000Z",
         ended: bool = True) -> str:
    led.create_run(run_id=run_id, camera_id="CAM01", directory=f"CAM01/{run_id}", launched_utc="2026-12-11T00:00:00.000000Z",
                   launch_mono=0.0, display_timezone="UTC", app_version="test", anchor_utc=anchor,
                   anchor_method="progress_min" if anchor else None)
    if ended:
        led.update_run(run_id, ended_utc="2026-12-11T00:01:00.000000Z", end_reason="graceful_stop")
    return run_id


def _write(cfg: Any, run_id: str, name: str, data: bytes) -> Path:
    p = cfg.spool_path / "CAM01" / run_id / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def test_sealing_records_the_file_read_only_with_both_hashes_and_its_place(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    rid = _run(led)
    seg0 = led.insert_segment(camera_id="CAM01", run_id=rid, seq=0, rel_path=f"CAM01/{rid}/seg_000000.ts")
    seg1 = led.insert_segment(camera_id="CAM01", run_id=rid, seq=1, rel_path=f"CAM01/{rid}/seg_000001.ts")
    pk0, pk1 = packets(0, 50), packets(8000, 50)
    pk1 = [(t + 1000, d) for t, d in pk1]
    a = _write(cfg, rid, "aud_000000.mka", make_mka(pk0))
    b = _write(cfg, rid, "aud_000001.mka", make_mka([(t + 500, d) for t, d in pk1]))   # 0.5 s missing before it
    c = _write(cfg, rid, "aud_000002.mka", make_mka(packets(0, 5), unknown=True)[:-30])  # cut off: after seg 1
    fin.process_audio(AudioJob(rid, "aud_000000.mka", "closed", 0.0, 1.0))
    fin.process_audio(AudioJob(rid, "aud_000001.mka", "closed", 1.5, 2.5))
    fin.process_audio(AudioJob(rid, "aud_000002.mka", "interrupted"))
    assert fin.process_audio(AudioJob(rid, "aud_000000.mka", "closed", 0.0, 1.0))   # again: nothing new
    rows = [dict(r) for r in led.run_audio_files(rid)]
    assert [r["seq"] for r in rows] == [0, 1, 2] and [r["segment_id"] for r in rows] == [seg0, seg1, seg1]
    r0, r1, r2 = rows
    assert (r0["state"], r0["sha256"], r0["size_bytes"]) == ("FINALIZED", *sha256_file(a))
    assert r0["payload_sha256"] == __import__("hashlib").sha256(b"".join(d for _, d in pk0)).hexdigest()
    assert (r0["codec"], r0["sample_rate"], r0["channels"], r0["block_count"], r0["payload_bytes"]) == \
        ("pcm_mulaw", 8000, 1, 50, 8000)
    assert (r0["start_utc"], r0["end_utc"], r0["time_source"]) == ("2026-12-11T00:00:00.000000Z",
                                                                    "2026-12-11T00:00:01.000000Z", "run_anchor")
    assert json.loads(r1["warnings"]) == ["audio_missing_before_start"]
    assert json.loads(r1["validation_detail"])["after_previous_file_s"] == 0.5
    assert len(led.query("SELECT 1 FROM events WHERE code='audio_missing_between_files'")) == 1
    assert r2["state"] == "INTERRUPTED" and r2["interrupted"] == 1 and "audio_file_cut_off" in json.loads(r2["warnings"])
    assert r2["stream_start_s"] == 2.5 and r2["stream_end_s"] == pytest.approx(2.5 + 0.08)   # 4 whole blocks
    plat = get_platform()
    assert all(plat.is_read_only(p) for p in (a, b, c))
    kinds = led.query("SELECT kind, record FROM ledger_chain WHERE ref_table='audio_files'")
    assert [k["kind"] for k in kinds] == ["audio_sealed"] * 3 and all(json.loads(k["record"])["v"] == 2 for k in kinds)
    rep = lc.verify_ledger(cfg.data_path / "sentinel.db", spool_path=cfg.spool_path, check_files=True)
    assert rep.ok and rep.files_checked == 3, rep.render_text()


def test_a_runs_first_sound_file_starts_when_its_sound_starts(tmp_path: Path) -> None:
    """F-REF-3: FFmpeg lists a run's first sound file from the run's time zero; a camera sends a new viewer the
    stored pictures at once and the sound from now on, so the sound begins later (0.467 s in the trial of
    2026-12-14). The file's own time stamps say when."""
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    rid = _run(led)
    led.insert_segment(camera_id="CAM01", run_id=rid, seq=0, rel_path=f"CAM01/{rid}/seg_000000.ts")
    late = [(t + 467, d) for t, d in packets(0, 50)]            # one second of sound from 0.467 s
    _write(cfg, rid, "aud_000000.mka", make_mka(late))
    _write(cfg, rid, "aud_000001.mka", make_mka([(t + 1467, d) for t, d in packets(8000, 50)]))
    fin.process_audio(AudioJob(rid, "aud_000000.mka", "closed", 0.0, 1.467))    # as FFmpeg lists them
    fin.process_audio(AudioJob(rid, "aud_000001.mka", "closed", 1.467, 2.467))
    r0, r1 = [dict(r) for r in led.run_audio_files(rid)]
    assert r0["stream_start_s"] == pytest.approx(0.467) and r0["stream_end_s"] == pytest.approx(1.467)
    assert (r0["start_utc"], r0["end_utc"]) == ("2026-12-11T00:00:00.467000Z", "2026-12-11T00:00:01.467000Z")
    assert r0["duration_s"] == pytest.approx(1.0)
    assert json.loads(r0["validation_detail"])["first_sound_after_run_start_s"] == 0.467
    assert json.loads(r0["warnings"]) == [] and json.loads(r1["warnings"]) == []    # nothing is missing
    assert r1["stream_start_s"] == pytest.approx(1.467) and r1["start_utc"] == "2026-12-11T00:00:01.467000Z"
    assert "first_sound_after_run_start_s" not in json.loads(r1["validation_detail"])
    led.close()


def test_the_listed_start_stays_where_the_files_time_stamps_do_not_account_for_it(tmp_path: Path) -> None:
    """Time stamps on another timeline than the list (a leap of the camera's time labels taken out of the listed
    times) are not used to move the start."""
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    rid = _run(led)
    led.insert_segment(camera_id="CAM01", run_id=rid, seq=0, rel_path=f"CAM01/{rid}/seg_000000.ts")
    _write(cfg, rid, "aud_000000.mka", make_mka([(t + 7200_000, d) for t, d in packets(0, 50)]))
    fin.process_audio(AudioJob(rid, "aud_000000.mka", "closed", 0.0, 1.0))
    (r0,) = [dict(r) for r in led.run_audio_files(rid)]
    assert r0["stream_start_s"] == 0.0 and r0["start_utc"] == "2026-12-11T00:00:00.000000Z"
    assert "first_sound_after_run_start_s" not in json.loads(r0["validation_detail"])
    led.close()

def test_l16_is_sealed_with_the_hash_of_its_raw_samples(tmp_path: Path) -> None:
    """L16 as the deployed camera sends it: codec pcm_s16be, 16000 Hz; payload_sha256 is the SHA-256 of the
    big-endian samples exactly as received; sound missing between two files is given in samples too."""
    import hashlib

    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    rid = _run(led)
    led.insert_segment(camera_id="CAM01", run_id=rid, seq=0, rel_path=f"CAM01/{rid}/seg_000000.ts")
    pk0 = l16_packets(0, 50)
    pk1 = [(t + 1250, d) for t, d in l16_packets(50 * 640 + 250 * 32, 50)]      # 0.25 s (4000 samples) not sent
    _write(cfg, rid, "aud_000000.mka", make_mka(pk0, rate=16000, pcm_id="A_PCM/INT/BIG"))
    _write(cfg, rid, "aud_000001.mka", make_mka(pk1, rate=16000, pcm_id="A_PCM/INT/BIG"))
    fin.process_audio(AudioJob(rid, "aud_000000.mka", "closed", 0.0, 1.0))
    fin.process_audio(AudioJob(rid, "aud_000001.mka", "closed", 1.25, 2.25))
    r0, r1 = [dict(r) for r in led.run_audio_files(rid)]
    assert (r0["codec"], r0["sample_rate"], r0["channels"], r0["block_count"], r0["payload_bytes"]) == \
        ("pcm_s16be", 16000, 1, 50, 32000)
    assert r0["payload_sha256"] == hashlib.sha256(pcm.generate(2)[:32000]).hexdigest()
    assert r0["duration_s"] == 1.0 and json.loads(r0["warnings"]) == []
    d1 = json.loads(r1["validation_detail"])
    assert (d1["after_previous_file_s"], d1["after_previous_file_samples"], d1["samples"]) == (0.25, 4000, 16000)
    assert json.loads(r1["warnings"]) == ["audio_missing_before_start"]
    rep = lc.verify_ledger(cfg.data_path / "sentinel.db", spool_path=cfg.spool_path, check_files=True)
    assert rep.ok and rep.files_checked == 2, rep.render_text()


@pytest.mark.skipif(__import__("shutil").which("ffmpeg") is None, reason="FFmpeg not on PATH")
def test_ffmpeg_keeps_l16_byte_for_byte_with_the_recorders_options(tmp_path: Path) -> None:
    """The FFmpeg in use copies 16-bit big-endian PCM into the recorder's segmented Matroska unchanged: the
    Matroska reader gives back exactly the generated bytes, as A_PCM/INT/BIG, 16 bits, 16000 Hz, mono."""
    import shutil
    import subprocess

    from conftest import tools_for_tests

    ffmpeg = tools_for_tests().get("ffmpeg") or shutil.which("ffmpeg")
    raw = tmp_path / "in.raw"
    raw.write_bytes(pcm.generate(5))
    cp = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "s16be", "-ar", "16000", "-ac", "1",
                         "-i", str(raw), "-map", "0:a:0?", "-c:a", "copy", "-f", "segment", "-segment_format",
                         "matroska", "-segment_format_options", AUDIO_MUX_OPTIONS, "-segment_time", "2",
                         "-reset_timestamps", "0", str(tmp_path / "aud_%06d.mka")], capture_output=True, timeout=60)
    assert cp.returncode == 0, cp.stderr[-500:]
    infos = [mka.read_file(f) for f in sorted(tmp_path.glob("aud_*.mka"))]
    assert len(infos) >= 2
    assert {(i.codec_id, i.codec, i.bit_depth, i.sample_rate, i.channels) for i in infos} == \
        {("A_PCM/INT/BIG", "pcm_s16be", 16, 16000.0, 1)}
    assert b"".join(i.payload for i in infos) == raw.read_bytes()
    assert all(native_audio.inspect(f).warnings() == [] for f in sorted(tmp_path.glob("aud_*.mka")))


def test_an_unreadable_file_is_kept_as_corrupt_and_said(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    rid = _run(led, anchor=None)
    _write(cfg, rid, "aud_000000.mka", b"")                    # killed before FFmpeg wrote anything
    fin.process_audio(AudioJob(rid, "aud_000000.mka", "interrupted"))
    row = led.run_audio_files(rid)[0]
    assert row["state"] == "CORRUPT" and row["segment_id"] is None and row["start_utc"] is None
    assert row["sha256"] == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert led.query("SELECT 1 FROM events WHERE code='audio_file_unreadable'")


def test_startup_recovery_seals_native_sound_left_by_a_crash(tmp_path: Path) -> None:
    from sentinel.recorder.recovery import Recovery

    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    rid = _run(led, ended=False)                               # the service died while it recorded
    _write(cfg, rid, "aud_000000.mka", make_mka(packets(0, 50)))
    _write(cfg, rid, "aud_000001.mka", make_mka(packets(8000, 20), unknown=True)[:-7])
    (cfg.spool_path / "CAM01" / rid / "audio.csv").write_text("aud_000000.mka,0.000000,1.000000\n", "ascii")
    rep = Recovery(cfg, led, fin, stability_wait_s=0.0).run()
    assert rep.audio_submitted == 2 and rep.runs_closed == 1
    while fin.pending():
        fin._run_job(fin._q.get())
    rows = led.run_audio_files(rid)
    assert [(r["seq"], r["state"]) for r in rows] == [(0, "FINALIZED"), (1, "INTERRUPTED")]
    assert rows[1]["stream_start_s"] == 1.0
    assert Recovery(cfg, led, fin, stability_wait_s=0.0).run().audio_submitted == 0     # once only


# ---------------------------------------------------------------------- chain format 2
def _sealed_log(tmp_path: Path) -> tuple[Any, Ledger, Path, str]:
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    rid = _run(led)
    led.insert_segment(camera_id="CAM01", run_id=rid, seq=0, rel_path=f"CAM01/{rid}/seg_000000.ts")
    p = _write(cfg, rid, "aud_000000.mka", make_mka(packets(0, 50)))
    audio_id = fin.process_audio(AudioJob(rid, "aud_000000.mka", "closed", 0.0, 1.0))
    assert audio_id
    return cfg, led, p, audio_id


def _records(db: Path) -> list[dict[str, Any]]:
    c = sqlite3.connect(db)
    try:
        return [json.loads(r[0]) for r in c.execute("SELECT record FROM ledger_chain ORDER BY seq")]
    finally:
        c.close()


def test_only_entries_for_native_sound_are_format_2(tmp_path: Path) -> None:
    cfg, led, _p, _ = _sealed_log(tmp_path)
    led.add_event("info", "test", "x", "after the sound file")
    recs = _records(cfg.data_path / "sentinel.db")
    assert {r["v"] for r in recs if r["table"] == "audio_files"} == {2}
    assert {r["v"] for r in recs if r["table"] != "audio_files"} == {1}         # genesis, runs, events: as before
    assert lc.entry_format("audio_files") == 2 and lc.entry_format(None) == 1 and lc.entry_format("segments") == 1
    rep = lc.verify_ledger(cfg.data_path / "sentinel.db")
    assert rep.ok and not rep.unconfirmed and not rep.faults, rep.render_text()
    # A log in which no native sound was recorded has only format-1 entries, as before chain format 2.
    other = make_config(tmp_path / "plain")
    plain = Ledger(other.data_path / "sentinel.db")
    _run(plain)
    plain.add_event("info", "test", "x", "y")
    plain.close()
    assert {r["v"] for r in _records(other.data_path / "sentinel.db")} == {1}


def _append(db: Path, kind: str, table: str | None, key: str | None, data: Any, v: int | None = None) -> int:
    c = sqlite3.connect(db)
    try:
        seq, prev = c.execute("SELECT seq, entry_hash FROM ledger_chain ORDER BY seq DESC LIMIT 1").fetchone()
        seq += 1
        rec = lc.make_record(seq, "2026-12-11T00:00:09.000000Z", kind, table, key, lc.canonical_json(data), v)
        c.execute("INSERT INTO ledger_chain(seq, kind, ref_table, ref_key, record, prev_hash, entry_hash) VALUES "
                  "(?,?,?,?,?,?,?)", (seq, kind, table, key, rec, prev, lc.entry_hash(prev, rec)))
        c.commit()
        return int(seq)
    finally:
        c.close()


def test_format_marks_that_do_not_fit_the_entry_are_reported(tmp_path: Path) -> None:
    cfg, led, _p, audio_id = _sealed_log(tmp_path)
    db = cfg.data_path / "sentinel.db"
    led.close()
    row = sqlite3.connect(db)
    row.row_factory = sqlite3.Row
    snap = lc.projection("audio_files", row.execute("SELECT * FROM audio_files").fetchone())
    row.close()
    # a native sound entry marked format 1 (format 1 knows no such table) ...
    pos = _append(db, "audio_updated", "audio_files", audio_id, snap, v=1)
    rep = lc.verify_ledger(db)
    assert not rep.ok and rep.first is not None and (rep.first.code, rep.first.position) == ("illegal_entry", pos)
    assert "chain format 1" in rep.first.message


def test_an_event_marked_format_2_is_reported(tmp_path: Path) -> None:
    cfg, led, _p, _ = _sealed_log(tmp_path)
    db = cfg.data_path / "sentinel.db"
    led.close()
    ev = {"event_id": 999, "ts_utc": "x", "severity": "info", "category": "c", "code": "c", "message": "m",
          "detail": None}
    pos = _append(db, "event", "events", "999", ev, v=2)
    first = lc.verify_ledger(db).first
    assert first is not None and (first.code, first.position) == ("illegal_entry", pos)


def test_an_unknown_format_is_not_read(tmp_path: Path) -> None:
    cfg, led, _p, _ = _sealed_log(tmp_path)
    db = cfg.data_path / "sentinel.db"
    led.close()
    pos = _append(db, "event", "events", "999", {}, v=3)
    first = lc.verify_ledger(db).first
    assert first is not None and (first.code, first.position) == ("entry_unreadable", pos)


def test_changes_to_a_native_sound_record_are_found(tmp_path: Path) -> None:
    cfg, led, p, audio_id = _sealed_log(tmp_path)
    db = cfg.data_path / "sentinel.db"
    # the retention rule's removal is the one change the recorder makes
    with led.tx() as c:
        c.execute("INSERT INTO retention_deletions(segment_id, state, rel_path, sha256, archive_copies, reason, "
                  "decided_utc) SELECT segment_id, 'DONE', rel_path, 'x', '[]', 'test', 'now' FROM segments")
        led.chain_insert(c, "retention_deletions", c.execute("SELECT MAX(deletion_id) FROM retention_deletions"
                                                             ).fetchone()[0])
        seg = c.execute("SELECT segment_id FROM segments").fetchone()[0]
        assert led.mark_audio_removed_in(c, seg, "2026-12-11T01:00:00.000000Z") == [led.audio_by_path(
            str(p.relative_to(cfg.spool_path)).replace("\\", "/"))["rel_path"]]
    assert [k["kind"] for k in led.query("SELECT kind FROM ledger_chain WHERE ref_table='audio_files'")] == \
        ["audio_sealed", "audio_updated"]
    p.chmod(0o666)
    p.unlink()
    rep = lc.verify_ledger(db, spool_path=cfg.spool_path, check_files=True)
    assert rep.ok and rep.files_removed_by_retention == 1, rep.render_text()
    led.close()
    # changed in the database: found
    c = sqlite3.connect(db)
    c.execute("UPDATE audio_files SET sha256='00'")
    c.commit()
    c.close()
    first = lc.verify_ledger(db).first
    assert first is not None and first.code == "record_altered" and "native sound file" in first.message
    # changed with a well-formed appended entry: a change the recorder never makes
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    snap = lc.projection("audio_files", c.execute("SELECT * FROM audio_files").fetchone())
    c.close()
    pos = _append(db, "audio_updated", "audio_files", audio_id, snap)
    codes = {(f.code, f.position) for f in lc.verify_ledger(db).findings}
    assert ("illegal_change", pos) in codes


def test_a_changed_or_missing_native_sound_file_is_found(tmp_path: Path) -> None:
    cfg, led, p, _ = _sealed_log(tmp_path)
    db = cfg.data_path / "sentinel.db"
    led.close()
    p.chmod(0o666)
    data = bytearray(p.read_bytes())
    data[-10] ^= 1
    p.write_bytes(bytes(data))
    first = lc.verify_ledger(db, spool_path=cfg.spool_path, check_files=True).first
    assert first is not None and first.code == "file_altered" and "aud_000000.mka" in first.message
    p.unlink()
    first = lc.verify_ledger(db, spool_path=cfg.spool_path, check_files=True).first
    assert first is not None and first.code == "file_missing"


def test_rows_removed_or_added_outside_the_recorder_are_found(tmp_path: Path) -> None:
    cfg, led, _p, audio_id = _sealed_log(tmp_path)
    db = cfg.data_path / "sentinel.db"
    led.close()
    c = sqlite3.connect(db)
    c.execute("INSERT INTO audio_files SELECT 'forged', camera_id, run_id, seq + 1, rel_path || '.x', segment_id, "
              "state, codec, sample_rate, channels, stream_start_s, stream_end_s, start_utc, end_utc, time_source, "
              "duration_s, block_count, payload_bytes, payload_sha256, size_bytes, sha256, interrupted, warnings, "
              "validation_detail, sealed_utc, created_utc, local_deleted_utc FROM audio_files")
    c.commit()
    assert "record_unlogged" in {f.code for f in lc.verify_ledger(db).findings}
    c.execute("DELETE FROM audio_files WHERE audio_id=?", (audio_id,))
    c.commit()
    c.close()
    assert "record_deleted" in {f.code for f in lc.verify_ledger(db).findings}


def test_a_log_from_before_format_2_has_no_native_sound_table_and_still_verifies(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    _run(led)
    led.close()
    c = sqlite3.connect(cfg.data_path / "sentinel.db")
    c.execute("DROP TABLE audio_files")                         # as a 0.3.32 log, which never had it
    c.commit()
    c.close()
    rep = lc.verify_ledger(cfg.data_path / "sentinel.db")
    assert rep.ok and not rep.unconfirmed and any("native sound file table" in n for n in rep.notes)


# ---------------------------------------------------------------------- the independent verifier (docs/13)
def test_the_independent_verifier_reads_format_2_and_agrees_with_sentinel(tmp_path: Path) -> None:
    """tools/sentinel_verify.py, written from docs/12, reaches Sentinel's result on a log with native sound: as it
    is, with a native sound record changed, and with a format mark that does not fit."""
    from test_independent_verifier import assert_ledgers_agree, verify

    cfg, led, _p, audio_id = _sealed_log(tmp_path)
    db = cfg.data_path / "sentinel.db"
    led.close()
    code, _rep, doc = assert_ledgers_agree(db)
    assert code == 0 and doc["head"]["seq"] == len(_records(db)) - 1
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    snap = lc.projection("audio_files", c.execute("SELECT * FROM audio_files").fetchone())
    c.close()
    pos = _append(db, "audio_updated", "audio_files", audio_id, snap, v=1)
    code, rep, doc = assert_ledgers_agree(db)
    assert code == 1 and rep.first.position == pos and "illegal_entry" in {p["code"] for p in doc["problems"]}
    # A copy whose sound record was changed in the database
    cfg2, led2, _p2, _ = _sealed_log(tmp_path / "second")
    db2 = cfg2.data_path / "sentinel.db"
    led2.close()
    c = sqlite3.connect(db2)
    c.execute("UPDATE audio_files SET payload_sha256='00'")
    c.commit()
    c.close()
    code, _rep, doc = assert_ledgers_agree(db2)
    assert code == 1 and "record_altered" in {p["code"] for p in doc["problems"]}
    assert verify("ledger", db2)[1]["problems"][0]["message"].count("native sound file") == 1


# ---------------------------------------------------------------------- archive drives and the retention rule
def _sound_for(cfg: Any, led: Ledger, run_id: str, seqs: list[int]) -> list[str]:
    """Native sound files numbered ``seqs`` in a synthetic run, sealed by the finaliser as the recorder seals
    them (each goes with the run's video file of the same number, else the last one before it)."""
    fin = Finalizer(cfg, led, get_platform(), None, None)      # type: ignore[arg-type]
    out = []
    for seq in seqs:
        name = f"aud_{seq:06d}.mka"
        (cfg.spool_path / led.get_run(run_id)["directory"] / name).write_bytes(make_mka(packets(800 * seq, 40)))
        out.append(fin.process_audio(AudioJob(run_id, name, "closed", 0.8 * seq, 0.8 * seq + 0.8)))
    return out


def test_native_sound_is_archived_listed_and_removed_with_its_video(tmp_path: Path) -> None:
    from archive_helpers import SwitchLocator, check_drive, claimed, drain, make_drive
    from sentinel.archive import layout
    from test_retention_units import Env, archive_then_remove_drive

    env = Env(tmp_path, retention={"floor_free_gb": 10 * 1_000_000 / (1024 ** 3)})
    try:
        ids = env.segments(4)
        run_id = env.ledger.get_segment(ids[0])["run_id"]
        # sound files 0..3 go with video files 0..3; sound file 4 (FFmpeg cut the sound once more than the
        # video before the run ended) goes with video file 3 too
        audio = _sound_for(env.cfg, env.ledger, run_id, [0, 1, 2, 3, 4])
        segs_of = {r["audio_id"]: r["segment_id"] for r in env.ledger.query("SELECT * FROM audio_files")}
        assert [segs_of[a] for a in audio] == [ids[0], ids[1], ids[2], ids[3], ids[3]]
        did = archive_then_remove_drive(env)
        root = tmp_path / "archive_A"
        copies = env.ledger.query("SELECT * FROM archive_copies WHERE kind='audio' AND state='VERIFIED'")
        assert len(copies) == len(audio) == 5
        for c in copies:
            assert c["path"].startswith("Sentinel/CAM01/Sound/") and c["path"].endswith(".mka")
            assert sha256_file(root / c["path"])[0] == c["sha256"]
        check_drive(root, env.ledger, did)
        index = json.loads((root / layout.index_files("CAM01")["json"]).read_text("utf-8"))
        sound = [e for e in index["copies"] if e["kind"] == "audio"]
        assert len(sound) == 5 and {e["codec"] for e in sound} == {"pcm_mulaw"}
        assert {e["audio_id"] for e in sound} == set(audio) and all(e["segment_id"] == segs_of[e["audio_id"]]
                                                                     for e in sound)
        sums = (root / layout.index_files("CAM01")["sums"]).read_text("utf-8")
        assert all(f"{c['sha256']}  {c['path']}" in sums for c in copies)
        journal = (root / layout.index_files("CAM01")["journal"]).read_text("utf-8")
        assert journal.count(",audio,") == 5
        # the independent verifier checks the drive with the sound files on it
        from test_independent_verifier import verify
        code, doc = verify("drive", root)
        assert code == 0, doc["problems"]

        # A sound file sealed after the drive left (number 5: with video file 3) is not archived: video file 3
        # and its sound stay on this computer.
        late_id = _sound_for(env.cfg, env.ledger, run_id, [5])[0]
        late = env.cfg.spool_path / env.ledger.query("SELECT rel_path FROM audio_files WHERE audio_id=?",
                                                     (late_id,))[0][0]
        rep = env.manager(base_free=0).run_once()
        assert env.deleted() == ids[:3] and rep.skipped.get("audio_not_archived") == 1
        gone = env.ledger.query("SELECT * FROM audio_files WHERE local_deleted_utc IS NOT NULL")
        assert {r["audio_id"] for r in gone} == set(audio[:3])
        assert all(not (env.cfg.spool_path / r["rel_path"]).exists() for r in gone)
        assert (env.cfg.spool_path / env.ledger.get_segment(ids[3])["rel_path"]).exists() and late.exists()
        decided = [json.loads(r["archive_copies"]) for r in env.ledger.query(
            "SELECT archive_copies FROM retention_deletions ORDER BY deletion_id")]
        assert [sum(1 for c in d if c["sha256"] in {x["sha256"] for x in copies}) for d in decided] == [1, 1, 1]
        assert claimed(env.ledger, did)
        rep2 = lc.verify_ledger(env.cfg.data_path / "sentinel.db", spool_path=env.cfg.spool_path, check_files=True)
        assert rep2.ok and rep2.files_removed_by_retention == 3 + 3, rep2.render_text()
        kinds = [r["kind"] for r in env.ledger.query("SELECT kind FROM ledger_chain WHERE ref_table='audio_files'")]
        assert kinds.count("audio_updated") == 3 and kinds.count("audio_sealed") == 6
    finally:
        env.close()


def test_the_native_output_is_left_out_for_a_camera_without_sound(tmp_path: Path,
                                                                    monkeypatch: Any) -> None:
    """FFmpeg will not start an output with nothing in it, which would stop the video too: the recorder asks the
    camera once before its first run with sound."""
    from types import SimpleNamespace

    from sentinel.recorder import audio as audio_mod
    from sentinel.recorder.supervisor import RecordingSupervisor

    sup = RecordingSupervisor.__new__(RecordingSupervisor)
    sup.cfg = make_config(tmp_path, camera={"include_audio": True})
    sup.platform = SimpleNamespace(low_priority_popen_kwargs=lambda: {})
    sup._input_url = "rtsp://192.0.2.5/s"
    sup._native_ok, sup._native_probed = True, False
    answers: list[Any] = [{"video": True, "codec": None}]
    monkeypatch.setattr(audio_mod, "camera_streams", lambda *a, **k: answers[0])
    sup._probe_native()
    assert sup._native_probed and sup._native_ok is False
    sup._native_ok, answers[0] = True, None                     # no answer: assumed to send sound
    sup._probe_native()
    assert sup._native_ok is True
    sup._native_ok, answers[0] = True, {"video": True, "codec": "pcm_alaw"}
    sup._probe_native()
    assert sup._native_ok is True


# ---------------------------------------------------------------------- the setting [camera] native_audio (2026-12-12)
def test_native_audio_setting_defaults_on_and_off_gives_the_0333_command(tmp_path: Path) -> None:
    from sentinel.config import ConfigError

    on = make_config(tmp_path, camera={"include_audio": True})
    off = make_config(tmp_path, camera={"include_audio": True, "native_audio": False})
    assert on.camera.native_audio is True and off.camera.native_audio is False
    assert make_config(tmp_path).camera.native_audio is True              # sound off: nothing is kept anyway
    with pytest.raises(ConfigError):
        make_config(tmp_path, camera={"include_audio": True, "native_audio": "yes"})
    run = tmp_path / "run"
    argv_off = build_record_argv(off, "rtsp://192.0.2.5/s", run)
    assert argv_off == build_record_argv(on, "rtsp://192.0.2.5/s", run, native=False)
    assert argv_off[-1] == str(run / "seg_%06d.ts") and "matroska" not in argv_off and "-c:a" in argv_off
    assert "-c:a aac -b:a 96k" in " ".join(argv_off)
    assert build_record_argv(on, "rtsp://192.0.2.5/s", run)[-1] == str(run / "aud_%06d.mka")


def test_storage_rate_counts_the_native_sound(tmp_path: Path) -> None:
    from sentinel.archive.ledger import ArchiveLedger
    from sentinel.storage.monitor import DiskUsage, StorageMonitor

    mon = StorageMonitor(tmp_path, 0.0, 0.0, disk_usage=lambda _p: DiskUsage(10**12, 0, 10**12))
    mon.record_segment(3_600_000, 3600.0)                     # 1000 bytes a second of video
    mon.record_companion(32000 * 3600)                        # and its hour of L16 sound
    assert mon.rate() == pytest.approx(1000 + 32000)
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, get_platform(), mon, None)      # type: ignore[arg-type]
    rid = _run(led)
    sid = led.insert_segment(camera_id="CAM01", run_id=rid, seq=0, rel_path=f"CAM01/{rid}/seg_000000.ts")
    with led.tx() as c:
        c.execute("UPDATE segments SET state='FINALIZED', size_bytes=1000, duration_s=1.0, sealed_utc=? WHERE "
                  "segment_id=?", (__import__("sentinel.clock", fromlist=["iso_utc"]).iso_utc(
                      __import__("time").time()), sid))
    _write(cfg, rid, "aud_000000.mka", make_mka(l16_packets(0, 50), rate=16000, pcm_id="A_PCM/INT/BIG"))
    before = mon.rate()
    fin.process_audio(AudioJob(rid, "aud_000000.mka", "closed", 0.0, 1.0))
    assert mon.rate() > before                                 # the sealed sound file counts in the time left
    size = led.run_audio_files(rid)[0]["size_bytes"]
    assert ArchiveLedger(led, "CAM01").recording_rate() == pytest.approx(1000 + size)


def test_native_sound_label_gives_the_storage_from_the_cameras_format() -> None:
    pytest.importorskip("PySide6")
    from sentinel.gui.app.settings_pages import native_sound_label

    assert native_sound_label(None).endswith("uses about 115 MB per hour for 16 kHz sound)")
    assert "about 115 MB per hour for this camera's 16 kHz sound" in native_sound_label(
        {"codec": "pcm_s16be", "sample_rate": 16000, "channels": 1})
    assert "about 29 MB per hour for this camera's 8 kHz sound" in native_sound_label(
        {"codec": "pcm_mulaw", "sample_rate": 8000, "channels": 1})
    assert "16 kHz sound)" in native_sound_label({"codec": "aac", "sample_rate": 48000, "channels": 2})
    assert native_audio.sound_bytes_per_second({"codec": "pcm_s16be", "sample_rate": "16000", "channels": 1}) == 32000
