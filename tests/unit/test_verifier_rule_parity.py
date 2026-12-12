"""Sentinel's check and the independent verifier enforce the same rules of docs/12 (fix F-LOG-1, 2026-12-12).

The 0.3.33 validation (validation/results/integrity/REPORT.md, F-LOG-1) found that rules of the normative
specification were tested only against Sentinel, and that tools/sentinel_verify.py lacked them: six crafted logs
were ALTERED for Sentinel and CONSISTENT for the verifier. Here every rule test that existed for Sentinel alone
(test_ledgerchain.py, test_ledgerchain_review_1112.py; test_ledgerchain_hardening_1211.py runs both itself)
runs against both programs, plus the rules of docs/12 that had no test. A rule one program enforces and the
other does not fails here.

Genuine logs are made by the real Sentinel code. Attacks are written as text and hashed with hashlib
(verifier_parity), the way the validation's TC-LOG cases make them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

import pytest

from sentinel import ledgerchain as lc
from sentinel.db import Ledger
from test_ledgerchain import T0, _populate, _run, _utc
from verifier_parity import (ALTERED, INTACT, NOT_CONFIRMED, ZERO, append, assert_both, entry_hash, head_line,
                             head_of, latest_record, rebuild, record_text, retag, run_sentinel, run_verifier, sql,
                             swap, tool_module)

OLD = "2020-01-01T00:00:00.000000Z"


@pytest.fixture()
def log(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """Run R1 (ended) with 3 sealed segments, a closed gap, run R2 (ended) with 2 segments, an OPEN gap whose
    detail holds {"exit_code": 0}, and run R3 still recording."""
    db = tmp_path / "sentinel.db"
    led = Ledger(db)
    info = _populate(led)
    led.update_run("R2", ended_utc=_utc(20), end_reason="ffmpeg_error", exit_code=1, last_stream_time_s=4.0)
    info["open_gap"] = led.begin_gap("CAM01", _utc(20), "ffmpeg_error", info["segs"][-1], "R2", "segment_end",
                                     {"exit_code": 0})
    _run(led, "R3")
    led.close()
    assert_both(db, INTACT, local=False)
    return db, info


def _member(record: str, col: str) -> str:
    """The text of the first member ``col`` of a record (data comes first, so it is the row's column)."""
    m = re.search(r'"%s":("(?:[^"\\]|\\.)*"|[^,}]+)' % re.escape(col), record)
    assert m, (col, record[:200])
    return m.group(1)


def _forge(db: Path, table: str, key: Any, col: str, value: Any, text: str, kind: str) -> int:
    """An attacker edits a row with plain SQLite and APPENDS a well-formed entry holding the edit (no history is
    rewritten, so every link and every earlier head still matches)."""
    pk = lc.COVERED[table][0]
    sql(db, f"UPDATE {table} SET {col}=? WHERE {pk}=?", (value, key))
    rec = retag(latest_record(db, table, key), kind=kind)
    return append(db, swap(rec, f'"{col}":{_member(rec, col)},', f'"{col}":{text},'))


# ====================================================================== appended entries that break section 7
# test_ledgerchain.py test_appended_entry_breaking_recorder_rules_is_detected (review C1), for both programs.
C1 = [
    ("segments", 1, "state", "CORRUPT", '"CORRUPT"', "segment_updated"),
    ("segments", 1, "end_utc", "2026-11-09T09:00:00.000000Z", '"2026-11-09T09:00:00.000000Z"', "segment_updated"),
    ("segments", 1, "start_utc", "2026-11-09T08:00:00.000000Z", '"2026-11-09T08:00:00.000000Z"', "segment_updated"),
    ("segments", 1, "duration_s", 99.0, "99", "segment_updated"),
    ("segments", 0, "content_sha256", "00" * 32, '"%s"' % ("00" * 32), "segment_updated"),   # already set
    ("segments", 1, "warnings", '["edited"]', '"[\\"edited\\"]"', "segment_updated"),       # frozen once sealed
    ("events", 2, "message", "rewritten", '"rewritten"', "event"),
    ("recording_gaps", "gap", "duration_s", 1.0, "1", "gap_updated"),                         # closed gap
    ("recording_gaps", "gap", "reason", "graceful_stop", '"graceful_stop"', "gap_updated"),
    ("recording_runs", "R1", "end_reason", "graceful_stop", '"graceful_stop"', "run_updated"),   # ended run
    ("recording_runs", "R3", "launched_utc", "2026-11-08T00:00:00.000000Z", '"2026-11-08T00:00:00.000000Z"',
     "run_updated"),                                                                           # identity column
]


@pytest.mark.parametrize("table,which,col,value,text,kind", C1, ids=[f"{c[0]}.{c[2]}" for c in C1])
def test_an_appended_entry_breaking_the_recorder_rules_is_altered_in_both(
        log: tuple[Path, dict[str, Any]], table: str, which: Any, col: str, value: Any, text: str, kind: str) -> None:
    db, info = log
    key = info["gap"] if which == "gap" else info["segs"][which] if table == "segments" else which
    seq = _forge(db, table, key, col, value, text, kind)
    assert_both(db, ALTERED, "illegal_change", seq, local=False)


def test_a_change_the_recorder_makes_later_is_the_documented_limit_in_both(log: tuple[Path, dict[str, Any]]) -> None:
    """test_rule_compliant_appends_are_the_documented_limit: a content hash not computed yet can be appended."""
    db, info = log
    _forge(db, "segments", info["segs"][1], "content_sha256", "00" * 32, '"%s"' % ("00" * 32), "segment_updated")
    assert_both(db, INTACT, local=False)


@pytest.mark.parametrize("kind", ["genesis", "adopted"])
def test_appended_structural_entries_are_altered_in_both(log: tuple[Path, dict[str, Any]], kind: str) -> None:
    db, _ = log
    if kind == "genesis":
        seq = append(db, record_text(0, "genesis", None, None, '{"pre_existing_rows":{}}', T0))
    else:
        seq = append(db, record_text(0, "adopted", "events", "999", '{"event_id":999}', T0))
    assert_both(db, ALTERED, "illegal_entry", seq, local=False)


def test_a_change_outside_the_recorder_found_at_its_next_write_is_altered_in_both(
        log: tuple[Path, dict[str, Any]]) -> None:
    db, info = log
    seg = info["segs"][1]
    sql(db, "UPDATE segments SET sha256=? WHERE segment_id=?", ("ee" * 32, seg))
    led = Ledger(db)
    led.update_segment(seg, audit_status="ok")              # the recorder records a discrepancy first
    led.close()
    disc = sql(db, "SELECT seq FROM ledger_chain WHERE kind='discrepancy'")[0][0]
    assert_both(db, ALTERED, "discrepancy_recorded", disc, local=False)


def test_a_wiped_chain_restarted_by_the_recorder_is_altered_in_both(log: tuple[Path, dict[str, Any]]) -> None:
    db, _ = log
    sql(db, "DELETE FROM ledger_chain")
    Ledger(db).close()
    assert_both(db, ALTERED, "chain_restarted", 0, local=False)


# ====================================================================== entries the recorder never writes (9.2 step 8)
@pytest.mark.parametrize("kind,table,key", [(["event"], "events", "999"), ("event", {}, "999"),
                                            ("event", "events", ["999"]), ("event", ["events"], "999")])
def test_an_entry_with_list_or_object_members_is_altered_in_both(log: tuple[Path, dict[str, Any]], kind: Any,
                                                                  table: Any, key: Any) -> None:
    db, _ = log
    seq = append(db, record_text(0, kind, table, key, '{"event_id":999}', T0), index=("event", "events", "999"))
    assert_both(db, ALTERED, "entry_unreadable", seq, local=False)


def test_a_row_value_of_an_unexpected_type_is_altered_in_both(log: tuple[Path, dict[str, Any]]) -> None:
    """test_row_values_of_unexpected_types_are_reported_not_a_crash: an archive copy whose state is a list."""
    db, _ = log
    row = {f: None for f in ("already_present", "copy_id", "drive_id", "kind", "lost_reason", "lost_utc", "path",
                             "segment_id", "sha256", "size_bytes", "state", "verified_utc", "verify_method")}
    row.update(copy_id=1, segment_id="s", drive_id="d", kind="original", path="p", sha256="0" * 64, state="VERIFIED")
    first = json.dumps(row, sort_keys=True, separators=(",", ":"))
    append(db, record_text(0, "archive_copy_recorded", "archive_copies", "1", first, T0))
    seq = append(db, record_text(0, "archive_copy_updated", "archive_copies", "1",
                                 first.replace('"state":"VERIFIED"', '"state":["VERIFIED","LOST"]'), T0))
    assert_both(db, ALTERED, "illegal_change", seq, local=False)


def _genesis_edit(db: Path, old: str, new: str) -> None:
    """Edit entry 0 (a regular expression replaced once) and recompute every hash: the chain has no key."""
    def edit(seq: int, rec: str) -> str:
        if seq:
            return rec
        out, n = re.subn(old, new, rec, count=1)
        assert n == 1, (old, rec)
        return out
    rebuild(db, edit)


@pytest.mark.parametrize("old,new,code", [
    (r'"pre_existing_rows":\{[^}]*\}', '"pre_existing_rows":[1,2]', "illegal_entry"),     # 8.5: not an object
    ('"events":0', '"events":true', "illegal_entry"),                                   # 8.5: true is not an integer
    ('"events":0', '"events":1.5', "illegal_entry"),                                    # 8.5: not an integer
    ('"previous_chain_missing":false', '"previous_chain_missing":0', "chain_restarted"),  # 8.6: neither null nor false
    ('"previous_chain_missing":false', '"previous_chain_missing":null', None),           # 8.6: null is fine
])
def test_genesis_rules_are_the_same_in_both(log: tuple[Path, dict[str, Any]], old: str, new: str,
                                            code: str | None) -> None:
    db, _ = log
    _genesis_edit(db, old, new)
    if code is None:
        assert_both(db, INTACT, local=False)
    else:
        assert_both(db, ALTERED, code, 0, local=False)


@pytest.mark.parametrize("kind,table,key,data", [
    ("discrepancy", None, None, "null"),                     # 8.4: a structural entry without data
    ("genesis", None, None, "null"),                         # 8.3 before 8.4: out of place
    ("discrepancy", None, "5", "{}"),                        # 8.1: a key without a table
    ("protection_gap", "events", "1", "{}"),                 # 8.1: a structural kind naming a table
    ("row_uncovered", "events", "1", "null"),                # 8.1: not a valid kind
    ("event", "events", "1", "null"),                        # 8.9: a row entry without data
    ("segment_sealed", "recording_runs", "R1", "{}"),        # 8.2: kind not listed for the table
    ("chain_repair", "drives", "1", "{}"),                   # 8.2: not a covered table
])
def test_entries_the_recorder_never_writes_are_altered_in_both(log: tuple[Path, dict[str, Any]], kind: str,
                                                               table: Any, key: Any, data: str) -> None:
    db, _ = log
    seq = append(db, record_text(0, kind, table, key, data, T0))
    assert_both(db, ALTERED, "illegal_entry", seq, local=False)


@pytest.mark.parametrize("table,which,edit", [
    ("segments", 1, ('"state":"FINALIZED"', '"state":"CLOSED"')),           # 8.10: not a sealed state
    ("events", 2, ('"code":', '"aaa":1,"code":')),                         # 8.10: a member that is not covered
    ("recording_runs", "R1", ('"last_stream_time_s":6,', "")),             # 8.10: run-end column of an ended run
    ("recording_runs", "R3", ('"launched_utc"', '"last_stream_time_s":1,"launched_utc"')),   # ... of a running run
])
def test_data_that_is_not_exactly_a_snapshot_is_altered_in_both(log: tuple[Path, dict[str, Any]], table: str,
                                                                which: Any, edit: tuple[str, str]) -> None:
    db, info = log
    key = info["segs"][which] if table == "segments" else which
    rec = latest_record(db, table, key)
    kind = {"segments": "segment_updated", "events": "event", "recording_runs": "run_updated"}[table]
    seq = append(db, swap(retag(rec, kind=kind), *edit))
    append(db, retag(rec, kind=kind))                    # and back: the row equals its latest entry again
    assert_both(db, ALTERED, None, seq, local=False)


def test_a_changed_look_up_column_is_altered_in_both(log: tuple[Path, dict[str, Any]]) -> None:
    db, _ = log
    sql(db, "UPDATE ledger_chain SET ref_key=NULL WHERE seq=5")
    assert_both(db, ALTERED, "entry_index_altered", 5, local=False)


# ====================================================================== section 7 on an open gap
def test_attempts_true_is_not_the_number_one_in_both(log: tuple[Path, dict[str, Any]]) -> None:
    """TC-LOG-25: attempts 1 -> true -> 1 on the open gap; the row is unchanged."""
    db, info = log
    rec = retag(latest_record(db, "recording_gaps", info["open_gap"]), kind="gap_updated")
    seq = append(db, swap(rec, '"attempts":1,', '"attempts":true,'))
    append(db, rec)
    assert_both(db, ALTERED, "illegal_change", seq, local=False)


@pytest.mark.parametrize("new,ok", [
    ('{"ended_by": "x", "exit_code": 0}', True),                    # adds a note: what the recorder does
    ('{"ended_by": "x", "exit_code": false}', False),               # TC-LOG-26: 0 -> false is a change
    ('{"ended_by": "x", "exit_code": 0.0}', True),                  # equal as canonical JSON
    ('{"ended_by": "x"}', False),                                   # a member removed
    ('{"ended_by": "%s", "exit_code": 0}' % ("x" * 65), False),     # a note longer than 64 characters
    ('{"exit_code": 0, "other": "x"}', False),                      # not a listed note name
    ('{"exit_code": 0}', None),                                     # nothing added: an equal value, no change
])
def test_gap_notes_are_compared_as_canonical_json_in_both(log: tuple[Path, dict[str, Any]], new: str,
                                                          ok: bool | None) -> None:
    db, info = log
    gap = info["open_gap"]
    rec = retag(latest_record(db, "recording_gaps", gap), kind="gap_updated")
    old = sql(db, "SELECT detail FROM recording_gaps WHERE gap_id=?", (gap,))[0][0]
    assert old == '{"exit_code": 0}'
    seq = append(db, swap(rec, '"detail":%s' % json.dumps(old), '"detail":%s' % json.dumps(new)))
    sql(db, "UPDATE recording_gaps SET detail=? WHERE gap_id=?", (new, gap))
    if ok is False:
        assert_both(db, ALTERED, "illegal_change", seq, local=False)
    else:
        assert_both(db, INTACT, local=False)


@pytest.mark.parametrize("new", ["true", "2", "1.5", '"1"'])
def test_a_sealed_segments_clock_flag_may_only_be_raised_to_the_number_one_in_both(
        log: tuple[Path, dict[str, Any]], new: str) -> None:
    db, info = log
    rec = retag(latest_record(db, "segments", info["segs"][1]), kind="segment_updated")
    seq = append(db, swap(rec, '"clock_anomaly":0,', '"clock_anomaly":%s,' % new))
    append(db, rec)                                       # and back: the row equals its latest entry again
    assert_both(db, ALTERED, "illegal_change", seq, local=False)


def test_raising_a_sealed_segments_clock_flag_is_what_the_recorder_does_in_both(
        log: tuple[Path, dict[str, Any]]) -> None:
    db, info = log
    rec = retag(latest_record(db, "segments", info["segs"][1]), kind="segment_updated")
    append(db, swap(rec, '"clock_anomaly":0,', '"clock_anomaly":1,'))
    sql(db, "UPDATE segments SET clock_anomaly=1 WHERE segment_id=?", (info["segs"][1],))
    assert_both(db, INTACT, local=False)


# ====================================================================== tables (9.5, 9.6)
def test_a_dropped_later_table_that_has_entries_is_altered_in_both(log: tuple[Path, dict[str, Any]]) -> None:
    db, _ = log
    data = '{"drive_id":"d","gone_how":null,"gone_utc":null,"seen_utc":"%s","session_id":1}' % T0
    append(db, record_text(0, "drive_session_opened", "archive_drive_sessions", "1", data, T0))
    sql(db, "INSERT INTO archive_drive_sessions(session_id, drive_id, seen_utc) VALUES (1, 'd', ?)", (T0,))
    assert_both(db, INTACT, local=False)
    sql(db, "DROP TABLE archive_drive_sessions")
    assert_both(db, ALTERED, "table_altered", None, local=False, codes={"table_altered"})


def test_a_dropped_later_table_without_entries_is_a_log_made_by_older_software_in_both(
        log: tuple[Path, dict[str, Any]]) -> None:
    db, _ = log
    sql(db, "DROP TABLE retention_deletions")
    assert_both(db, INTACT, local=False)


def test_a_dropped_first_table_is_altered_in_both(log: tuple[Path, dict[str, Any]]) -> None:
    db, _ = log
    sql(db, "DROP TABLE events")
    assert_both(db, ALTERED, None, None, local=False, codes={"table_altered", "table_missing"})


# ====================================================================== a gap in docs/12 (reported, 2026-12-12)
def _row_with_an_entry_numbered_below_zero(db: Path) -> None:
    """A row invented outside the recorder, given an entry numbered -1 that holds its values."""
    sql(db, "INSERT INTO events(event_id, ts_utc, severity, category, code, message) VALUES (999, ?, 'info', 'r', "
            "'fake', 'invented')", (T0,))
    data = ('{"category":"r","code":"fake","detail":null,"event_id":999,"message":"invented","severity":"info",'
            '"ts_utc":"%s"}' % T0)
    rec = record_text(-1, "event", "events", "999", data, T0)
    sql(db, "INSERT INTO ledger_chain VALUES (-1, 'event', 'events', '999', ?, ?, ?)", (rec, ZERO, entry_hash(ZERO, rec)))


def test_an_entry_numbered_below_zero_is_altered_for_the_verifier(log: tuple[Path, dict[str, Any]]) -> None:
    db, _ = log
    _row_with_an_entry_numbered_below_zero(db)
    code, doc = run_verifier(db, local=False)
    assert code == ALTERED and "illegal_entry" in {p["code"] for p in doc["problems"]}


@pytest.mark.xfail(strict=True, reason="docs/12 has no rule for an entry numbered below 0, and Sentinel's check does "
                                       "not report one (reported with fix F-LOG-1, 2026-12-12; docs/13 s7)")
def test_an_entry_numbered_below_zero_is_altered_for_sentinel(log: tuple[Path, dict[str, Any]]) -> None:
    db, _ = log
    _row_with_an_entry_numbered_below_zero(db)
    assert run_sentinel(db, local=False)[0] == ALTERED


# ====================================================================== saved heads (9.4), review 2026-11-12
def _events_log(path: Path, events: int = 5) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    led = Ledger(path)
    for i in range(events):
        led.add_event("info", "recorder", f"e{i}", "something happened")
    led.close()
    return path


def _heads(drive: Path, camera: str) -> Path:
    return drive / "Sentinel" / camera / "INDEX" / "chain_heads.log"


def test_another_cameras_log_on_a_shared_drive_is_intact_in_both(tmp_path: Path) -> None:
    a, b = _events_log(tmp_path / "A" / "sentinel.db", 3), _events_log(tmp_path / "B" / "sentinel.db", 8)
    drive = tmp_path / "drive"
    for db, cam in ((b, "camB"), (a, "camA")):
        seq, h, utc, chain = head_of(db)
        head_line(_heads(drive, cam), seq, h, utc, utc, chain)
    assert_both(a, INTACT, local=False, drives=(drive,), camera="camA")


def test_a_drive_reused_after_a_fresh_installation_is_not_confirmed_in_both(tmp_path: Path) -> None:
    db = _events_log(tmp_path / "sentinel.db")
    drive = tmp_path / "drive"
    head_line(_heads(drive, "CAM01"), 40, "cd" * 32, OLD, OLD, None)      # older lines, no log name
    head_line(_heads(drive, "CAM01"), 2, "ef" * 32, OLD, OLD, None)
    seq, h, utc, chain = head_of(db)
    head_line(_heads(drive, "CAM01"), seq, h, utc, utc, chain)
    assert_both(db, NOT_CONFIRMED, local=False, drives=(drive,), camera="CAM01",
                codes={"head_mismatch", "log_truncated"})


def test_another_logs_head_saved_after_this_log_started_is_not_confirmed_in_both(tmp_path: Path) -> None:
    db = _events_log(tmp_path / "sentinel.db")
    seq, _h, utc, _chain = head_of(db)
    drive = tmp_path / "drive"
    head_line(_heads(drive, "CAM01"), seq, "11" * 32, utc, utc, "22" * 32)
    assert_both(db, NOT_CONFIRMED, local=False, drives=(drive,), camera="CAM01",
                codes={"head_other_log", "drive_not_compared"})


def test_a_rewritten_log_is_altered_against_its_own_heads_in_both(tmp_path: Path) -> None:
    db = _events_log(tmp_path / "sentinel.db")
    seq, _h, utc, chain = head_of(db)
    drive = tmp_path / "drive"
    head_line(_heads(drive, "CAM01"), seq, "33" * 32, utc, utc, chain)
    head_line(_heads(drive, "CAM01"), seq + 50, "44" * 32, utc, utc, chain)
    assert_both(db, ALTERED, "anchor_mismatch", seq, local=False, drives=(drive,), camera="CAM01",
                codes={"head_mismatch", "log_truncated"})


def test_an_old_head_that_does_not_match_after_this_log_started_is_not_confirmed_in_both(tmp_path: Path) -> None:
    db = _events_log(tmp_path / "sentinel.db")
    seq, _h, _utc, _chain = head_of(db)
    drive = tmp_path / "drive"
    head_line(_heads(drive, "CAM01"), seq, "55" * 32, "2099-01-01T00:00:00.000000Z", "2099-01-01T00:00:00.000000Z", None)
    assert_both(db, NOT_CONFIRMED, local=False, drives=(drive,), camera="CAM01", codes={"head_mismatch"})


def test_heads_kept_on_this_computer_are_always_compared_in_both(tmp_path: Path) -> None:
    db = _events_log(tmp_path / "sentinel.db")
    seq, _h, utc, _chain = head_of(db)
    head_line(tmp_path / "chain_heads.log", seq, "66" * 32, utc, utc, "77" * 32, "periodic")
    assert_both(db, ALTERED, "anchor_mismatch", seq)


@pytest.mark.parametrize("pick", ["", "Sentinel", "Sentinel/CAM01", "Sentinel/CAM01/INDEX"])
def test_heads_are_read_from_the_drive_given_or_a_folder_inside_it_in_both(tmp_path: Path, pick: str) -> None:
    db = _events_log(tmp_path / "sentinel.db")
    seq, h, utc, chain = head_of(db)
    drive = tmp_path / "drive"
    head_line(_heads(drive, "CAM01"), seq, h, utc, utc, chain)
    assert_both(db, INTACT, local=False, drives=(drive / pick if pick else drive,), camera="CAM01")


def test_a_drive_with_nothing_to_compare_is_not_confirmed_in_both(tmp_path: Path) -> None:
    db = _events_log(tmp_path / "sentinel.db")
    empty = tmp_path / "not_a_drive"
    empty.mkdir()
    assert_both(db, NOT_CONFIRMED, local=False, drives=(empty,), codes={"drive_not_compared"})
    blank = _heads(tmp_path / "blank", "CAM01")
    blank.parent.mkdir(parents=True)
    blank.write_bytes(b"")
    assert_both(db, NOT_CONFIRMED, local=False, drives=(tmp_path / "blank",), codes={"drive_not_compared"})


def test_heads_of_a_log_this_log_records_replacing_are_set_aside_in_both(tmp_path: Path) -> None:
    """docs/12 9.4 Links: "Start a new recording log" writes recording_log_started naming the log it replaced."""
    old = _events_log(tmp_path / "old" / "sentinel.db", 2)
    o_seq, o_h, o_utc, o_chain = head_of(old)
    db = tmp_path / "sentinel.db"
    led = Ledger(db)
    led.add_event("audit", "admin", "recording_log_started", "a new log",
                  {"previous_log": {"chain": o_chain, "chain_seq": o_seq}, "earlier_logs": []})
    led.close()
    seq, h, utc, chain = head_of(db)
    drive = tmp_path / "drive"
    head_line(_heads(drive, "CAM01"), o_seq, o_h, o_utc, o_utc, o_chain)     # the replaced log's head
    head_line(_heads(drive, "CAM01"), seq, h, utc, utc, chain)              # and this log's
    assert_both(db, INTACT, local=False, drives=(drive,), camera="CAM01")
    # the same head without the link is another log's head, saved before this log started: not confirmed
    db2 = _events_log(tmp_path / "unlinked" / "sentinel.db", 1)
    seq2, h2, utc2, chain2 = head_of(db2)
    drive2 = tmp_path / "drive2"
    head_line(_heads(drive2, "CAM01"), o_seq, o_h, OLD, OLD, o_chain)
    head_line(_heads(drive2, "CAM01"), seq2, h2, utc2, utc2, chain2)
    assert_both(db2, NOT_CONFIRMED, local=False, drives=(drive2,), camera="CAM01", codes={"head_other_log"})


# ====================================================================== the rule functions themselves
SEMANTIC_CASES: list[tuple[str, dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]], bool]] = [
    # test_ledgerchain.py test_semantic_rules_match_the_ledger_write_once_columns, as (table, a, b(a), allowed)
    ("segments", {"sha256": "a", "end_utc": "x", "content_sha256": None, "clock_anomaly": 0, "audit_status": None},
     lambda a: dict(a, content_sha256="b", clock_anomaly=1, audit_status="ok"), True),
    ("segments", {"sha256": "a", "clock_anomaly": 0}, lambda a: dict(a, clock_anomaly=1, sha256="b"), False),
    ("segments", {"clock_anomaly": 1}, lambda a: dict(a, clock_anomaly=0), False),
    ("recording_gaps", {"start_utc": "s", "end_utc": None, "closed_utc": None, "attempts": 2, "ended_run_id": "R1"},
     lambda a: dict(a, end_utc="e", closed_utc="c", attempts=3, ended_run_id="R2"), True),
    ("recording_gaps", {"closed_utc": None, "attempts": 2}, lambda a: dict(a, attempts=1), False),
    ("recording_gaps", {"closed_utc": "c", "end_utc": "e"}, lambda a: dict(a, end_utc="f"), False),
    ("recording_gaps", {"closed_utc": None, "reason": "resuming"}, lambda a: dict(a, reason="stall"), True),
    ("recording_gaps", {"closed_utc": None, "reason": "resuming"}, lambda a: dict(a, reason=""), False),
    ("recording_gaps", {"closed_utc": None, "reason": "stall"}, lambda a: dict(a, reason="other"), False),
    ("recording_runs", {"launched_utc": "l", "ended_utc": None, "anchor_utc": None, "end_reason": None},
     lambda a: dict(a, ended_utc="e", end_reason="stall", anchor_utc="a", last_stream_time_s=3.0), True),
    ("recording_runs", {"ended_utc": "e", "end_reason": "stall"}, lambda a: dict(a, end_reason="graceful_stop"), False),
    ("recording_runs", {"ended_utc": None, "anchor_utc": "a"}, lambda a: dict(a, anchor_utc="b"), False),
    ("events", {"m": 1}, lambda a: dict(a), False),
    ("clock_observations", {"m": 1}, lambda a: dict(a), False),
    ("archive_copies", {"state": "VERIFIED", "lost_utc": None}, lambda a: dict(a, state="LOST", lost_utc="t"), True),
    ("archive_copies", {"state": "LOST"}, lambda a: dict(a, state="VERIFIED"), False),
    ("archive_copies", {"state": "VERIFIED"}, lambda a: dict(a, state=["VERIFIED"]), False),
    ("retention_deletions", {"state": "DELETING", "deleted_utc": None}, lambda a: dict(a, state="DONE", deleted_utc="t"),
     True),
    ("archive_problems", {"acknowledged_by": "x"}, lambda a: dict(a, acknowledged_by="y"), False),
    ("archive_drive_sessions", {"gone_utc": None, "gone_how": None}, lambda a: dict(a, gone_utc="t", gone_how="pulled"),
     True),
]


@pytest.mark.parametrize("table,a,b,allowed", SEMANTIC_CASES)
def test_the_change_rules_give_the_same_answer_in_both(table: str, a: dict[str, Any],
                                                       b: Callable[[dict[str, Any]], dict[str, Any]],
                                                       allowed: bool) -> None:
    v = tool_module()
    later = b(a)
    try:
        s_ok = not lc.illegal_changes(table, a, later)
    except (TypeError, ValueError):
        s_ok = False
    assert s_ok is allowed, "Sentinel"
    assert (not v.not_a_recorder_change(table, a, later)) is allowed, "verifier"
