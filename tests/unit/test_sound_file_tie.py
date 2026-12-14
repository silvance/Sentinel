"""Validation observation O-2 (2026-12-14): which video file a sound file is tied to depended on timing.

A native sound file is tied to the run's video file of the same number (``native_audio.associated_segment``) when it
is sealed. FFmpeg writes the sound output at once and the video output a moment later, so a sound file could be
listed as closed before the video file of its number existed; sealed then, it was tied to the video file before,
and the video file of its number had no sound file: the export said for it that the camera's own sound was not
kept. Seen in ``test_review_drive_videos_have_the_sound`` (2-second files), about once in 25 runs.

These tests run the real supervisor loop against a stand-in for FFmpeg that writes its two outputs in that order,
so the timing is exact and no camera is needed.

Not removed by that: a run that ends just after a video file began, before the sound file of the same number did,
leaves that last video file without a sound file of its own. The export then names the sound files that cover its
time instead of saying the camera's own sound was not kept (second half of this file).
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from test_audio_disclosure import CAM_L16, _builder, _items, _seg

from conftest import make_config
from sentinel.clock import iso_utc
from sentinel.db import Ledger
from sentinel.export.ledger import ExportLedger
from sentinel.export.manifest import ManifestBuilder
from sentinel.export.planner import Planner
from sentinel.models import RunEndReason, SegmentState
from sentinel.recorder import audio
from sentinel.platform import get_platform
from sentinel.recorder import native_audio
from sentinel.recorder import supervisor as supervisor_mod
from sentinel.recorder.native_audio import AudioJob
from sentinel.recorder.supervisor import RecordingSupervisor

# Stand-in for FFmpeg with the two outputs of ffmpeg_cmd.build_record_argv (the last argument is the sound files'
# pattern, in the run's folder). Sound files close every 0.6 s. The video output is late: video file 1 closes, and
# video file 2 begins, 0.7 s after sound file 2 has closed (FAKE_MODE "late"), or never (FAKE_MODE "never").
FAKE_FFMPEG = r'''
import os, sys, threading, time
run_dir = os.path.dirname(sys.argv[-1])
mode = os.environ.get("FAKE_MODE", "late")
quit_ = threading.Event()
def stdin():
    while True:
        b = sys.stdin.buffer.read(1)
        if not b or b == b"q":
            quit_.set()
            return
threading.Thread(target=stdin, daemon=True).start()
def report(t, end=False):
    sys.stdout.write(f"frame={int(t * 15)}\nout_time_us={int(t * 1e6)}\nprogress={'end' if end else 'continue'}\n")
    sys.stdout.flush()
def grow(name):
    with open(os.path.join(run_dir, name), "ab") as f:
        f.write(b"\x47" + b"\x00" * 187)
def listed(list_name, name, start, end):
    with open(os.path.join(run_dir, list_name), "a", newline="") as f:
        f.write(f"{name},{start:.6f},{end:.6f}\n")
steps = [
    (0.6, lambda: (listed("segments.csv", "seg_000000.ts", 0.0, 0.6), grow("seg_000001.ts"),
                   listed("audio.csv", "aud_000000.mka", 0.0, 0.6), grow("aud_000001.mka"))),
    (1.2, lambda: (listed("audio.csv", "aud_000001.mka", 0.6, 1.2), grow("aud_000002.mka"))),
    (1.8, lambda: (listed("audio.csv", "aud_000002.mka", 1.2, 1.8), grow("aud_000003.mka"))),
]
if mode == "late":
    steps.append((2.5, lambda: (listed("segments.csv", "seg_000001.ts", 0.6, 2.5), grow("seg_000002.ts"))))
else:
    steps.append((2.6, lambda: (listed("audio.csv", "aud_000003.mka", 1.8, 2.6), grow("aud_000004.mka"))))
grow("seg_000000.ts")
grow("aud_000000.mka")
t0 = time.monotonic()
while not quit_.is_set():
    t = time.monotonic() - t0
    while steps and t >= steps[0][0]:
        steps.pop(0)[1]()
    report(t)
    quit_.wait(0.05)
report(time.monotonic() - t0, end=True)
'''


class _Finalizer:
    """Notes, for each sound file when it is first handed over to be sealed, the video file it would be tied to
    at that moment (the finaliser seals it right away) and whether FFmpeg was still running."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.sup: RecordingSupervisor | None = None
        self.tied: dict[str, tuple[int | None, bool]] = {}

    def submit(self, job: object) -> None:
        if not isinstance(job, AudioJob) or job.filename in self.tied:
            return
        m = native_audio.AUDIO_RE.match(job.filename)
        assert m and self.sup is not None
        seg_id = native_audio.associated_segment(self.ledger, job.run_id, int(m.group(1)))
        rows = self.ledger.query("SELECT seq FROM segments WHERE segment_id=?", (seg_id,)) if seg_id else []
        with self.sup.live.lock:
            running = self.sup.live.ffmpeg_running
        self.tied[job.filename] = (int(rows[0]["seq"]) if rows else None, running)


class _Storage:
    def sample(self) -> SimpleNamespace:
        return SimpleNamespace(level=SimpleNamespace(value="ok"), free_bytes=10**12)


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, stop_after_s: float
         ) -> dict[str, tuple[int | None, bool]]:
    script = tmp_path / "fake_ffmpeg.py"
    script.write_text(FAKE_FFMPEG, "utf-8")
    real_popen = subprocess.Popen

    def popen(argv: list[str], **kw: object) -> subprocess.Popen[bytes]:
        return real_popen([sys.executable, str(script), *argv[1:]], **kw)   # type: ignore[call-overload]

    monkeypatch.setattr(supervisor_mod.subprocess, "Popen", popen)
    monkeypatch.setenv("FAKE_MODE", mode)
    cfg = make_config(tmp_path, camera={"include_audio": True})
    cfg.spool_path.mkdir(parents=True, exist_ok=True)
    cfg.data_path.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(cfg.data_path / "sentinel.db")
    try:
        stop = threading.Event()
        fin = _Finalizer(ledger)
        sup = RecordingSupervisor(cfg, ledger, get_platform(), _Storage(), fin,  # type: ignore[arg-type]
                                  cfg.camera.url, stop)
        fin.sup = sup
        sup._native_probed, sup._native_ok = True, True      # the camera sends sound: no probe of a real camera
        sup.cam_dir.mkdir(parents=True, exist_ok=True)
        timer = threading.Timer(stop_after_s, stop.set)
        timer.daemon = True
        timer.start()
        outcome = sup.run_once()
        assert outcome.reason is RunEndReason.GRACEFUL_STOP, outcome
        assert "aud_%06d.mka" in ledger.query("SELECT command_redacted c FROM recording_runs")[0]["c"]
        return fin.tied
    finally:
        ledger.close()


def test_a_sound_file_waits_for_the_video_file_of_its_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sound file 2 is listed as closed 0.7 s before video file 2 exists. It is sealed only once video file 2 is in
    the recording log, and tied to it (before the fix: sealed at once and tied to video file 1)."""
    tied = _run(tmp_path, monkeypatch, "late", 3.6)
    assert tied["aud_000000.mka"] == (0, True) and tied["aud_000001.mka"] == (1, True)
    assert tied["aud_000002.mka"] == (2, True), tied
    assert tied["aud_000003.mka"] == (2, False), tied      # cut off by the stop: sealed at the run's end


def test_the_wait_ends_when_the_next_sound_file_has_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The video file of its number never comes while the run goes on: the sound file is sealed when the next sound
    file has closed too (tied to the run's last video file before it), not left unsealed until the run ends."""
    tied = _run(tmp_path, monkeypatch, "never", 3.6)
    assert tied["aud_000002.mka"] == (1, True), tied
    assert tied["aud_000003.mka"] == (1, False) and tied["aud_000004.mka"] == (1, False), tied


def test_the_rule_for_sealing_a_closed_sound_file() -> None:
    assert native_audio.tie_is_settled(2, [0, 1, 2], 0)            # the video file of its number is there
    assert native_audio.tie_is_settled(2, [0, 3], 0)               # a later one is: its own will not come
    assert not native_audio.tie_is_settled(2, [0, 1], 0)           # not yet
    assert not native_audio.tie_is_settled(0, [], 0)
    assert native_audio.tie_is_settled(2, [0, 1], 1)               # the next sound file has closed too


# ---------------------------------------------------------------------- a video file without its own sound file
def _u(t: float) -> str:
    return iso_utc(1_800_000_000 + t)


def _log(tmp_path: Path, sound: list[tuple[int, int, float, float]]) -> tuple[Ledger, Path, list[str]]:
    """One run: video file 0 (0 to 10 s) and a last, short video file 1 (10 to 10.4 s), both with sound.
    ``sound``: the run's sealed sound files as (number, number of the video file it goes with, start, end)."""
    spool = tmp_path / "spool"
    led = Ledger(tmp_path / "data" / "sentinel.db")
    led.create_run(run_id="R1", camera_id="CAM01", directory="CAM01/R1", launched_utc=_u(0), launch_mono=1.0,
                   display_timezone="UTC", app_version="t")
    (spool / "CAM01/R1").mkdir(parents=True)
    segs = []
    for seq, (a, b) in enumerate([(0.0, 10.0), (10.0, 10.4)]):
        rel = f"CAM01/R1/seg_{seq:06d}.ts"
        (spool / rel).write_bytes(b"x")
        seg = led.insert_segment(camera_id="CAM01", run_id="R1", seq=seq, rel_path=rel)
        led.transition(seg, SegmentState.CLOSED, start_utc=_u(a), end_utc=_u(b), time_source="run_anchor",
                       stream_start_s=a, stream_end_s=b)
        led.seal(seg, SegmentState.FINALIZED,
                 dict(sha256=f"{seq:02d}" * 32, size_bytes=1, duration_s=b - a, sealed_utc=_u(b + 1),
                      validation_detail=json.dumps({"audio": {"codec": "aac", "sample_rate": 16000, "channels": 1}})),
                 [], None, [])
        segs.append(seg)
    for seq, goes_with, a, b in sound:
        rel = f"CAM01/R1/aud_{seq:06d}.mka"
        (spool / rel).write_bytes(b"sound")
        led.seal_audio({"camera_id": "CAM01", "run_id": "R1", "seq": seq, "segment_id": segs[goes_with],
                        "rel_path": rel, "state": "FINALIZED", "codec": "pcm_s16be", "sample_rate": 16000,
                        "channels": 1, "stream_start_s": a, "stream_end_s": b, "start_utc": _u(a), "end_utc": _u(b),
                        "size_bytes": 5, "sha256": f"a{seq}" * 32, "sealed_utc": _u(b + 1)}, [])
    ExportLedger(led)
    return led, spool, segs


def test_the_plan_names_the_sound_files_that_cover_a_video_file_without_its_own(tmp_path: Path) -> None:
    """The run ended 0.4 s into video file 1, before sound file 1 began: sound file 0 (which goes with video file 0)
    holds the sound up to the end. The plan freezes that for video file 1; video file 0 has its own and gets no note."""
    led, spool, segs = _log(tmp_path, [(0, 0, 0.0, 10.4)])
    try:
        plan = Planner(led, spool, "CAM01", ZoneInfo("UTC")).plan("DRIVE-1", None, 10 ** 12)
        assert plan is not None
        assert "native_sound_elsewhere" not in plan.segments[segs[0]]
        other = plan.segments[segs[1]]["native_sound_elsewhere"]
        assert other == {"files": [{"audio_id": other["files"][0]["audio_id"], "file": "aud_000000.mka",
                                    "sha256": "a0" * 32, "goes_with_segment_id": segs[0]}]}
        assert json.loads(json.dumps(plan.segments)) == plan.segments          # it is stored with the plan as JSON
    finally:
        led.close()


def test_the_plan_lists_only_sound_files_that_cover_the_video_files_time(tmp_path: Path) -> None:
    """Sound stopped arriving at 6 s: no sound file covers video file 1. The note is there (the run kept the
    camera's sound) and lists none. A run without native sound files gets no note at all."""
    led, spool, segs = _log(tmp_path, [(0, 0, 0.0, 6.0)])
    try:
        plan = Planner(led, spool, "CAM01", ZoneInfo("UTC")).plan("DRIVE-1", None, 10 ** 12)
        assert plan is not None and plan.segments[segs[1]]["native_sound_elsewhere"] == {"files": []}
    finally:
        led.close()
    led, spool, segs = _log(tmp_path / "second", [])
    try:
        plan = Planner(led, spool, "CAM01", ZoneInfo("UTC")).plan("DRIVE-1", None, 10 ** 12)
        assert plan is not None and all("native_sound_elsewhere" not in d for d in plan.segments.values())
    finally:
        led.close()


SRC = {"converted_by_recorder": True, "audio_format": "aac", "camera_sound": CAM_L16,
       "camera_words": audio.camera_words(CAM_L16), "recorded_in_log": True}
FIRST = ("The sound is a lossy AAC listening copy that the recorder made from the camera's sound, which the camera "
         "sent as L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, 16 bits per sample.")
KEPT = ("The camera's own sound was kept for this recording run, unchanged, in sound files (.mka) sealed with their "
        "own SHA-256. None of them goes with the recording file Originals/S2.ts, because sound files and video "
        "files are cut at different moments.")


def _export(elsewhere: dict[str, Any] | None, sound_item: bool) -> dict[str, Any]:
    """An export of video files S1 and S2 of one run; S2 has no sound file of its own. ``sound_item``: the sound
    file A1, which goes with S1, is part of the export."""
    s1 = _seg("S1", "R1", SRC)
    s2 = dict(_seg("S2", "R1", SRC), **({"native_sound_elsewhere": elsewhere} if elsewhere is not None else {}))
    items = _items("S1") + _items("S2")
    if sound_item:
        items.append(dict(items[0], kind="audio", dest_rel_path="Originals/aud_000000.mka", segment_id="S1",
                          sha256="a0" * 32, detail=json.dumps({"audio_id": "A1"})))
    mb = ManifestBuilder(_builder(s1).batch, items, {"S1": s1, "S2": s2}, {}, ZoneInfo("UTC"))
    raw = mb.manifest([])
    assert raw == mb.manifest([]) and mb.html() == mb.html()                  # deterministic
    return {"man": json.loads(raw), "html": mb.html().decode("utf-8")}


def test_the_export_names_the_sound_file_instead_of_saying_the_sound_was_not_kept() -> None:
    files = [{"audio_id": "A1", "file": "aud_000000.mka", "sha256": "a0" * 32, "goes_with_segment_id": "S1"}]
    out = _export({"files": files}, sound_item=True)
    by_path = {o["exported_path"]: o for o in out["man"]["originals"]}
    o = by_path["Originals/S2.ts"]["sound"]
    assert o["camera_sound_kept"] is True and by_path["Originals/S2.ts"]["native_sound_files"] == []
    assert o["camera_sound_in"] == [dict(files[0], exported_path="Originals/aud_000000.mka")]
    assert o["statement"] == (f"{FIRST} {KEPT} The camera's own sound for its time is in Originals/aud_000000.mka, "
                              "exported here with the recording file it goes with.")
    assert "camera_sound_in" not in by_path["Originals/S1.ts"]["sound"]
    assert by_path["Originals/S1.ts"]["sound"]["statement"].endswith(
        "exported beside the original recordings, listed under native_sound_files, sealed with its own SHA-256.")
    assert out["man"]["sound"]["camera_sound_kept"] is True
    for text in (out["man"]["sound"]["statement"], *(d["audio"]["statement"] for d in out["man"]["derivatives"]
                                                      if d["path"] == "Recordings/S2.mp4")):
        assert KEPT in text and "was not kept" not in text
    assert "None of them goes with the recording file Originals/S2.ts" in out["html"]
    assert "was not kept" not in out["html"]


def test_a_covering_sound_file_that_is_not_in_the_export_is_named_with_its_hash() -> None:
    files = [{"audio_id": "A1", "file": "aud_000000.mka", "sha256": "a0" * 32, "goes_with_segment_id": "S1"}]
    o = {x["exported_path"]: x for x in _export({"files": files}, sound_item=False)["man"]["originals"]}[
        "Originals/S2.ts"]["sound"]
    assert o["camera_sound_kept"] is True and o["camera_sound_in"][0]["exported_path"] is None
    assert o["statement"] == (f"{FIRST} {KEPT} The camera's own sound for its time is in aud_000000.mka (SHA-256 "
                              f"{'a0' * 32}), which is not part of this export.")


def test_no_covering_sound_file_is_said_and_not_called_kept() -> None:
    o = {x["exported_path"]: x for x in _export({"files": []}, sound_item=True)["man"]["originals"]}[
        "Originals/S2.ts"]["sound"]
    assert o["camera_sound_kept"] is None and o["camera_sound_in"] == []
    assert o["statement"] == (f"{FIRST} {KEPT} The recording log lists no sound file of the run that covers this "
                              "recording file's time.")


def test_without_the_note_the_export_says_what_it_said_before() -> None:
    """An export planned by an earlier version has no note in its plan: its manifest, made again, does not change.
    (And a run that kept no native sound still says so.)"""
    o = {x["exported_path"]: x for x in _export(None, sound_item=False)["man"]["originals"]}["Originals/S2.ts"]["sound"]
    assert o["camera_sound_kept"] is False and "camera_sound_in" not in o
    assert o["statement"] == f"{FIRST} The camera's own sound was not kept."


def test_the_words_for_several_sound_files() -> None:
    here = {"file": "aud_000004.mka", "sha256": "1" * 64, "exported_path": "Originals/aud_000004.mka"}
    here2 = {"file": "aud_000005.mka", "sha256": "2" * 64, "exported_path": "Originals/aud_000005.mka"}
    away = {"file": "aud_000006.mka", "sha256": "3" * 64, "exported_path": None}
    text = audio.elsewhere_words("seg_000004.ts", [here, here2, away])
    assert text.endswith("The camera's own sound for its time is in Originals/aud_000004.mka and "
                         "Originals/aud_000005.mka, exported here with the recording files they go with; and in "
                         f"aud_000006.mka (SHA-256 {'3' * 64}), which is not part of this export.")
    assert audio.sound_statement(True, "L16", native_file="x.mka", native_elsewhere=text).endswith(
        "kept unchanged in x.mka, sealed with its own SHA-256.")             # its own sound file comes first
    assert audio.sound_statement(False, "AAC", native_elsewhere=text).endswith("did not convert it.")
