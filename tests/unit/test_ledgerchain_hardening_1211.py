"""Recording-log chain: hardening 2026-12-11 (work package D).

* A row whose chain entry failed in one process is repaired, not reported as "changed outside the
  recorder", when ANOTHER process writes that row first (review 2026-12-10, finding 7).
* Rules the written specification (docs/12) states and verification now enforces: an entry's kind fits
  its table, a row entry names a covered table and a key, its data has exactly the covered columns, and
  JSON true/false are not the numbers 1/0.

Every test here also runs the independent verifier (tools/sentinel_verify.py) on the same data and requires
the same result (fix F-LOG-1, 2026-12-12: these rules were tested only against Sentinel, and the verifier
lacked them). The attack entries are written as text and hashed with hashlib (verifier_parity), not with
Sentinel's encoder.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sentinel import ledgerchain as lc
from sentinel.clock import add_seconds_iso
from sentinel.db import EventSpec, Ledger
from sentinel.models import SegmentState
from verifier_parity import (ALTERED, INTACT, NOT_CONFIRMED, append, assert_both, latest_record,
                             record_text, retag, swap, tool_module)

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
    assert_both(p, NOT_CONFIRMED, codes={"not_yet_protected"}, sentinel_exit=3)

    other.update_segment(s, last_audit_utc=_u(100), audit_status="ok")     # the other process writes the row first
    other.close()
    rep = lc.verify_ledger(p)
    assert rep.ok, rep.render_text()
    assert "discrepancy_recorded" not in {f.code for f in rep.findings}
    assert [f.code for f in rep.faults] == ["protection_gap"]
    _, doc = assert_both(p, NOT_CONFIRMED, codes={"protection_gap"}, sentinel_exit=3)
    assert "discrepancy_recorded" not in {x["code"] for x in doc["problems"]}
    led.add_event("info", "x", "later", "a later write by the first process")
    led.close()
    rep = lc.verify_ledger(p)
    assert rep.ok and [f.code for f in rep.faults] == ["protection_gap"], rep.render_text()
    assert_both(p, NOT_CONFIRMED, codes={"protection_gap"}, sentinel_exit=3)


# ---------------------------------------------------------------------- spec rules now enforced
# Each attack is checked by both programs (verifier_parity.assert_both): the same result, the same first problem.
def _made(tmp_path: Path) -> tuple[Path, str]:
    p = tmp_path / "sentinel.db"
    led = _ledger(p)
    seg = _seal(led, 0)
    led.close()
    assert lc.verify_ledger(p).ok
    assert_both(p, INTACT)
    return p, seg


def test_an_entry_whose_kind_does_not_fit_its_table_is_altered(tmp_path: Path) -> None:
    p, seg = _made(tmp_path)
    seq = append(p, retag(latest_record(p, "segments", seg), kind="event"))     # same values, wrong kind
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq
    assert_both(p, ALTERED, "illegal_entry", seq)


def test_an_entry_for_a_table_that_is_not_covered_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    seq = append(p, record_text(0, "event", "export_batches", "1", '{"batch_id":"x"}', T0))
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq
    assert_both(p, ALTERED, "illegal_entry", seq)


def test_a_row_entry_without_a_key_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    seq = append(p, record_text(0, "event", "events", None, '{"event_id":99}', T0))
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq
    assert_both(p, ALTERED, "illegal_entry", seq)


def test_a_row_entry_with_other_members_than_the_covered_columns_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    true = retag(latest_record(p, "recording_runs", "R1"), kind="run_updated")
    seq = append(p, swap(true, '"exit_code":null,', '"exit_code":null,"extra":null,'))   # extra member, same values
    append(p, true)                                                                    # and back: row matches again
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq
    assert_both(p, ALTERED, "illegal_entry", seq)
    data = lc._data_of(true)
    short = {k: v for k, v in data.items() if k != "exit_code"}                      # a missing member
    assert lc.data_problem("recording_runs", short)
    assert lc.data_problem("recording_runs", data) is None
    v = tool_module()
    assert v.data_problem("recording_runs", short) and v.data_problem("recording_runs", data) is None
    assert v.data_problem("recording_runs", dict(data, extra=None))


def test_a_row_entry_with_a_covered_column_missing_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    true = retag(latest_record(p, "recording_runs", "R1"), kind="run_updated")
    seq = append(p, swap(true, '"exit_code":null,', ""))
    append(p, true)
    assert_both(p, ALTERED, "illegal_entry", seq)


def test_a_structural_entry_without_data_is_altered(tmp_path: Path) -> None:
    p, _ = _made(tmp_path)
    seq = append(p, record_text(0, "protection_gap", None, None, "null", T0))
    rep = lc.verify_ledger(p)
    assert rep.first is not None and rep.first.code == "illegal_entry" and rep.first.position == seq
    assert_both(p, ALTERED, "illegal_entry", seq)


# (table, earlier snapshot, later snapshot, is the change one the recorder makes?) -- docs/12 section 7
_GAP = {"gap_id": 1, "closed_utc": T0, "clock_anomaly": 0, "attempts": 1}
_OPEN = dict(_GAP, closed_utc=None)
_NOTE = '{"a":1}'
TRUE_FALSE_CASES = [
    ("recording_gaps", _GAP, dict(_GAP, clock_anomaly=1), True),
    ("recording_gaps", _GAP, dict(_GAP, clock_anomaly=True), False),
    ("recording_gaps", dict(_GAP, clock_anomaly=False), dict(_GAP, clock_anomaly=1), False),
    ("recording_gaps", _OPEN, dict(_OPEN, attempts=2), True),
    ("recording_gaps", dict(_OPEN, attempts=True), dict(_OPEN, attempts=2), False),
    ("recording_gaps", _OPEN, dict(_OPEN, attempts=True), False),
    ("recording_gaps", dict(_OPEN, detail=_NOTE), dict(_OPEN, detail='{"a":1,"ended_by":"x"}'), True),
    ("recording_gaps", dict(_OPEN, detail=_NOTE), dict(_OPEN, detail='{"a":true,"ended_by":"x"}'), False),
    ("recording_gaps", dict(_OPEN, detail='{"a":0}'), dict(_OPEN, detail='{"a":false,"ended_by":"x"}'), False),
    ("recording_gaps", dict(_OPEN, detail=_NOTE), dict(_OPEN, detail='{"ended_by":"x"}'), False),
    ("segments", {"clock_anomaly": None}, {"clock_anomaly": 1}, True),
    ("segments", {"clock_anomaly": None}, {"clock_anomaly": True}, False),
    ("recording_runs", {"clock_anomaly": 0, "ended_utc": T0}, {"clock_anomaly": 1.0, "ended_utc": T0}, True),
]


def test_json_true_and_false_are_not_the_numbers_one_and_zero() -> None:
    v = tool_module()
    for table, a, b, allowed in TRUE_FALSE_CASES:
        assert (not lc.illegal_changes(table, a, b)) is allowed, ("Sentinel", table, a, b)
        assert (not v.not_a_recorder_change(table, a, b)) is allowed, ("verifier", table, a, b)
