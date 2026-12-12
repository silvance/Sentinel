"""The independent verifier's rule tables are docs/12's (fix F-LOG-1, 2026-12-12).

test_ledgerchain_spec_conformance.py holds Sentinel's code to the tables marked ``<!-- spec:... -->`` in
docs/12_LEDGER_CHAIN_SPEC.md. This test holds tools/sentinel_verify.py to the same tables, read the same way, so
that a change to docs/12 that only one program follows fails a test. The behaviour of the rules is compared
between the two programs in test_verifier_rule_parity.py.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from test_ledgerchain_spec_conformance import SPEC, _block, _kinds, _rules, _table, _ticks
from verifier_parity import TOOL, tool_module

V = tool_module()


def test_covered_tables_and_columns_are_the_spec_s() -> None:
    rows = _table("covered")
    spec = {_ticks(t)[0]: (_ticks(pk)[0], tuple(_ticks(cols))) for t, pk, cols in rows}
    assert spec == V.COVERED
    assert [_ticks(r[0])[0] for r in rows] == list(V.COVERED)            # the order of 12 s9.5
    assert set(list(V.COVERED)[4:]) == V.LATER_TABLES                    # "every table after the first four" (12 s5.1)


def test_sealed_states_and_run_end_columns_are_the_spec_s() -> None:
    assert {_ticks(r[0])[0] for r in _table("sealed-states")} == V.SEALED
    rows = _table("run-end-columns")
    assert len(rows) == 1 and _ticks(rows[0][0]) == ["recording_runs"]
    assert tuple(_ticks(rows[0][1])) == V.RUN_END_FIELDS


def test_kinds_and_their_tables_are_the_spec_s() -> None:
    kinds = _kinds()
    assert set(kinds) == set(V.KIND_TABLES)
    for kind, (table, _entry) in kinds.items():
        want = None if table is None else V.ANY_TABLE if table == "*" else (table,)
        assert V.KIND_TABLES[kind] == want, kind
    assert "row_uncovered" not in V.KIND_TABLES


def test_the_change_rules_are_the_spec_s_row_by_row() -> None:
    rules = _rules()
    got: dict[tuple[str, str], tuple[list[str], Any]] = {}
    for table, rule, cols, values in V.TRANSITIONS:
        assert (table, rule) not in got, (table, rule)
        got[(table, rule)] = (list(cols), values)
    assert set(got) == set(rules)
    for key, (cols, text) in rules.items():
        assert got[key][0] == cols, key
        v = _ticks(text)
        if key[1] == "transition":
            assert got[key][1] == tuple(zip(v[0::2], v[1::2])), key
        else:
            assert list(got[key][1]) == v, key
    notes = rules[("recording_gaps", "notes-while-open")][1]
    assert int(re.search(r"at most (\d+) characters", notes).group(1)) == V.NOTE_MAX_CHARS   # type: ignore[union-attr]
    assert V.INSERT_ONLY == {t for t, r in rules if r == "insert-only"}


def test_the_rules_as_written_behave_so_in_the_verifier() -> None:
    """Each rule of the table, applied as section 7 words it (the same cases as Sentinel's conformance test)."""
    def ok(table: str, a: dict[str, Any], b: dict[str, Any]) -> bool:
        return not V.not_a_recorder_change(table, a, b)

    for (t, r), (cols, values) in _rules().items():
        for c in cols:
            if r in ("write-once", "set-once"):
                assert ok(t, {c: None}, {c: "x"}) and not ok(t, {c: "x"}, {c: "y"}), (t, c)
            elif r == "free":
                assert ok(t, {c: "x"}, {c: "y"}), (t, c)
            elif r == "while-running" and c == "ended_utc":
                assert ok(t, {c: None}, {c: "y"}) and not ok(t, {c: "x"}, {c: "y"})
            elif r == "while-running":
                assert ok(t, {"ended_utc": None, c: "x"}, {"ended_utc": None, c: "y"}), c
                assert not ok(t, {"ended_utc": "e", c: "x"}, {"ended_utc": "e", c: "y"}), c
            elif r == "write-once-while-running":
                assert ok(t, {"ended_utc": None, c: None}, {"ended_utc": None, c: "y"}), c
                assert not ok(t, {"ended_utc": None, c: "x"}, {"ended_utc": None, c: "y"}), c
            elif r == "while-open" and c == "closed_utc":
                assert ok(t, {c: None}, {c: "y"}) and not ok(t, {c: "x"}, {c: "y"})
            elif r == "while-open":
                assert ok(t, {"closed_utc": None, c: "x"}, {"closed_utc": None, c: "y"}), c
                assert not ok(t, {"closed_utc": "e", c: "x"}, {"closed_utc": "e", c: "y"}), c
            elif r == "count-up-while-open":
                assert ok(t, {"closed_utc": None, c: 1}, {"closed_utc": None, c: 2})
                assert not ok(t, {"closed_utc": None, c: 2}, {"closed_utc": None, c: 1})
                assert not ok(t, {"closed_utc": None, c: True}, {"closed_utc": None, c: 2})     # not integers
                assert not ok(t, {"closed_utc": "e", c: 1}, {"closed_utc": "e", c: 2})
            elif r == "placeholder-reason-while-open":
                p = _ticks(values)[0]
                assert ok(t, {"closed_utc": None, c: p}, {"closed_utc": None, c: "x"})
                assert not ok(t, {"closed_utc": None, c: p}, {"closed_utc": None, c: ""})
                assert not ok(t, {"closed_utc": None, c: "y"}, {"closed_utc": None, c: "x"})
            elif r == "transition":
                v = _ticks(values)
                for a, b in zip(v[0::2], v[1::2]):
                    assert ok(t, {c: a}, {c: b}) and not ok(t, {c: b}, {c: a}), (t, a, b)
    for t in V.INSERT_ONLY:
        assert not ok(t, {"x": 1}, {"x": 1})
    for t in ("recording_runs", "segments", "recording_gaps"):             # raise-only, also once final
        assert ok(t, {"clock_anomaly": 0, "ended_utc": "e", "closed_utc": "e"},
                  {"clock_anomaly": 1, "ended_utc": "e", "closed_utc": "e"})
        assert not ok(t, {"clock_anomaly": 1}, {"clock_anomaly": 0})
        assert not ok(t, {"clock_anomaly": 0}, {"clock_anomaly": True})   # JSON true is not a number


def test_the_anchor_line_format_is_the_spec_s() -> None:
    assert _block("anchor-line") == V.HEAD_LINE.pattern


def test_the_worked_example_hashes_and_encodes_as_written() -> None:
    entries: list[dict[str, str]] = []
    for line in _block("example").splitlines():
        k, _, v = line.partition(": ")
        if k == "seq":
            entries.append({})
        entries[-1][k] = v
    prev = "0" * 64
    for e in entries:
        assert e["prev_hash"] == prev
        assert hashlib.sha256(prev.encode("ascii") + e["record"].encode("utf-8")).hexdigest() == e["entry_hash"]
        assert V.canonical(json.loads(e["record"])) == e["record"]
        prev = e["entry_hash"]
    m = re.search(r"canonical form of\s+`([^`]+)` is\s+`([^`]+)`", SPEC)
    assert m and V.canonical(json.loads(m.group(1))) == m.group(2)


# Codes of docs/12 s10 the verifier does not use, and why (docs/13 s4, s5).
NOT_IN_THE_VERIFIER = {
    "ledger_missing": "a missing database is 'not_found', NOT CONFIRMED (exit 2), as Sentinel's command line does",
    "file_missing": "the recording files on the recording computer are not checked (--check-files, 12 s9.7)",
    "file_altered": "the same (the drive command uses this name for files on drives)",
}


def test_every_finding_code_of_the_spec_is_reported_by_the_verifier() -> None:
    src = TOOL.read_text("utf-8")
    for code, _result, _ in _table("findings"):
        name = _ticks(code)[0]
        name = {"anchor_mismatch": "head_mismatch", "anchor_other_log": "head_other_log"}.get(name, name)
        if name in NOT_IN_THE_VERIFIER:
            continue
        assert '"%s"' % name in src, name
