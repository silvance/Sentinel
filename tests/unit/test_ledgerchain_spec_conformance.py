"""The written chain specification (docs/12_LEDGER_CHAIN_SPEC.md) and the code agree (hardening 2026-12-11).

An examiner re-implements verification from docs/12 alone, so the document is normative. This test reads the
tables marked ``<!-- spec:... -->`` in it and fails as soon as the code and the document drift apart:
covered tables and columns, kinds and the tables they are allowed for, the recorder's allowed changes, the
finding codes and what result each gives, the anchor line format, and the worked hash example.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from pathlib import Path
from typing import Any

import pytest

from sentinel import ledgerchain as lc

ROOT = Path(__file__).resolve().parents[2]
SPEC = (ROOT / "docs" / "12_LEDGER_CHAIN_SPEC.md").read_text("utf-8")


def _table(name: str) -> list[list[str]]:
    """Rows (cells stripped) of the markdown table right after ``<!-- spec:<name> -->``."""
    lines = SPEC.splitlines()
    i = lines.index(f"<!-- spec:{name} -->")
    assert lines[i + 1].startswith("|") and set(lines[i + 2].replace("|", "").strip()) <= {"-", ":"}, name
    rows = []
    for line in lines[i + 3:]:
        if not line.startswith("|"):
            break
        rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    assert rows, name
    return rows


def _block(name: str) -> str:
    """The fenced block right after ``<!-- spec:<name> -->``."""
    m = re.search(rf"<!-- spec:{name} -->\n```text\n(.*?)\n```", SPEC, re.S)
    assert m, name
    return m.group(1)


def _ticks(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


# ---------------------------------------------------------------------- covered tables and columns
def test_covered_tables_and_columns_match_the_code() -> None:
    rows = _table("covered")
    spec = {_ticks(t)[0]: (_ticks(pk)[0], tuple(_ticks(cols))) for t, pk, cols in rows}
    assert spec == lc.COVERED
    assert [_ticks(r[0])[0] for r in rows] == list(lc.COVERED)            # the order pass 2 visits them in
    assert set(list(lc.COVERED)[4:]) == lc._LATER_TABLES                   # "every table after the first four" (9.6)


def test_format_2_tables_match_the_code() -> None:
    """Chain format 2 (section 3.1): which tables are format 2, and the format of every kind of entry."""
    assert {_ticks(r[0])[0] for r in _table("format-2-tables")} == lc.FORMAT_2_TABLES <= set(lc.COVERED)
    for table in [None, *lc.COVERED]:
        assert lc.entry_format(table) == (2 if table in lc.FORMAT_2_TABLES else 1)
        rec = json.loads(lc.make_record(5, "u", "k", table, None if table is None else "1", "{}"))
        assert rec["v"] == lc.entry_format(table)
    assert lc.CHAIN_FORMAT == 2


def test_sealed_states_and_run_end_columns_match_the_code() -> None:
    assert {_ticks(r[0])[0] for r in _table("sealed-states")} == lc.TERMINAL
    assert lc.SEALED_TABLES == {"segments", "audio_files"} and "A `segments` or `audio_files` row" in SPEC
    rows = _table("run-end-columns")
    assert len(rows) == 1 and _ticks(rows[0][0]) == ["recording_runs"]
    assert tuple(_ticks(rows[0][1])) == lc.RUN_END_FIELDS


# ---------------------------------------------------------------------- kinds
def _kinds() -> dict[str, tuple[str | None, str]]:
    """kind -> (table, or "*" for any covered table, or None for none; first|later|any|—)."""
    out: dict[str, tuple[str | None, str]] = {}
    for kind, table, entry, _ in _table("kinds"):
        k = _ticks(kind)[0]
        t = None if table == "—" else "*" if table == "any covered table" else _ticks(table)[0]
        assert k not in out, k
        out[k] = (t, entry)
    return out


def test_kinds_and_their_tables_match_the_code() -> None:
    kinds = _kinds()
    assert set(kinds) == lc.VALID_KINDS
    assert {k for k, (t, _) in kinds.items() if t is None} == lc.STRUCTURAL_KINDS
    for table in lc.COVERED:
        assert {k for k, (t, _) in kinds.items() if t in (table, "*")} == lc.TABLE_KINDS[table], table
    assert set(lc.TABLE_KINDS) == set(lc.COVERED)
    assert "row_uncovered" not in kinds and "`row_uncovered`" in SPEC     # named, and named as never valid
    for table, (first, later) in lc._TABLE_KINDS.items():
        assert kinds[first] == (table, "first") and kinds[later] == (table, "later")


# Covered values that drive the writer's choice of kind (ledgerchain._derive_kind).
_FIRST_CASES: dict[str, list[dict[str, Any]]] = {
    "recording_gaps": [{"kind": "within_segment", "end_utc": None}, {"kind": "between_runs", "end_utc": None},
                       {"kind": "between_runs", "end_utc": "x"}],
}
_LATER_CASES: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {
    "recording_runs": [({"ended_utc": None}, {"ended_utc": "x"}), ({"ended_utc": None}, {"ended_utc": None}),
                       ({"ended_utc": "x"}, {"ended_utc": "x"})],
    "recording_gaps": [({"end_utc": None}, {"end_utc": "x"}), ({"end_utc": "x"}, {"end_utc": "x"}),
                       ({"end_utc": None}, {"end_utc": None})],
}


@pytest.mark.parametrize("table", list(lc.COVERED))
def test_the_writer_only_writes_the_kinds_the_spec_lists_for_a_table(table: str) -> None:
    kinds = _kinds()
    firsts = {k for k, (t, e) in kinds.items() if t == table and e == "first"}
    laters = {k for k, (t, e) in kinds.items() if t == table and e == "later"}
    got_first = {lc._derive_kind(table, None, post) for post in _FIRST_CASES.get(table, [{}])}
    assert got_first == firsts
    if table in lc.INSERT_ONLY:
        assert not laters
    else:
        got_later = {lc._derive_kind(table, a, b) for a, b in _LATER_CASES.get(table, [({}, {})])}
        assert got_later == laters
    assert lc._derive_kind(table, {}, None) == "row_uncovered" and "row_uncovered" not in lc.VALID_KINDS


# ---------------------------------------------------------------------- allowed changes (section 7)
def _rules() -> dict[tuple[str, str], tuple[list[str], str]]:
    out: dict[tuple[str, str], tuple[list[str], str]] = {}
    for table, rule, cols, values in _table("transitions"):
        t = "any" if table == "any" else _ticks(table)[0]
        key = (t, _ticks(rule)[0])
        assert key not in out, key
        out[key] = ([] if cols == "—" else _ticks(cols), values)
    return out


KNOWN_RULES = {"insert-only", "raise-only", "free", "write-once", "set-once", "while-running",
               "write-once-while-running", "while-open", "count-up-while-open", "notes-while-open",
               "placeholder-reason-while-open", "transition"}


def test_the_allowed_changes_match_the_code() -> None:
    rules = _rules()
    assert {r for _, r in rules} <= KNOWN_RULES
    assert {t for t, _ in rules} - {"any"} <= set(lc.COVERED)
    cols = {k: frozenset(v[0]) for k, v in rules.items()}
    assert {t for t, r in rules if r == "insert-only"} == lc.INSERT_ONLY
    assert cols[("any", "raise-only")] == lc._RAISE_ONLY
    assert cols[("segments", "free")] == lc._SEG_FREE
    assert cols[("segments", "write-once")] == lc.SEGMENT_WRITE_ONCE
    assert cols[("segments", "set-once")] == lc._SEG_SET_ONCE
    assert cols[("recording_runs", "while-running")] == lc._RUN_END
    assert cols[("recording_runs", "write-once-while-running")] == lc._RUN_WRITE_ONCE
    assert cols[("recording_gaps", "while-open")] == lc._GAP_WHILE_OPEN
    assert cols[("recording_gaps", "count-up-while-open")] == {"attempts"}
    assert cols[("recording_gaps", "notes-while-open")] == {"detail"}
    notes = rules[("recording_gaps", "notes-while-open")][1]
    assert frozenset(_ticks(notes)) == lc._GAP_DETAIL_NOTES
    assert int(re.search(r"at most (\d+) characters", notes).group(1)) == lc._GAP_NOTE_MAX   # type: ignore[union-attr]
    assert cols[("recording_gaps", "placeholder-reason-while-open")] == {"reason"}
    assert _ticks(rules[("recording_gaps", "placeholder-reason-while-open")][1]) == [lc._GAP_PLACEHOLDER_REASON]
    spec_once: dict[str, tuple[frozenset[str], dict[str, frozenset[tuple[str, str]]]]] = {}
    for (t, r), (c, values) in rules.items():
        if t in ("any", "segments") or r not in ("set-once", "transition"):
            continue
        once, trans = spec_once.setdefault(t, (frozenset(), {}))
        if r == "set-once":
            spec_once[t] = (once | frozenset(c), trans)
        else:
            v = _ticks(values)
            assert len(c) == 1 and len(v) % 2 == 0
            trans[c[0]] = frozenset(zip(v[0::2], v[1::2]))
    assert spec_once == lc._SET_ONCE_RULES
    # every table with a later kind has at least one rule; the insert-only ones have nothing else
    for t in lc.COVERED:
        assert any(rt == t for rt, _ in rules), t
        if t in lc.INSERT_ONLY:
            assert [r for rt, r in rules if rt == t] == ["insert-only"]


def test_the_rules_as_written_behave_as_the_code() -> None:
    """Each rule of the table, applied as section 7 words it, against ledgerchain.illegal_changes."""
    rules = _rules()

    def ok(table: str, a: dict[str, Any], b: dict[str, Any]) -> bool:
        return not lc.illegal_changes(table, a, b)

    for (t, r), (cols, values) in rules.items():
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
            elif r == "transition":
                v = _ticks(values)
                for a, b in zip(v[0::2], v[1::2]):
                    assert ok(t, {c: a}, {c: b}) and not ok(t, {c: b}, {c: a}), (t, a, b)
    for t in lc.INSERT_ONLY:
        assert not ok(t, {"x": 1}, {"x": 1})
    for t in ("recording_runs", "segments", "recording_gaps"):             # raise-only, also once final
        assert ok(t, {"clock_anomaly": 0, "ended_utc": "e", "closed_utc": "e"},
                  {"clock_anomaly": 1, "ended_utc": "e", "closed_utc": "e"})
        assert not ok(t, {"clock_anomaly": 1}, {"clock_anomaly": 0})


# ---------------------------------------------------------------------- findings and results
def _codes_in_source() -> tuple[set[str], set[str], set[str]]:
    src = inspect.getsource(lc)
    altered = set(re.findall(r'self\.find\([^"()]*?"([a-z_]+)"', src))
    altered |= set(re.findall(r'rep\.findings\.append\(Finding\([^"()]*?"([a-z_]+)"', src))
    gaps = set(re.findall(r'self\.fault\([^"()]*?"([a-z_]+)"', src))
    unconfirmed = set(re.findall(r'unconfirmed\.append\(Finding\([^"()]*?"([a-z_]+)"', src))
    either = set(re.findall(r'self\.anchor_problem\([^"()]*?"([a-z_]+)"', src))
    return altered | either, gaps, unconfirmed | either


def test_finding_codes_and_their_results_match_the_code() -> None:
    altered, gaps, unconfirmed = _codes_in_source()
    assert altered and gaps and unconfirmed
    spec: dict[str, set[str]] = {"ALTERED": set(), "PROTECTION GAP": set(), "NOT CONFIRMED": set()}
    for code, result, _ in _table("findings"):
        for name in spec:
            if name in result:
                spec[name].add(_ticks(code)[0])
    assert spec["ALTERED"] == altered
    assert spec["PROTECTION GAP"] == gaps
    assert spec["NOT CONFIRMED"] == unconfirmed


def test_exit_statuses_are_as_written() -> None:
    rep = lc.VerifyReport(checked_utc="x")
    assert lc.exit_status(rep) == 0
    rep.faults.append(lc.Finding(1, "protection_gap", ""))
    assert lc.exit_status(rep) == 3
    rep.unconfirmed.append(lc.Finding(None, "drive_not_compared", ""))
    assert lc.exit_status(rep) == 2
    rep.findings.append(lc.Finding(0, "chain_empty", ""))
    assert lc.exit_status(rep) == 1
    for status, word in ((1, "ALTERED"), (2, "NOT CONFIRMED"), (3, "INTACT, WITH PROTECTION GAPS"), (0, "INTACT")):
        assert re.search(rf"^\| {re.escape(word)} \|.*\| {status} \|$", SPEC, re.M), word


# ---------------------------------------------------------------------- anchors and hashing
def test_the_anchor_line_format_is_the_code_s() -> None:
    assert _block("anchor-line") == lc._ANCHOR_RE.pattern
    head = lc.ChainHead(7, "ab" * 32, "2026-11-09T00:00:00.000000Z", "cd" * 32)
    line = f"2026-11-09T00:00:01.000000Z seq=7 hash={'ab' * 32} entry_utc={head.utc} reason=periodic chain={'cd' * 32}"
    m = re.match(_block("anchor-line"), line)
    assert m and m["chain"] == "cd" * 32 and m["reason"] == "periodic"
    assert lc.ZERO_HASH in SPEC and "| `v` | integer | `1` or `2`" in SPEC


def test_the_worked_example_hashes_as_written() -> None:
    entries: list[dict[str, str]] = []
    for line in _block("example").splitlines():
        k, _, v = line.partition(": ")
        if k == "seq":
            entries.append({})
        entries[-1][k] = v
    assert [int(e["seq"]) for e in entries] == [0, 1, 2]
    prev = lc.ZERO_HASH
    for e in entries:
        assert e["prev_hash"] == prev
        rec = e["record"]
        # independently: SHA-256 over ASCII(prev) || UTF-8(record)
        assert hashlib.sha256(prev.encode("ascii") + rec.encode("utf-8")).hexdigest() == e["entry_hash"]
        assert lc.entry_hash(prev, rec) == e["entry_hash"]
        r = json.loads(rec)
        assert lc.canonical_json(r) == rec
        assert lc.make_record(r["seq"], r["utc"], r["kind"], r["table"], r["key"], lc.canonical_json(r["data"])) == rec
        assert r["v"] == lc.entry_format(r["table"])                   # the example shows both formats
        if r["table"] is not None:
            assert lc.data_problem(r["table"], r["data"]) is None      # a snapshot of exactly the covered columns
        prev = e["entry_hash"]
    genesis = json.loads(entries[0]["record"])["data"]
    assert set(genesis["pre_existing_rows"]) == set(lc.COVERED)
    m = re.search(r"canonical form of\s+`([^`]+)` is\s+`([^`]+)`", SPEC)
    assert m and lc.canonical_json(json.loads(m.group(1))) == m.group(2)


def test_the_code_and_docs_07_point_to_the_specification() -> None:
    assert "docs/12_LEDGER_CHAIN_SPEC.md" in (lc.__doc__ or "")
    assert "12_LEDGER_CHAIN_SPEC.md" in (ROOT / "docs" / "07_SECURITY.md").read_text("utf-8")
