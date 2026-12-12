"""Pictures decoded without their reference pictures are named (F-VID-2, 0.3.34).

Found by the 0.3.33 video validation (validation/results/video/REPORT.md, failure 2): after a camera freeze that
ended in the middle of a group, the camera resumed with two predicted pictures whose reference pictures were never
sent. Sentinel stored them byte for byte, FFmpeg decoded them to concealed (wrong) content without a word, and the
per-picture fingerprints sealed that content. Nothing in the recording log, the export or the per-picture list said
so. Now the packets say it: after a break in the camera's data, every picture up to the next key picture (and that
key picture's leading pictures) is named, with its time and its line in the per-picture list.

The packet lists here are the files' own: (pts s, dts s, key picture) in file order."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from sentinel.clock import add_seconds_iso
from sentinel.db import Ledger
from sentinel.export.ledger import ExportLedger
from sentinel.export.manifest import FLAG_TEXT, ManifestBuilder
from sentinel.export.planner import Planner, unreferenced_warning
from sentinel.media.probe import ProbeResult, reference_breaks, without_reference
from sentinel.models import SegmentState
from sentinel.recorder.finalizer import Finalizer

STEP = 1 / 15
T0 = "2026-12-12T02:40:41.000000Z"


def _stream(n: int, gop: int, start: float = 1.4, first_index: int = 0, skip: tuple[int, int] | None = None,
            step: float = STEP) -> list[tuple[float | None, float | None, bool]]:
    """Pictures first_index.. of a camera stream without B pictures, a key picture every ``gop``; ``skip``:
    the pictures [a, b) were never sent (a freeze)."""
    out = []
    for k in range(first_index, first_index + n):
        if skip and skip[0] <= k < skip[1]:
            continue
        t = start + k * step
        out.append((t, t, k % gop == 0))
    return out


# ---------------------------------------------------------------------- the validation's freeze file
def test_the_freeze_of_the_validation_names_exactly_its_two_pictures() -> None:
    # seg_000003.ts of freeze_r1: pictures 210-252, nothing for 8 s, then 373 and 374 (predicted), 375 is a key
    # picture and starts the next file. The validation found exactly pictures 373 and 374 wrong, at lines 43, 44.
    pk = [p for p in _stream(165, 15, first_index=210, skip=(253, 373))]
    assert len(pk) == 45 and pk[0][2] and not pk[43][2] and not pk[44][2]
    assert reference_breaks(pk, STEP) == [43]
    (r,) = without_reference(pk, [(0, 0, "file_start"), (43, 43, "break")])
    assert r["why"] == "break" and r["pictures"] == 2 and r["positions"] == [43, 44]
    assert abs(r["from_s"] - (373 - 210) * STEP) < 1e-6 and abs(r["to_s"] - (374 - 210) * STEP) < 1e-6


def test_a_healthy_file_has_none() -> None:
    # a normal file starts at a key picture: nothing to name, at 1 s and at 4 s between key pictures
    for gop, fps in ((15, 15), (30, 30), (120, 30)):
        pk = _stream(600, gop, step=1 / fps)
        assert reference_breaks(pk, 1 / fps) == []
        assert without_reference(pk, [(0, 0, "file_start")]) == []


def test_steps_too_small_to_be_a_hole_are_not_breaks() -> None:
    # one or two pictures late or dropped, and the jitter of the site camera, are not counted (as pictures_missing)
    for late in (1, 2, 3):
        pk = _stream(40, 15, skip=(20, 20 + late - 1)) if late > 1 else _stream(40, 15)
        assert reference_breaks(pk, STEP) == [], late
    pk = _stream(40, 15, skip=(20, 23))                         # three in a row: a hole, and a break
    assert reference_breaks(pk, STEP) == [20]


def test_with_key_pictures_4_s_apart_every_picture_up_to_the_next_key_is_named() -> None:
    # 30 a second, a key picture every 120: the camera resumed 50 pictures into a group
    pk = _stream(400, 120, step=1 / 30, skip=(30, 170))
    (b,) = reference_breaks(pk, 1 / 30)
    (r,) = without_reference(pk, [(0, 0, "file_start"), (b, b, "break")])
    assert r["pictures"] == 240 - 170 and r["positions"] == list(range(30, 30 + 70))


def test_a_camera_that_resumes_at_a_key_picture_has_nothing_to_name() -> None:
    pk = _stream(100, 15, skip=(20, 45))
    (b,) = reference_breaks(pk, STEP)
    assert pk[b][2]
    assert without_reference(pk, [(0, 0, "file_start"), (b, b, "break")]) == []


def test_a_file_that_does_not_start_at_a_key_picture() -> None:
    pk = _stream(40, 15, first_index=5)                         # pictures 5..44: 5..14 before the key picture 15
    (r,) = without_reference(pk, [(0, 0, "file_start")])
    assert r["why"] == "file_start" and r["pictures"] == 10 and r["positions"] == list(range(10))


def test_leading_pictures_of_the_next_key_picture_are_named_after_a_break_but_not_at_a_file_start() -> None:
    # Open groups with B pictures (decode order K P B B P B B ... K' B B P ...): after a break, the B pictures
    # that follow the next key picture but are shown before it refer to pictures before it. Tried with FFmpeg:
    # H.264 shows them wrong; at a file's start it drops them (the fingerprint pass reports those).
    def pic(i: int, key: bool = False) -> tuple[float, float, bool]:
        return (1.4 + i * STEP, None, key)  # no DTS: decode order is the list order
    dec = [pic(0, True), pic(3), pic(1), pic(2), pic(6), pic(4), pic(5),      # group 1
           # break: 7..11 never sent; the camera resumes at 12 (P) ...
           pic(12 + 3), pic(12 + 1), pic(12 + 2),
           pic(18, True), pic(16), pic(17), pic(21), pic(19), pic(20)]         # next key 18; 16, 17 lead it
    dec = [(p, p, k) for p, _d, k in dec]
    dec_dts = [(p, 1.4 + i * STEP + (0 if i < 7 else 9 * STEP), k) for i, (p, _d, k) in enumerate(dec)]
    (b,) = reference_breaks(dec_dts, STEP)
    assert b == 7
    (r,) = without_reference(dec_dts, [(0, 0, "file_start"), (b, b, "break")])
    assert r["pictures"] == 5                                   # 15, 13, 14 and the leading 16, 17
    order = sorted(p for p, _d, _k in dec_dts)
    assert [order[i] for i in r["positions"]] == sorted(1.4 + i * STEP for i in (13, 14, 15, 16, 17))
    # at a file's start, the leading pictures of the first key picture are not named
    start = [(1.4 + 2 * STEP, None, True), (1.4, None, False), (1.4 + STEP, None, False), (1.4 + 3 * STEP, None, False)]
    assert without_reference(start, [(0, 0, "file_start")]) == []


# ---------------------------------------------------------------------- the finaliser
def _probed(pk: list[tuple[float | None, float | None, bool]]) -> ProbeResult:
    res = ProbeResult(playable=True, packets=pk, frame_interval_s=STEP, packet_count=len(pk))
    res.reference_breaks = reference_breaks(pk, STEP)
    res.without_reference = without_reference(pk, [(0, 0, "file_start")]
                                              + [(i, i, "break") for i in res.reference_breaks])
    return res


SEG = {"segment_id": "S1", "run_id": "R1", "rel_path": "CAM01/R1/seg_000003.ts"}


def test_the_finaliser_writes_the_warning_the_times_and_the_log_entry() -> None:
    pk = _stream(165, 15, first_index=210, skip=(253, 373))
    res = _probed(pk)
    warnings = ["internal_timestamp_gap", "pictures_without_reference"]
    ev = Finalizer._without_reference(None, SEG, res, T0, {"leaps": [], "timeline_break": None}, warnings)
    assert warnings.count("pictures_without_reference") == 1
    assert ev is not None and ev.code == "pictures_without_reference" and ev.severity == "warning"
    assert ev.message.startswith("2 picture(s) in CAM01/R1/seg_000003.ts follow a break")
    assert "fingerprints are of what the decoder filled in" in ev.message
    (r,) = ev.detail["ranges"]
    assert r["positions"] == [43, 44] and r["pictures"] == 2
    assert r["from_utc"] == add_seconds_iso(T0, (373 - 210) * STEP)
    assert r["to_utc"] == add_seconds_iso(T0, (375 - 210) * STEP)            # the end of picture 374
    d = res.detail()
    assert d["pictures_without_reference"] == 2 and d["without_reference"][0]["positions"] == [43, 44]
    assert d["without_reference"][0]["from_utc"] == r["from_utc"]


def test_a_leap_of_the_cameras_time_labels_is_not_a_break() -> None:
    # 0.3.28: the labels leap ahead but no picture is missing, so every picture has its references.
    pk = [(t if k < 20 else t + 3600.0, t if k < 20 else t + 3600.0, key) for k, (t, _d, key) in
          enumerate(_stream(60, 15))]
    res = _probed(pk)
    assert res.reference_breaks == [20] and res.without_reference
    warnings = ["internal_timestamp_gap", "pictures_without_reference", "camera_time_jump"]
    leap = (19 * STEP, 20 * STEP + 3600.0, 3600.0)                            # (before, after, labels ahead)
    ev = Finalizer._without_reference(None, SEG, res, T0, {"leaps": [leap], "timeline_break": None}, warnings)
    assert ev is None and "pictures_without_reference" not in warnings and res.without_reference == []
    assert "pictures_without_reference" not in res.detail()


def test_a_break_the_recorder_measured_inside_the_file_is_named_approximately() -> None:
    # Absorbed: no step in the file's labels (FFmpeg took the lost time out), the recorder measured the break
    # at 2.0 s into the file, 6 s lost. Measured never later than it was: up to the first key picture 2 s after.
    pk = _stream(90, 15)
    res = _probed(pk)
    assert res.without_reference == []
    warnings: list[str] = []
    ev = Finalizer._without_reference(None, SEG, res, T0, {"leaps": [], "timeline_break": (2.0, 6.0)}, warnings)
    assert warnings == ["pictures_without_reference"] and ev is not None
    (r,) = ev.detail["ranges"]
    assert r["why"] == "timeline_break" and r["approximate"] is True
    # pictures 30..59 without the key pictures 30 and 45: 28; up to the key picture 60 (>= 4.0 s)
    assert r["pictures"] == 28 and r["positions"] == [p for p in range(31, 60) if p != 45]
    assert r["from_utc"] == add_seconds_iso(T0, 31 * STEP + 6.0)               # after the break: shifted


# ---------------------------------------------------------------------- the export
def _sealed(led: Ledger, spool: Path, warnings: list[str], detail: dict) -> str:
    rel = "CAM01/R1/seg_000003.ts"
    (spool / rel).parent.mkdir(parents=True, exist_ok=True)
    (spool / rel).write_bytes(b"x")
    led.create_run(run_id="R1", camera_id="CAM01", directory="CAM01/R1", launched_utc=T0, launch_mono=1.0,
                   display_timezone="UTC", app_version="t")
    s = led.insert_segment(camera_id="CAM01", run_id="R1", seq=0, rel_path=rel)
    led.transition(s, SegmentState.CLOSED, start_utc=T0, end_utc=add_seconds_iso(T0, 12.0), time_source="run_anchor")
    led.seal(s, SegmentState.FINALIZED, dict(sha256="ab" * 32, size_bytes=1, duration_s=12.0, video_codec="h264",
                                             width=320, height=240, pix_fmt="yuv420p",
                                             warnings=json.dumps(warnings), validation_detail=json.dumps(detail),
                                             sealed_utc=add_seconds_iso(T0, 13.0)), [], None, [])
    return s


def test_the_export_names_the_pictures_their_times_and_lines(tmp_path: Path) -> None:
    res = _probed(_stream(165, 15, first_index=210, skip=(253, 373)))
    warnings = ["internal_timestamp_gap", "pictures_without_reference"]
    Finalizer._without_reference(None, SEG, res, T0, {"leaps": [], "timeline_break": None}, warnings)
    spool = tmp_path / "spool"
    led = Ledger(tmp_path / "data" / "sentinel.db")
    try:
        sid = _sealed(led, spool, sorted(warnings), res.detail())
        ExportLedger(led)
        plan = Planner(led, spool, "CAM01", ZoneInfo("UTC")).plan("DRIVE-1", None, 10 ** 12)
    finally:
        led.close()
    assert plan is not None
    (w,) = [w for w in plan.warnings if w["code"] == "pictures_without_reference"]
    assert w["segment_id"] == sid and w["pictures"] == 2 and w["original"] == "Originals/CAM01/R1/seg_000003.ts"
    assert w["periods"][0]["positions"] == [43, 44]
    assert "2 picture(s) in Originals\\CAM01\\R1\\seg_000003.ts (2026-12-12 02:40:51.866 UTC (UTC+00:00) to " \
           "2026-12-12 02:40:52.000 UTC (UTC+00:00), 2 picture(s))" in w["message"]
    (mp4,) = [i for i in plan.items if i.kind == "mp4"]
    assert "pictures_without_reference" in mp4.detail["flags"]
    # the summary page: the MP4's note and the warning
    batch = {"batch_id": "0123456789abcdef", "purpose": "review", "camera_id": "CAM01",
             "manifest_generated_utc": T0, "planned_utc": T0, "interval_start_utc": T0, "interval_end_utc": T0,
             "display_timezone": "UTC", "drive_id": "DRIVE-1", "app_version": "t", "ffmpeg_version": "t",
             "operator_id": None, "plan": json.dumps(plan.to_json()), "stamp": "2026-12-12_024041_UTC"}
    items = [{"kind": "mp4", "dest_rel_path": mp4.dest_rel_path, "sha256": "cd" * 32, "size_bytes": 1,
              "content_sha256": None, "frame_count": None, "segment_id": None, "verify_method": "t",
              "verified_utc": T0, "already_present": 0, "detail": json.dumps(mp4.detail),
              "sources": json.dumps(mp4.sources)}]
    mb = ManifestBuilder(batch, items, plan.segments, {}, ZoneInfo("UTC"))
    html = mb.html().decode("utf-8")
    assert escape(FLAG_TEXT["pictures_without_reference"]) in html
    assert "cannot be shown as the camera made them" in html and "seg_000003.ts" in html
    man = json.loads(mb.manifest([]))
    assert any(x["code"] == "pictures_without_reference" and x["periods"][0]["positions"] == [43, 44]
               for x in man["warnings"])


def test_a_recording_without_such_pictures_gets_no_note() -> None:
    assert unreferenced_warning({"segment_id": "S", "warnings": '["internal_timestamp_gap"]',
                                 "validation_detail": "{}"}, ZoneInfo("UTC")) is None
    assert unreferenced_warning({"segment_id": "S", "warnings": None, "validation_detail": None},
                                ZoneInfo("UTC")) is None
