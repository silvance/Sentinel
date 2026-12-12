"""Review export: hardening 2026-12-11 (work package D).

* A gap whose recorded end is before its start (back-to-back clips) is never printed as a length such as
  "-1 h 59 min": it is shown as what it is, a clock problem (review 2026-12-10, finding 5).
* coverage.recorded_s counts each moment once and leaves out damaged recordings; the overlap is reported
  on its own (finding 8).
* Every review export carries a printable chain-of-custody sheet (docs/11 gap G7), outside the checked set.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sentinel.clock import add_seconds_iso
from sentinel.db import InternalGap, Ledger
from sentinel.export import layout
from sentinel.export.ledger import ExportLedger
from sentinel.export.manifest import ManifestBuilder, _dur
from sentinel.export.planner import Planner
from sentinel.models import SegmentState

T0 = "2026-11-09T00:00:00.000000Z"


def _u(s: float) -> str:
    return add_seconds_iso(T0, s)


def _batch(**kw: Any) -> dict[str, Any]:
    b = {"batch_id": "0123456789abcdef", "purpose": "review", "camera_id": "CAM01",
         "manifest_generated_utc": _u(7200), "planned_utc": _u(7100), "interval_start_utc": _u(0),
         "interval_end_utc": _u(3600), "display_timezone": "UTC", "drive_id": "DRIVE-1", "app_version": "t",
         "ffmpeg_version": "t", "operator_id": "op-17", "plan": None, "stamp": "2026-11-09_020000_UTC"}
    b.update(kw)
    return b


# ---------------------------------------------------------------------- finding 5: negative lengths
def test_a_negative_length_is_never_printed_as_a_length() -> None:
    for s in (-0.4, -0.6, -2.4, -59.5, -61.0):
        text = _dur(s)
        assert not text.startswith("-") and "h 59 min" not in text and "clock problem" in text, (s, text)
    assert _dur(-7199.0) == "none: the end is recorded 1 h 59 min before the start (clock problem)"
    assert "under 1 s" in _dur(-0.4) and "2 s" in _dur(-2.4)
    assert _dur(0.4) == "0 s" and _dur(61) == "1 min 01 s" and _dur(7200) == "2 h 00 min"   # unchanged
    assert _dur(None) == ""


def test_a_gap_that_ends_before_it_starts_is_shown_as_a_clock_problem() -> None:
    gap = {"gap_id": 7, "kind": "between_runs", "start_utc": _u(10), "end_utc": _u(9.6), "duration_s": -0.4,
           "reason": "motion_idle", "prev_segment_id": "a", "next_segment_id": "b", "attempts": 1,
           "clock_anomaly": 1, "open": False}
    mb = ManifestBuilder(_batch(plan=json.dumps({"gaps": [gap]})), [], {}, {}, ZoneInfo("UTC"))
    html = mb.html().decode("utf-8")
    assert "-1 h" not in html and "clock problem" in html
    g = json.loads(mb.manifest([]))["gaps"][0]
    assert g["duration_s"] == -0.4 and "clock" in g["duration_note"] and "not a period" in g["duration_note"]
    ok = dict(gap, end_utc=_u(70), duration_s=60.0, clock_anomaly=0)
    mb = ManifestBuilder(_batch(plan=json.dumps({"gaps": [ok]})), [], {}, {}, ZoneInfo("UTC"))
    assert "duration_note" not in json.loads(mb.manifest([]))["gaps"][0]


# ---------------------------------------------------------------------- finding 8: coverage
def _seal(led: Ledger, spool: Path, run: str, i: int, t0: float, t1: float, state: SegmentState) -> str:
    rel = f"CAM01/{run}/seg_{i:06d}.ts"
    (spool / rel).parent.mkdir(parents=True, exist_ok=True)
    (spool / rel).write_bytes(b"x")
    s = led.insert_segment(camera_id="CAM01", run_id=run, seq=i, rel_path=rel)
    led.transition(s, SegmentState.CLOSED, start_utc=_u(t0), end_utc=_u(t1), time_source="run_anchor")
    gaps = [InternalGap(_u(t0), _u(t1), t1 - t0, "corrupt_segment", {})] if state == SegmentState.CORRUPT else []
    led.seal(s, state, dict(sha256=f"{i:02d}" * 32, size_bytes=1, duration_s=t1 - t0, sealed_utc=_u(t1 + 1)),
             gaps, None, [])
    return s


def test_coverage_counts_each_moment_once_and_not_damaged_recordings(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    led = Ledger(tmp_path / "data" / "sentinel.db")
    try:
        for run, t in (("R1", 0.0), ("R2", 9.0)):
            led.create_run(run_id=run, camera_id="CAM01", directory=f"CAM01/{run}", launched_utc=_u(t),
                           launch_mono=1.0, display_timezone="UTC", app_version="t")
        _seal(led, spool, "R1", 0, 0, 10, SegmentState.FINALIZED)
        _seal(led, spool, "R2", 0, 9.6, 20, SegmentState.FINALIZED)      # starts 0.4 s before the first ends
        _seal(led, spool, "R2", 1, 20, 30, SegmentState.CORRUPT)
        ExportLedger(led)                                                # export tables up to date
        plan = Planner(led, spool, "CAM01", ZoneInfo("UTC")).plan("DRIVE-1", None, 10 ** 12)
    finally:
        led.close()
    assert plan is not None
    cov = plan.coverage
    assert cov["interval_s"] == 30.0
    assert cov["recorded_s"] == 20.0 and cov["overlap_s"] == 0.4, cov
    assert not cov["unaccounted"]


# ---------------------------------------------------------------------- docs/11 G7: custody sheet
def test_the_custody_sheet_is_filled_in_and_outside_the_checked_set() -> None:
    head = {"seq": 41, "hash": "ab" * 32, "utc": _u(7000), "chain": "cd" * 32}
    items = [{"kind": k, "dest_rel_path": p, "sha256": "11" * 32, "segment_id": None, "detail": None}
             for k, p in (("mp4", "Recordings/a.mp4"), ("original", "Originals/a.ts"),
                          ("framehash", "Originals/a.framehash.txt"), ("quarantine", "Quarantine/b.ts"))]
    docs = [{"path": f"doc{i}", "sha256": "22" * 32} for i in range(4)]
    mb = ManifestBuilder(_batch(), items, {}, {"label": "REVIEW-07"}, ZoneInfo("UTC"), "Unit 1", head)
    sums_rel = layout.manifest_dir("2026-11-09_020000_UTC", "0123456789abcdef") + "/SHA256SUMS.txt"
    sheet = mb.custody_sheet("ef" * 32, sums_rel, docs)
    assert sheet == mb.custody_sheet("ef" * 32, sums_rel, docs)           # deterministic
    text = sheet.decode("utf-8")
    assert "\r\n" in text and "\n" not in text.replace("\r\n", "")
    for want in ("0123456789abcdef", "ef" * 32, "CAM01", "op-17", "Unit 1", "REVIEW-07", "entry 41", "ab" * 32,
                 "2026-11-09 00:00:00", "2026-11-09 01:00:00", "DA Form 4137", "SHA256SUMS.txt",
                 "Manifests\\Export_2026-11-09_020000_UTC_01234567\\SHA256SUMS.txt"):
        assert want in text, want
    assert "Files listed in SHA256SUMS.txt: 8" in text
    assert "not listed in SHA256SUMS.txt" in text
    assert text.count("Received by") >= 5 and text.count("Signature") >= 5 and "Reason" in text
    assert "validated" not in text.lower() and "certified" not in text.lower() and "compliant" not in text.lower()
    assert layout.custody_rel_path("2026-11-09_020000_UTC", "0123456789abcdef") == \
        "Chain_of_Custody_2026-11-09_020000_UTC_01234567.txt"
    no_head = ManifestBuilder(_batch(operator_id=None), items, {}, {}, ZoneInfo("UTC")).custody_sheet(
        "ef" * 32, sums_rel, docs).decode("utf-8")
    assert "not recorded" in no_head and "not available" in no_head
