"""TC-LOG: the recording log's hash chain (claim CL-06), checked three ways on synthetic tampering.

    PYTHONPATH="src;tests;tests/unit;tests/integration" python validation/tests/integrity/tc_log.py <work folder>

<work>/site must have been made by make_site.py. Every case works on its own copy of the site.

For each case three checkers run, each as its own process:
* Sentinel:  python -m sentinel.ledgerchain verify --config <copy>/sentinel.toml (= Sentinel.exe ledger verify)
* verifier:  python -I tools/sentinel_verify.py ledger <copy>/data/sentinel.db
* std:       std_chain_check.ps1 (PowerShell/.NET SHA-256 and Get-FileHash; Python sqlite3 only to READ rows)

The tampering itself never uses Sentinel's or the verifier's code: records are edited as text (they are canonical
JSON, so changing a 64-hex value for another, or one value for another of the same form, keeps them canonical) and
hashes are recomputed with hashlib, as an attacker with SQLite and any SHA-256 tool would.

EXPECTED results are written here BEFORE the run, from docs/12 (sections cited per case) and docs/13 (the verifier
reports Sentinel's exit 3 as 2, otherwise the same result). "std" expectations follow the scope written in the
header of std_chain_check.ps1 (chain hashes, saved heads, sealed-segment rows and files only).
Heads given ("heads"):
  none   = no saved head at all: --no-local-anchors, no drive (as after an attacker also deleted chain_heads.log
           and status.json beside the database);
  local  = the heads Sentinel keeps beside the database (chain_heads.log, status.json), as copied;
  drives = --anchors-from the archive drive and the review drive (and --no-local-anchors).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import (RESULTS, copytree, env_record, flip_bit, sentinel_ledger_cli, ssum, std_chain,  # noqa: E402
                    verifier, vsum, write_config, write_json)

A, N, C, IG = "ALTERED", "NOT CONFIRMED", "INTACT", "INTACT WITH PROTECTION GAPS"
V_OF = {A: A, N: N, C: "CONSISTENT", IG: N}       # docs/13 section 5


# ----------------------------------------------------------------------------------------- attacker's tools
def db_of(case: Path) -> Path:
    return case / "data" / "sentinel.db"


def sql(case: Path, q: str, params: tuple = ()) -> list[Any]:
    c = sqlite3.connect(db_of(case))
    try:
        r = c.execute(q, params).fetchall()
        c.commit()
        return r
    finally:
        c.close()


def h(prev: str, record: str) -> str:
    return hashlib.sha256(prev.encode("ascii") + record.encode("utf-8")).hexdigest()


def last_entry(case: Path) -> tuple[int, str, str]:
    return sql(case, "SELECT seq, entry_hash, record FROM ledger_chain ORDER BY seq DESC LIMIT 1")[0]


def latest_record(case: Path, table: str, key: str) -> str:
    return sql(case, "SELECT record FROM ledger_chain WHERE ref_table=? AND ref_key=? ORDER BY seq DESC LIMIT 1",
               (table, key))[0][0]


def reseq(record: str, seq: int, kind: str | None = None, utc: str | None = None) -> str:
    """Give a canonical record a new top-level seq (and kind / utc), by text: the top-level members follow data."""
    m = re.search(r',"key":(null|"[^"]*"),"kind":"([a-z_]+)","seq":(\d+),"table":(null|"[^"]*"),"utc":"([^"]*)","v":1}$',
                  record)
    assert m, record[-200:]
    new = ',"key":%s,"kind":"%s","seq":%d,"table":%s,"utc":"%s","v":1}' % (
        m.group(1), kind or m.group(2), seq, m.group(4), utc or m.group(5))
    return record[:m.start()] + new


def append(case: Path, record: str, kind: str, table: str | None, key: str | None) -> int:
    seq, prev, _ = last_entry(case)
    n = seq + 1
    rec = reseq(record, n)
    sql(case, "INSERT INTO ledger_chain(seq, kind, ref_table, ref_key, record, prev_hash, entry_hash) "
              "VALUES (?,?,?,?,?,?,?)", (n, kind, table, key, rec, prev, h(prev, rec)))
    return n


def rebuild(case: Path, edit: Callable[[int, str], str]) -> None:
    """Rewrite every entry's record through ``edit`` and recompute every hash from entry 0 (key-less chain)."""
    c = sqlite3.connect(db_of(case))
    prev = "0" * 64
    for seq, rec in c.execute("SELECT seq, record FROM ledger_chain ORDER BY seq").fetchall():
        new = edit(seq, rec)
        eh = h(prev, new)
        c.execute("UPDATE ledger_chain SET record=?, prev_hash=?, entry_hash=? WHERE seq=?", (new, prev, eh, seq))
        prev = eh
    c.commit()
    c.close()


def a_segment(case: Path, i: int = 1) -> tuple[str, str]:
    r = sql(case, "SELECT segment_id, sha256 FROM segments WHERE state='FINALIZED' ORDER BY rowid")
    return r[i]


# ----------------------------------------------------------------------------------------- the cases
def t_genuine(case: Path) -> str:
    return "nothing changed"


def t_row_edit(case: Path) -> str:
    seg, sha = a_segment(case)
    sql(case, "UPDATE segments SET sha256=? WHERE segment_id=?", ("ee" * 32, seg))
    return f"segments.sha256 of {seg} set to ee..ee"


def t_uncovered_column(case: Path) -> str:
    seg, _ = a_segment(case)
    sql(case, "UPDATE segments SET last_audit_utc=? WHERE segment_id=?", ("2000-01-01T00:00:00.000000Z", seg))
    return f"segments.last_audit_utc (bookkeeping, not covered, docs/12 5.1) of {seg} changed"


def t_entry_edit(case: Path) -> str:
    seq, rec = sql(case, "SELECT seq, record FROM ledger_chain WHERE kind='segment_sealed' ORDER BY seq LIMIT 1")[0]
    sql(case, "UPDATE ledger_chain SET record=? WHERE seq=?", (rec.replace('"FINALIZED"', '"CORRUPT"', 1), seq))
    return f"entry {seq}: record edited (state FINALIZED -> CORRUPT), hashes left"


def t_entry_edit_rehash(case: Path) -> str:
    seq, rec, prev = sql(case, "SELECT seq, record, prev_hash FROM ledger_chain WHERE kind='segment_sealed' "
                               "ORDER BY seq LIMIT 1")[0]
    new = rec.replace('"FINALIZED"', '"CORRUPT"', 1)
    sql(case, "UPDATE ledger_chain SET record=?, entry_hash=? WHERE seq=?", (new, h(prev, new), seq))
    return f"entry {seq}: record edited and its own entry_hash recomputed"


def t_entry_delete(case: Path) -> str:
    sql(case, "DELETE FROM ledger_chain WHERE seq=30")
    return "entry 30 deleted"


def t_entry_reorder(case: Path) -> str:
    for q in ("UPDATE ledger_chain SET seq=-1 WHERE seq=20", "UPDATE ledger_chain SET seq=20 WHERE seq=21",
              "UPDATE ledger_chain SET seq=21 WHERE seq=-1"):
        sql(case, q)
    return "entries 20 and 21 swapped (seq exchanged)"


def t_truncate(case: Path) -> str:
    sql(case, "DELETE FROM ledger_chain WHERE seq >= 60")
    return "entries 60..end deleted (their rows left)"


def t_truncate_clean(case: Path) -> str:
    keys = [r[0] for r in sql(case, "SELECT ref_key FROM ledger_chain WHERE seq >= 62 AND ref_table='events'")]
    n = len(sql(case, "SELECT seq FROM ledger_chain WHERE seq >= 62"))
    sql(case, "DELETE FROM ledger_chain WHERE seq >= 62")
    sql(case, "DELETE FROM events WHERE event_id IN (%s)" % ",".join(keys))
    return f"entries 62..end ({n}) deleted AND their event rows {keys} deleted (a clean truncation)"


def _rebuild_seg(case: Path, new_genesis_utc: str | None = None) -> str:
    seg, sha = a_segment(case)
    sql(case, "UPDATE segments SET sha256=? WHERE segment_id=?", ("ee" * 32, seg))

    def edit(seq: int, rec: str) -> str:
        if seq == 0 and new_genesis_utc:
            rec = re.sub(r'"utc":"[^"]*","v":1}$', '"utc":"%s","v":1}' % new_genesis_utc, rec)
        if f'"key":"{seg}"' in rec:
            rec = rec.replace(f'"sha256":"{sha}"', f'"sha256":"{"ee" * 32}"')
        return rec
    rebuild(case, edit)
    return f"segment {seg} sha256 changed in the row AND in every entry; all hashes recomputed from entry 0" + (
        f"; entry 0's utc changed to {new_genesis_utc} (new log name)" if new_genesis_utc else "")


def t_rebuild(case: Path) -> str:
    return _rebuild_seg(case)


def t_rebuild_new_genesis(case: Path) -> str:
    return _rebuild_seg(case, "2026-12-12T00:00:00.000000Z")


def t_launder(case: Path) -> str:
    seg, sha = a_segment(case)
    sql(case, "UPDATE segments SET sha256=? WHERE segment_id=?", ("ee" * 32, seg))
    rec = latest_record(case, "segments", seg).replace(f'"sha256":"{sha}"', f'"sha256":"{"ee" * 32}"')
    rec = reseq(rec, 0, kind="segment_updated")
    n = append(case, rec, "segment_updated", "segments", seg)
    return f"segments.sha256 of {seg} edited and a well-formed segment_updated entry {n} appended for it"


def t_row_added(case: Path) -> str:
    sql(case, "INSERT INTO events(ts_utc, severity, category, code, message) VALUES "
              "('2026-12-12T02:40:00.000000Z','info','x','invented','not by the recorder')")
    return "an event row inserted with SQLite, no entry"


def t_row_deleted(case: Path) -> str:
    sql(case, "DELETE FROM events WHERE event_id=5")
    return "event row 5 deleted (its entry kept)"


def t_index_column(case: Path) -> str:
    sql(case, "UPDATE ledger_chain SET ref_key='nobody' WHERE seq=8")
    return "look-up column ref_key of entry 8 changed (not hashed; docs/12 section 2)"


def t_uncovered_table_entry(case: Path) -> str:
    rec = '{"data":{"note":"appended by hand"},"key":"1","kind":"event","seq":0,"table":"exports","utc":' \
          '"2026-12-12T03:00:00.000000Z","v":1}'
    n = append(case, rec, "event", "exports", "1")
    return f"entry {n} appended: kind event, table 'exports' (not a covered table; docs/12 9.2 step 8.2)"


def t_kind_table_mismatch(case: Path) -> str:
    seg, _ = a_segment(case)
    rec = reseq(latest_record(case, "segments", seg), 0, kind="run_started")
    n = append(case, rec, "run_started", "segments", seg)
    return f"entry {n} appended: kind run_started for table segments (8.2), data = the segment's snapshot unchanged"


def t_structural_null_data(case: Path) -> str:
    rec = '{"data":null,"key":null,"kind":"protection_gap","seq":0,"table":null,"utc":"2026-12-12T03:00:00.000000Z",' \
          '"v":1}'
    n = append(case, rec, "protection_gap", None, None)
    return f"entry {n} appended: kind protection_gap with data null (docs/12 9.2 step 8.4)"


def t_bool_attempts(case: Path) -> str:
    rec = latest_record(case, "recording_gaps", "2")
    assert '"attempts":1,' in rec and '"closed_utc":null' in rec
    r1 = reseq(rec.replace('"attempts":1,', '"attempts":true,'), 0, kind="gap_updated")
    n1 = append(case, r1, "gap_updated", "recording_gaps", "2")
    r2 = reseq(rec, 0, kind="gap_updated")
    n2 = append(case, r2, "gap_updated", "recording_gaps", "2")
    return (f"entries {n1}, {n2} appended for the open gap 2: attempts 1 -> true -> 1 (docs/12 7: count-up-while-open "
            f"needs integers, not true/false); the row is unchanged")


def t_bool_gap_detail(case: Path) -> str:
    rec = latest_record(case, "recording_gaps", "2")
    old = sql(case, "SELECT detail FROM recording_gaps WHERE gap_id=2")[0][0]
    d = json.loads(old)
    assert d.get("exit_code") == 0
    new = old.replace('"exit_code": 0', '"exit_code": false')[:-1] + ', "ended_by": "x"}'
    assert json.loads(new)["exit_code"] is False
    old_j, new_j = json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False)
    assert old_j in rec
    r1 = reseq(rec.replace('"detail":' + old_j, '"detail":' + new_j), 0, kind="gap_updated")
    n1 = append(case, r1, "gap_updated", "recording_gaps", "2")
    sql(case, "UPDATE recording_gaps SET detail=? WHERE gap_id=2", (new,))
    return (f"entry {n1} appended for the open gap 2 and the row changed to match: detail member exit_code 0 -> false "
            "and an ended_by note added (docs/12 7 notes-while-open: earlier members keep an EQUAL value, canonical JSON)")


def t_extra_member(case: Path) -> str:
    seg, _ = a_segment(case)
    rec = latest_record(case, "segments", seg)
    r1 = reseq(rec.replace('{"data":{', '{"data":{"aaa_extra":null,', 1), 0, kind="segment_updated")
    n1 = append(case, r1, "segment_updated", "segments", seg)
    n2 = append(case, reseq(rec, 0, kind="segment_updated"), "segment_updated", "segments", seg)
    return (f"entries {n1}, {n2} appended for {seg}: the first holds an extra member (null), the second the true "
            "snapshot (docs/12 9.2 step 8.10: data must be exactly the covered columns)")


def t_spool_file(case: Path) -> str:
    seg_rel = sql(case, "SELECT rel_path FROM segments WHERE state='FINALIZED' ORDER BY rowid LIMIT 1")[0][0]
    flip_bit(case / "spool" / seg_rel, 500)
    return f"one bit changed in the sealed file spool/{seg_rel}"


# id, title, tamper, heads, check_files, expected (sentinel, verifier, std), citation
CASES: list[tuple[str, str, Callable[[Path], str], str, bool, tuple[str, str, str], str]] = [
    ("TC-LOG-01", "genuine log, no head", t_genuine, "none", False, (C, "CONSISTENT", C), "docs/12 10"),
    ("TC-LOG-02", "genuine log, local heads", t_genuine, "local", False, (C, "CONSISTENT", C), "docs/12 8.3"),
    ("TC-LOG-03", "genuine log against archive + review drive", t_genuine, "drives", False, (C, "CONSISTENT", C),
     "docs/12 9.4"),
    ("TC-LOG-04", "edited row (sealed SHA-256)", t_row_edit, "none", False, (A, A, A), "docs/12 9.5 record_altered"),
    ("TC-LOG-05", "edited uncovered bookkeeping column", t_uncovered_column, "none", False, (C, "CONSISTENT", C),
     "docs/12 5.1 (not covered: documented limit)"),
    ("TC-LOG-06", "edited entry, hashes left", t_entry_edit, "none", False, (A, A, A), "docs/12 9.2 step 5 entry_altered"),
    ("TC-LOG-07", "edited entry, own hash recomputed", t_entry_edit_rehash, "none", False, (A, A, A),
     "docs/12 9.2 step 4 link_broken"),
    ("TC-LOG-08", "deleted entry", t_entry_delete, "none", False, (A, A, A), "docs/12 9.2 step 1 entry_missing"),
    ("TC-LOG-09", "reordered entries", t_entry_reorder, "none", False, (A, A, A), "docs/12 9.2 step 3/4"),
    ("TC-LOG-10", "truncated chain (rows left), no head", t_truncate, "none", False, (A, A, C),
     "docs/12 9.6 record_unlogged"),
    ("TC-LOG-11", "truncated chain (rows left), drive heads", t_truncate, "drives", False, (A, A, A),
     "docs/12 9.3 log_truncated"),
    ("TC-LOG-12", "clean truncation (entries and rows), no head", t_truncate_clean, "none", False, (C, "CONSISTENT", C),
     "docs/12 9.3 + docs/07 limits: only a saved head shows it (documented limit)"),
    ("TC-LOG-13", "clean truncation, drive heads", t_truncate_clean, "drives", False, (A, A, A),
     "docs/12 9.3 log_truncated"),
    ("TC-LOG-14", "chain rebuilt, NO external head", t_rebuild, "none", False, (C, "CONSISTENT", C),
     "CL-06 limits: key-less chain (documented limit; a PASS shows the limit, not detection)"),
    ("TC-LOG-15", "chain rebuilt, local heads still beside the database", t_rebuild, "local", False, (A, A, C),
     "docs/12 8.3 (local heads always compared); std reads no local heads"),
    ("TC-LOG-16", "chain rebuilt, drive heads", t_rebuild, "drives", False, (A, A, A), "docs/12 9.4 anchor_mismatch"),
    ("TC-LOG-17", "chain rebuilt from a new entry 0, drive heads", t_rebuild_new_genesis, "drives", False, (N, N, A),
     "docs/12 9.4 anchor_other_log, drive_not_compared; std also reads the custody form's fingerprint, which names no "
     "log and is compared like a head given by hand (docs/12 8.3) -> ALTERED"),
    ("TC-LOG-18", "row edit laundered by an appended well-formed entry", t_launder, "none", False, (A, A, A),
     "docs/12 7 write-once illegal_change; std (given the spool): file_differs_from_chain (see STD_SPOOL)"),
    ("TC-LOG-19", "row added outside the recorder", t_row_added, "none", False, (A, A, C), "docs/12 9.6 record_unlogged"),
    ("TC-LOG-20", "row deleted", t_row_deleted, "none", False, (A, A, C), "docs/12 9.5 record_deleted"),
    ("TC-LOG-21", "look-up column edited", t_index_column, "none", False, (A, A, C),
     "docs/12 2 + 9.2 step 6 entry_index_altered"),
    ("TC-LOG-22", "appended entry for a table that is not covered", t_uncovered_table_entry, "none", False, (A, A, C),
     "docs/12 9.2 step 8.2 illegal_entry"),
    ("TC-LOG-23", "appended entry whose kind is not listed for its table", t_kind_table_mismatch, "none", False,
     (A, A, C), "docs/12 9.2 step 8.2 illegal_entry"),
    ("TC-LOG-24", "appended protection_gap with data null", t_structural_null_data, "none", False, (A, A, C),
     "docs/12 9.2 step 8.4 illegal_entry"),
    ("TC-LOG-25", "open gap attempts 1 -> true -> 1", t_bool_attempts, "none", False, (A, A, C),
     "docs/12 7 count-up-while-open (true/false are not integers) illegal_change"),
    ("TC-LOG-26", "open gap detail member 0 -> false with a note", t_bool_gap_detail, "none", False, (A, A, C),
     "docs/12 7 notes-while-open (equal by canonical JSON) illegal_change"),
    ("TC-LOG-27", "entry data with an extra member, then the true snapshot", t_extra_member, "none", False, (A, A, C),
     "docs/12 9.2 step 8.10 illegal_entry"),
    ("TC-LOG-28", "sealed file on the recording computer changed (one bit), --check-files", t_spool_file, "none", True,
     (A, "CONSISTENT", A), "docs/12 9.7 file_altered; docs/13 4: the verifier does not check spool files"),
]
# TC-LOG-18, std: the appended entry makes the segment row equal its latest entry, so the procedure's row check
# passes; but with -Spool it compares the file with the latest entry's sha256 -> file_differs_from_chain. The std
# run of TC-LOG-18 is given the spool, so A is expected (the file no longer matches the laundered value).
STD_SPOOL = {"TC-LOG-18", "TC-LOG-28"}


def run(work: Path) -> int:
    site = work / "site"
    cases_dir = work / "log_cases"
    cases_dir.mkdir(exist_ok=True)
    results = []
    for cid, title, tamper, heads, check_files, (e_s, e_v, e_std), cite in CASES:
        case = copytree(site, cases_dir / cid)
        cfg = json.loads((site / "site.json").read_text("utf-8"))
        # the configuration points at this copy
        text = (site / "sentinel.toml").read_text("utf-8").replace(str(site).replace("\\", "\\\\"),
                                                                   str(case).replace("\\", "\\\\"))
        (case / "sentinel.toml").write_text(text, "utf-8")
        what = tamper(case)
        drives = [case / "archive_A", case / "review"] if heads == "drives" else []
        s = sentinel_ledger_cli(case / "sentinel.toml", anchors_from=drives, no_local=(heads != "local"),
                                check_files=check_files)
        vargs: list[Any] = ["ledger", db_of(case)]
        for d in drives:
            vargs += ["--anchors-from", d]
        if heads != "local":
            vargs.append("--no-local-anchors")
        v = verifier(*vargs)
        std = std_chain(db_of(case), anchors_from=drives, spool=(case / "spool") if cid in STD_SPOOL else None)
        got = (s["result"], v["result"], std.get("verdict"))
        ok = [got[0] == e_s, got[1] == e_v, got[2] == e_std]
        same_first = None
        if s["result"] == A and v["result"] == A:
            same_first = (s.get("first_problem") or {}).get("position") == (v.get("first_problem") or {}).get("position")
        results.append({
            "id": cid, "title": title, "citation": cite, "tampering": what, "heads": heads, "check_files": check_files,
            "expected": {"sentinel": e_s, "verifier": e_v, "std": e_std},
            "actual": {"sentinel": ssum(s), "verifier": vsum(v),
                       "std": {k: std.get(k) for k in ("verdict", "entries_confirmed", "first_problem",
                                                         "not_confirmed", "getfilehash_agrees", "files_checked")}},
            "verdict_per_checker": {"sentinel": "PASS" if ok[0] else "FAIL", "verifier": "PASS" if ok[1] else "FAIL",
                                    "std": "PASS" if ok[2] else "FAIL"},
            "same_first_position_sentinel_verifier": same_first,
        })
        print(f"{cid:10} {title[:58]:58} S={got[0]:<14} V={got[1]:<14} std={got[2]:<14} "
              f"{'/'.join(('ok' if x else 'FAIL') for x in ok)}")
    write_json(RESULTS / "tc_log_results.json", {"environment": env_record(), "cases": results})
    shutil.rmtree(cases_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
