"""Recording-log chain: hardening 2026-12-11 (work package D).

* A row whose chain entry failed in one process is repaired, not reported as "changed outside the
  recorder", when ANOTHER process writes that row first (review 2026-12-10, finding 7).
* Rules the written specification (docs/12) states and verification now enforces: an entry's kind fits
  its table, a row entry names a covered table and a key, its data has exactly the covered columns, and
  JSON true/false are not the numbers 1/0.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sentinel import ledgerchain as lc
from sentinel.clock import add_seconds_iso
from sentinel.db import EventSpec, Ledger
from sentinel.models import SegmentState

T0 = "2026-11-09T00:00:00.000000Z"


def _u(s: float) -> str:
    return add_seconds_iso(T0, s)


def _ledger(path: Path) -> Ledger:
    led = Ledger(path)
    led.create_run(run_id="R1", camera_id="CAM01", directory="CAM01/R1", launched_utc=T0, launch_mono=1.0,
                   display_timezone="UTC", app_version="test")
    return led


def _seal(led: Ledger, i: int) -> str:
    s = led.insert_segment(camera_id="CAM01", run_id="R1", seq=i, rel_path=f"CAM01/R1/seg_{i:06d}.ts")
    led.transition(s, SegmentState.CLOSED, start_utc=_u(10 * i), end_utc=_u(10 * i + 10), time_source="run_anchor")
    led.seal(s, SegmentState.FINALIZED, dict(sha256=f"{i:02d}" * 32, size_bytes=10, duration_s=10.0,
                                             sealed_utc=_u(10 * i + 11)), [], None, [EventSpec("info", "r", "sealed", "s")])
    return s


# ---------------------------------------------------------------------- finding 7: cross-process pending
def test_a_row_left_pending_by_one_process_is_repaired_by_another(tmp_path: Path, monkeypatch: Any) -> None:
    p = tmp_path / "sentinel.db"
    led = _ledger(p)
    _seal(led, 0)
    other = Ledger(p)            # a second process (archive worker, Return to service), opened before the fault
    s = led.insert_segment(camera_id="CAM01", run_id="R1", seq=1, rel_path="CAM01/R1/seg_000001.ts")
    led.transition(s, SegmentState.CLOSED, start_utc=_u(10), end_utc=_u(20), time_source="run_anchor")
    orig = lc.record_change
    calls = {"n": 0}

    def failing(c: sqlite3.Connection, t: lc.Tracked, utc: str) -> Any:
        if t.table == "segments" and calls["n"] == 0:
            calls["n"] += 1
            raise sqlite3.OperationalError("disk I/O error (simulated)")
        return orig(c, t, utc)

    monkeypatch.setattr(lc, "record_change", failing)
    led.seal(s, SegmentState.FINALIZED, dict(sha256="cd" * 32, size_bytes=10, duration_s=10.0, sealed_utc=_u(21)),
             [], None, [])
    monkeypatch.setattr(lc, "record_change", orig)
    assert led.query("SELECT * FROM ledger_chain_pending")
    rep = lc.verify_ledger(p)
    assert rep.ok and [f.code for f in rep.faults] == ["not_yet_protected"]

    other.update_segment(s, last_audit_utc=_u(100), audit_status="ok")     # the other process writes the row first
    other.close()
    rep = lc.verify_ledger(p)
    assert rep.ok, rep.render_text()
    assert "discrepancy_recorded" not in {f.code for f in rep.findings}
    assert [f.code for f in rep.faults] == ["protection_gap"]
    led.add_event("info", "x", "later", "a later write by the first process")
    led.close()
    rep = lc.verify_ledger(p)
    assert rep.ok and [f.code for f in rep.faults] == ["protection_gap"], rep.render_text()


# ---------------------------------------------------------------------- spec rules now enforced
def _append(path: Path, kind: str, table: str | None, key: str | None, data: Any) -> int:
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("BEGIN IMMEDIATE")
    h = lc.append_entry(c, kind, table, key, data, T0)
    c.execute("COMMIT")
    c.close()
    return h.seq


def _latest(path: Path, table: str, key: str) -> dict[str, Any]:
    c = sqlite3.connect(path)
    try:
        rec = c.execute("SELECT record FROM ledger_chain WHERE ref_table=? AND ref_key=? ORDER BY seq DESC LIMIT 1",
                        (table, key)).fetchone()[0]
    finally:
        c.close()
    return lc._data_of(rec)


def _made(tmp_path: Path) -> tuple[Path, str]:
    p = tmp_path / "sentinel.db"
    led = _ledger(p)
    seg = _seal(led, 0)
    led.close()
    assert lc.verify_ledger(p).ok
    return p, seg


def test_an_entry_whose_kind_does_not_fit_its_table_is_altered(tmp_path: Path) -> None:
    p, seg = _made(tmp_path)
    seq = _append(p, "event", "segments", seg, _latest(p, "segments", seg))     # same values, wrong kind
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq


def test_an_entry_for_a_table_that_is_not_covered_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    seq = _append(p, "event", "export_batches", "1", {"batch_id": "x"})
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq


def test_a_row_entry_without_a_key_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    seq = _append(p, "event", "events", None, {"event_id": 99})
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq


def test_a_row_entry_with_other_members_than_the_covered_columns_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    data = _latest(p, "recording_runs", "R1")
    seq = _append(p, "run_updated", "recording_runs", "R1", dict(data, extra=None))   # extra member, same values
    _append(p, "run_updated", "recording_runs", "R1", data)                           # and back: row matches again
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq
    short = {k: v for k, v in data.items() if k != "exit_code"}                      # a missing member
    assert lc.data_problem("recording_runs", short)
    assert lc.data_problem("recording_runs", data) is None


def test_a_structural_entry_without_data_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    seq = _append(p, "protection_gap", None, None, None)
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq


def test_json_true_and_false_are_not_the_numbers_one_and_zero() -> None:
    gap = {"gap_id": 1, "closed_utc": T0, "clock_anomaly": 0, "attempts": 1}
    assert not lc.illegal_changes("recording_gaps", gap, dict(gap, clock_anomaly=1))
    assert lc.illegal_changes("recording_gaps", gap, dict(gap, clock_anomaly=True))
    assert lc.illegal_changes("recording_gaps", dict(gap, clock_anomaly=False), dict(gap, clock_anomaly=1))
    opened = dict(gap, closed_utc=None)
    assert not lc.illegal_changes("recording_gaps", opened, dict(opened, attempts=2))
    assert lc.illegal_changes("recording_gaps", dict(opened, attempts=True), dict(opened, attempts=2))
    note = '{"a":1}'
    assert not lc.illegal_changes("recording_gaps", dict(opened, detail=note),
                                  dict(opened, detail='{"a":1,"ended_by":"x"}'))
    assert lc.illegal_changes("recording_gaps", dict(opened, detail=note),
                              dict(opened, detail='{"a":true,"ended_by":"x"}'))
    assert lc.illegal_changes("recording_gaps", dict(opened, detail=note), dict(opened, detail='{"ended_by":"x"}'))
