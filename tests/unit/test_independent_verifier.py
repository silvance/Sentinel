"""tools/sentinel_verify.py, the independent verifier (docs/13), against the real Sentinel code.

Sentinel itself makes the ledgers, archive drives and review exports (synthetic sealed segments, no
FFmpeg except in the picture tests). The verifier runs as a subprocess with ``python -I`` (no
PYTHONPATH, so it cannot import Sentinel), the way an examiner runs it. Every test checks that the two
implementations agree: on genuine data both find everything consistent; after tampering both find it.
Exit statuses are compared after mapping Sentinel's 3 (intact with protection gaps) to the verifier's 2.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from archive_helpers import FakeEjector, SwitchLocator, check_drive, claimed, drain, make_drive
from conftest import make_config, requires_ffmpeg
from sentinel import ledgerchain as lc
from sentinel.archive import layout
from sentinel.archive.worker import ArchiveWorker
from sentinel.db import Ledger
from sentinel.export.engine import ReviewExporter
from sentinel.export.ledger import ExportLedger, NewItem
from sentinel.export.target import ExportTarget
from tools.archive_bench import add_synthetic_run

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "sentinel_verify.py"
SIZE = 200_000


def _tool_module() -> Any:
    spec = importlib.util.spec_from_file_location("sentinel_verify_under_test", TOOL)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def verify(*args: Any) -> tuple[int, dict[str, Any]]:
    """Run the verifier the way an examiner does: its own process, isolated from Sentinel."""
    cp = subprocess.run([sys.executable, "-I", str(TOOL), *map(str, args), "--json"], capture_output=True,
                        timeout=300, cwd=str(TOOL.parent))
    assert cp.stdout, cp.stderr.decode("utf-8", "replace")
    doc = json.loads(cp.stdout.decode("utf-8"))
    assert doc["exit_code"] == cp.returncode
    return cp.returncode, doc


def verify_text(*args: Any) -> tuple[int, str]:
    cp = subprocess.run([sys.executable, "-I", str(TOOL), *map(str, args)], capture_output=True, timeout=300)
    return cp.returncode, cp.stdout.decode("utf-8", "replace")


def codes(doc: dict[str, Any]) -> set[str]:
    return {p["code"] for p in doc["problems"]}


def problem_paths(doc: dict[str, Any], code: str) -> set[str]:
    return {p.get("path") for p in doc["problems"] if p["code"] == code}


# ------------------------------------------------------------------ Sentinel's side
def sentinel_ledger(db: Path, drives: tuple[Path, ...] = (), expect: tuple[str, ...] = ()) -> tuple[int, Any]:
    anchors: list[lc.Anchor] = []
    for d in drives:
        anchors += lc.anchors_from(d)[0]
    anchors += [lc.parse_expected_head(x) for x in expect]
    rep = lc.verify_ledger(db, anchors=anchors, drives=[str(d) for d in drives], camera_id="CAM01")
    return {0: 0, 1: 1, 2: 2, 3: 2}[lc.exit_status(rep)], rep


def assert_ledgers_agree(db: Path, drives: tuple[Path, ...] = (), expect: tuple[str, ...] = ()) -> tuple[int, Any, Any]:
    s_code, s_rep = sentinel_ledger(db, drives, expect)
    args: list[Any] = ["ledger", db]
    for d in drives:
        args += ["--anchors-from", d]
    for x in expect:
        args += ["--expect-head", x]
    v_code, doc = verify(*args)
    assert v_code == s_code, (v_code, doc["problems"], doc["not_checked"], s_rep.render_text())
    if s_code == 1:
        assert doc["first_problem"]["position"] == s_rep.first.position, (doc["first_problem"], s_rep.first)
    if s_rep.head is not None and doc["head"] is not None and s_code != 1:
        assert (doc["head"]["seq"], doc["head"]["hash"]) == (s_rep.head.seq, s_rep.head.hash)
    return s_code, s_rep, doc


def _sql(db: Path, sql: str, params: tuple = ()) -> None:
    c = sqlite3.connect(db)
    try:
        c.execute(sql, params)
        c.commit()
    finally:
        c.close()


def _writable(p: Path) -> None:
    os.chmod(p, stat.S_IREAD | stat.S_IWRITE)      # copies on drives are sealed read-only


def _flip_byte(p: Path, at: int = 1000) -> None:
    _writable(p)
    with open(p, "r+b") as fh:
        fh.seek(at)
        b = fh.read(1)
        fh.seek(at)
        fh.write(bytes([b[0] ^ 0x01]))


# ------------------------------------------------------------------ data made by the real Sentinel code
class Site:
    """One recording computer: a ledger with sealed segments (and their per-picture lists), copied to an
    archive drive by the real ArchiveWorker, which also saves the log head on the drive."""

    def __init__(self, tmp: Path, segments: int = 4) -> None:
        self.tmp = tmp
        self.cfg = make_config(tmp, archive={"enabled": True, "drive_path": str(tmp / "unused"),
                                             "require_drive_marker": False, "reserve_free_mb": 0.0,
                                             "poll_interval_s": 0.05, "chunk_mib": 1, "fsync_every_mib": 2,
                                             "max_rate_mb_s": 1000.0, "resume_policy": "this_drive"})
        self.db = self.cfg.data_path / "sentinel.db"
        self.ledger = Ledger(self.db)
        self.ids = add_synthetic_run(self.ledger, self.cfg, segments, SIZE, sidecars=True)
        self.drive = make_drive(tmp, "A")
        self.root = Path(self.drive.root)

    def worker(self, locator: SwitchLocator | None = None) -> ArchiveWorker:
        return ArchiveWorker(self.cfg, ledger=self.ledger, locator=locator or SwitchLocator(self.drive),
                             allow_same_volume=True, lower_own_priority=False, remover=FakeEjector())

    def archive(self, swap: bool = True) -> str:
        w = self.worker()
        drain(w)
        if swap:
            w.request_swap()
            assert w.step() == "swapped"
        return str(self.ledger.query("SELECT drive_id FROM archive_copies LIMIT 1")[0]["drive_id"])

    def close(self) -> None:
        self.ledger.close()


@pytest.fixture()
def site(tmp_path: Path):  # noqa: ANN201
    s = Site(tmp_path)
    yield s
    s.close()


def _review_export(site: Site, name: str = "REV") -> tuple[ExportTarget, str]:
    """A review export of the site's sealed originals (and their per-picture lists) written by the real
    ReviewExporter: the batch is planned here (originals only, so no FFmpeg is needed) and the exporter
    copies, reads back, writes README, summary, manifests and SHA256SUMS."""
    root = site.tmp / f"review_{name}"
    root.mkdir()
    target = ExportTarget(root, {"drive_uuid": f"rev-{name}", "label": name})
    xl = ExportLedger(site.ledger)
    drive = xl.upsert_drive(target)
    segs = [dict(site.ledger.get_segment(s)) for s in site.ids]
    items = []
    for s in segs:
        items.append(NewItem("original", f"Originals/{s['rel_path']}", segment_id=s["segment_id"],
                             source_rel_path=s["rel_path"], expected_sha256=s["sha256"], planned_bytes=SIZE))
        items.append(NewItem("framehash", f"Originals/{s['framehash_rel_path']}", segment_id=s["segment_id"],
                             source_rel_path=s["framehash_rel_path"], expected_sha256=s["framehash_sha256"],
                             planned_bytes=(site.cfg.spool_path / s["framehash_rel_path"]).stat().st_size))
    xl.create_batch(camera_id=site.cfg.camera.id, drive_id=drive, interval_start_utc=segs[0]["start_utc"],
                    interval_end_utc=segs[-1]["end_utc"], display_timezone="UTC", operator_id="op-1",
                    app_version="test", ffmpeg_version=None, stamp="2026-12-11_120000_UTC", plan={}, items=items)
    res = ReviewExporter(site.cfg, target, ledger=site.ledger, ffmpeg_version="test", allow_same_volume=True).run()
    assert res.state == "COMPLETE", res
    return target, drive


# ================================================================== canonical JSON: the same text as Sentinel's
def test_canonical_json_is_the_same_text_as_sentinels() -> None:
    v = _tool_module()
    samples: list[Any] = [None, True, False, 0, -0.0, 1, -1, 2 ** 60, 5.0, 0.5, 1e-7, 1e21, 1e20, 123.456, -0.000001,
                          1.5e300, 5e-324, 1.7976931348623157e308, "", "a\"b\\c\n\r\t\b\f\x00\x1f\x7f", "é€😀",
                          " ", {"b": 1, "a": [1, 2.5, {"z": None}]}, {"é": 1, "e": 2, "ü": 3},
                          b"\x00\xff", float("nan"), float("inf")]
    for x in samples:
        assert v.canonical(x) == lc.canonical_json(x), x
    rng = __import__("random").Random(20261211)
    for _ in range(5000):                              # random doubles, every exponent range
        x = struct.unpack(">d", rng.getrandbits(64).to_bytes(8, "big"))[0]
        assert v.canonical(x) == lc.canonical_json(x), x.hex()


def test_the_verifier_imports_nothing_from_sentinel() -> None:
    text = TOOL.read_text("utf-8")
    assert "import sentinel" not in text and "from sentinel" not in text
    import ast
    ast.parse(text, feature_version=(3, 8))           # runs on Python 3.8 and later (grammar)


# ================================================================== recording log
def test_genuine_log_is_consistent_in_both(site: Site) -> None:
    site.archive()
    site.close()
    code, rep, doc = assert_ledgers_agree(site.db, drives=(site.root,))
    assert code == 0 and doc["problems"] == [] and doc["heads_compared"] >= 1
    head = lc.current_chain_head(site.db)
    assert head is not None
    assert doc["head"] == {"seq": head.seq, "hash": head.hash, "utc": head.utc, "chain": head.chain}
    # an explicit head, as written down from "Sentinel ledger head"
    assert assert_ledgers_agree(site.db, expect=(f"{head.seq}:{head.hash}",))[0] == 0
    rc, text = verify_text("ledger", site.db)
    assert rc == 0 and "RESULT: CONSISTENT" in text


def test_edited_ledger_row_is_found_by_both(site: Site) -> None:
    site.archive()
    site.close()
    _sql(site.db, "UPDATE segments SET sha256=? WHERE segment_id=?", ("ee" * 32, site.ids[1]))
    code, rep, doc = assert_ledgers_agree(site.db, drives=(site.root,))
    assert code == 1 and "record_altered" in codes(doc)


def test_edited_chain_entry_is_found_by_both(site: Site) -> None:
    site.archive()
    site.close()
    c = sqlite3.connect(site.db)
    seq, rec = c.execute("SELECT seq, record FROM ledger_chain WHERE ref_table='segments' "
                         "ORDER BY seq LIMIT 1").fetchone()
    c.close()
    _sql(site.db, "UPDATE ledger_chain SET record=? WHERE seq=?", (rec.replace('"FINALIZED"', '"CORRUPT"'), seq))
    code, rep, doc = assert_ledgers_agree(site.db)
    assert code == 1 and doc["first_problem"]["code"] == "entry_altered" and doc["first_problem"]["position"] == seq
    # ... the attacker also recomputes that entry's own hash: the next entry no longer links to it
    prev = sqlite3.connect(site.db).execute("SELECT prev_hash, record FROM ledger_chain WHERE seq=?", (seq,)).fetchone()
    _sql(site.db, "UPDATE ledger_chain SET entry_hash=? WHERE seq=?", (lc.entry_hash(prev[0], prev[1]), seq))
    code, rep, doc = assert_ledgers_agree(site.db)
    assert code == 1 and doc["first_problem"]["code"] == "link_broken"


def test_deleted_and_reordered_chain_entries_are_found_by_both(site: Site) -> None:
    site.archive()
    site.close()
    work = site.tmp / "copy.db"
    shutil.copy2(site.db, work)
    _sql(work, "DELETE FROM ledger_chain WHERE seq=6")
    code, _rep, doc = assert_ledgers_agree(work)
    assert code == 1 and doc["first_problem"]["code"] == "entry_missing" and doc["first_problem"]["position"] == 6
    shutil.copy2(site.db, work)
    for sql in ("UPDATE ledger_chain SET seq=-1 WHERE seq=5", "UPDATE ledger_chain SET seq=5 WHERE seq=9",
                "UPDATE ledger_chain SET seq=9 WHERE seq=-1"):
        _sql(work, sql)
    code, _rep, doc = assert_ledgers_agree(work)
    assert code == 1 and doc["first_problem"]["code"] == "entry_out_of_place"


def test_truncated_chain_is_found_by_both(site: Site) -> None:
    site.archive()
    site.close()
    heads, _ = lc.anchors_from(site.root)
    cut = max(h.seq for h in heads) - 2                    # below the last head saved on the archive drive
    _sql(site.db, "DELETE FROM ledger_chain WHERE seq >= ?", (cut,))
    code, rep, doc = assert_ledgers_agree(site.db, drives=(site.root,))
    assert code == 1 and {"log_truncated", "record_unlogged"} <= codes(doc)
    assert doc["first_problem"]["position"] == cut
    # Without any saved head the rows the cut no longer covers still show it.
    code, rep, doc = assert_ledgers_agree(site.db)
    assert code == 1 and codes(doc) == {"record_unlogged"}


def _rebuild_chain(db: Path, seg: str, new_sha: str, new_genesis_utc: str | None = None) -> None:
    """What a capable attacker does: change a row AND rebuild a consistent chain from entry 0."""
    _sql(db, "UPDATE segments SET sha256=? WHERE segment_id=?", (new_sha, seg))
    c = sqlite3.connect(db)
    prev = lc.ZERO_HASH
    for seq, rec in c.execute("SELECT seq, record FROM ledger_chain ORDER BY seq").fetchall():
        r = json.loads(rec)
        if r["table"] == "segments" and r["key"] == seg:
            r["data"]["sha256"] = new_sha
        if seq == 0 and new_genesis_utc:
            r["utc"] = new_genesis_utc
        text = lc.canonical_json(r)
        h = lc.entry_hash(prev, text)
        c.execute("UPDATE ledger_chain SET record=?, prev_hash=?, entry_hash=? WHERE seq=?", (text, prev, h, seq))
        prev = h
    c.commit()
    c.close()


def test_rebuilt_chain_differs_from_the_head_on_the_drive_in_both(site: Site) -> None:
    site.archive()
    site.close()
    _rebuild_chain(site.db, site.ids[0], "ee" * 32)
    # Honest limit, the same in both: with no saved head a rebuilt chain is self-consistent.
    assert assert_ledgers_agree(site.db)[0] == 0
    code, rep, doc = assert_ledgers_agree(site.db, drives=(site.root,))
    assert code == 1 and "head_mismatch" in codes(doc) and rep.first.code == "anchor_mismatch"


def test_chain_rebuilt_from_a_new_first_entry_is_not_confirmed_by_either(site: Site) -> None:
    """The heads on the drive then name another log (chain=...): neither implementation compares them,
    and neither reports the log as consistent with the drive."""
    site.archive()
    site.close()
    _rebuild_chain(site.db, site.ids[0], "ee" * 32, new_genesis_utc="2026-12-11T00:00:00.000000Z")
    code, rep, doc = assert_ledgers_agree(site.db, drives=(site.root,))
    assert code == 2 and {"head_other_log", "drive_not_compared"} <= {p["code"] for p in doc["not_checked"]}


def test_forged_appended_entry_breaking_the_recorder_rules_is_found_by_both(site: Site) -> None:
    """A sealed segment's SHA-256 edited, plus one well-formed entry appended for the edit (review finding C1)."""
    site.archive()
    site.close()
    _sql(site.db, "UPDATE segments SET sha256=? WHERE segment_id=?", ("ee" * 32, site.ids[0]))
    c = sqlite3.connect(site.db)
    c.row_factory = sqlite3.Row
    row = c.execute("SELECT * FROM segments WHERE segment_id=?", (site.ids[0],)).fetchone()
    head = c.execute("SELECT seq, entry_hash, record FROM ledger_chain ORDER BY seq DESC LIMIT 1").fetchone()
    utc = json.loads(head["record"])["utc"]
    record = lc.make_record(head["seq"] + 1, utc, "segment_updated", "segments", site.ids[0],
                            lc.canonical_json(lc.projection("segments", row)))
    c.execute("INSERT INTO ledger_chain(seq, kind, ref_table, ref_key, record, prev_hash, entry_hash) VALUES "
              "(?,?,?,?,?,?,?)", (head["seq"] + 1, "segment_updated", "segments", site.ids[0], record,
                                  head["entry_hash"], lc.entry_hash(head["entry_hash"], record)))
    c.commit()
    c.close()
    code, rep, doc = assert_ledgers_agree(site.db)
    assert code == 1 and codes(doc) == {"illegal_change"}


def test_row_added_outside_the_recorder_is_found_by_both(site: Site) -> None:
    site.archive()
    site.close()
    _sql(site.db, "INSERT INTO events(ts_utc, severity, category, code, message) VALUES "
                  "('2026-12-11T00:00:00.000000Z', 'info', 'x', 'invented', 'not by the recorder')")
    code, rep, doc = assert_ledgers_agree(site.db)
    assert code == 1 and codes(doc) == {"record_unlogged"}


def test_protection_gaps_are_not_confirmed_by_either_and_illegal_changes_across_them_are_found(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chain entry that could not be written (disk error): Sentinel says INTACT WITH PROTECTION GAPS (exit 3),
    the verifier NOT CONFIRMED (exit 2); a change across the gap that the recorder never makes is ALTERED in both."""
    from sentinel.models import SegmentState
    from test_ledgerchain import _closed_segment, _fail_once, _run, _sealed_segment

    path = tmp_path / "sentinel.db"
    led = Ledger(path)
    _run(led, "R1")
    s = _closed_segment(led)
    _fail_once(monkeypatch, "record_change", sqlite3.OperationalError("disk I/O error"))
    led.seal(s, SegmentState.FINALIZED, {"sha256": "ab" * 32, "size_bytes": 10}, [], None, [])
    code, _rep, doc = assert_ledgers_agree(path)
    assert code == 2 and [p["code"] for p in doc["not_checked"]] == ["not_yet_protected"]
    led.update_segment(s, content_sha256="cd" * 32)          # the next write re-records the row
    code, _rep, doc = assert_ledgers_agree(path)
    assert code == 2 and [p["code"] for p in doc["not_checked"]] == ["protection_gap"]
    s2 = _sealed_segment(led, "R1", 1)
    _fail_once(monkeypatch, "record_change", sqlite3.OperationalError("disk I/O error"))
    led.update_segment(s2, content_sha256="cd" * 32)
    _sql(path, "UPDATE segments SET sha256=? WHERE segment_id=?", ("ee" * 32, s2))   # someone uses the window
    assert assert_ledgers_agree(path)[0] == 1
    led.update_segment(s2, audit_status="ok")
    led.close()
    code, _rep, doc = assert_ledgers_agree(path)
    assert code == 1 and doc["first_problem"]["code"] == "illegal_change"


def test_missing_or_unreadable_database_cannot_be_checked(tmp_path: Path) -> None:
    assert verify("ledger", tmp_path / "nothing.db")[0] == 2
    (tmp_path / "junk.db").write_bytes(b"not a database at all" * 100)
    assert verify("ledger", tmp_path / "junk.db")[0] == 2
    rc, _ = verify_text("ledger", tmp_path / "x.db", "--expect-head", "nonsense")    # a usage error
    assert rc == 2


# ================================================================== archive drive
def test_genuine_archive_drive_is_consistent_and_matches_sentinels_records(site: Site) -> None:
    drive_id = site.archive()
    check_drive(site.root, site.ledger, drive_id, complete=True)        # Sentinel's own view of the drive
    code, doc = verify("drive", site.root)
    assert code == 0, doc["problems"]
    assert doc["files"] == claimed(site.ledger, drive_id)               # the same files with the same SHA-256
    assert doc["files_unlisted"] == 0
    head = lc.current_chain_head(site.db)
    assert head is not None and any(h["chain"] == head.chain for h in doc["heads"])
    rc, text = verify_text("drive", site.root)
    assert rc == 0 and "RESULT: CONSISTENT" in text and "Recording-log heads saved on this drive" in text


def test_archive_drive_documented_only_by_the_journal_is_consistent(site: Site) -> None:
    """Copies verified after the index was written are listed in verified_journal.csv only."""
    drive_id = site.archive(swap=False)
    index = json.loads((site.root / layout.index_files("CAM01")["json"]).read_bytes())
    assert index["copies"] == []                                       # written at attach, before the copies
    code, doc = verify("drive", site.root)
    assert code == 0, doc["problems"]
    assert doc["files"] == claimed(site.ledger, drive_id)


def test_changed_byte_in_an_archived_video_is_found(site: Site) -> None:
    drive_id = site.archive()
    rel = next(p for p in claimed(site.ledger, drive_id) if p.endswith(".ts"))
    _flip_byte(site.root / rel)
    code, doc = verify("drive", site.root)
    assert code == 1 and problem_paths(doc, "file_altered") == {rel}
    # Sentinel's record of the copy says the same: the file no longer has the SHA-256 it was verified with.
    assert hashlib.sha256((site.root / rel).read_bytes()).hexdigest() != claimed(site.ledger, drive_id)[rel]


def test_deleted_archive_file_is_found_and_sentinel_marks_it_lost(site: Site) -> None:
    drive_id = site.archive(swap=False)                 # not swapped: Sentinel reconciles it at the next attach
    rel = next(p for p in claimed(site.ledger, drive_id) if p.endswith(".ts"))
    _writable(site.root / rel)
    (site.root / rel).unlink()
    code, doc = verify("drive", site.root)
    assert code == 1 and problem_paths(doc, "file_missing") == {rel}
    loc = SwitchLocator(None)                           # the drive was taken out ...
    w = site.worker(loc)
    w.step()
    loc.target = site.drive                             # ... and comes back: Sentinel reconciles it on attach
    w.step()
    lost = site.ledger.query("SELECT state FROM archive_copies WHERE path=? ORDER BY copy_id", (rel,))
    assert lost[0]["state"] == "LOST"


def test_added_file_on_archive_drive_is_found(site: Site) -> None:
    drive_id = site.archive()
    extra = site.root / "Sentinel" / "CAM01" / "planted.ts"
    extra.write_bytes(b"\x47" * 188 * 10)
    code, doc = verify("drive", site.root)
    assert code == 1 and problem_paths(doc, "file_unlisted") == {"Sentinel/CAM01/planted.ts"}
    assert "Sentinel/CAM01/planted.ts" not in claimed(site.ledger, drive_id)


def test_altered_file_with_its_checksum_line_rewritten_still_disagrees_with_the_index(site: Site) -> None:
    drive_id = site.archive()
    rel = next(p for p in claimed(site.ledger, drive_id) if p.endswith(".ts"))
    _flip_byte(site.root / rel)
    sums = site.root / layout.index_files("CAM01")["sums"]
    _writable(sums)
    new = hashlib.sha256((site.root / rel).read_bytes()).hexdigest()
    sums.write_text(sums.read_text("utf-8").replace(claimed(site.ledger, drive_id)[rel], new), "utf-8")
    code, doc = verify("drive", site.root)
    assert code == 1 and {"file_altered", "lists_disagree"} <= codes(doc)


def test_files_sentinel_and_the_os_add_outside_the_lists_are_not_problems(site: Site) -> None:
    site.archive()
    (site.root / "Sentinel" / "CAM01" / "Thumbs.db").write_bytes(b"x")
    day = next(p for p in (site.root / "Sentinel" / "CAM01").iterdir() if p.is_dir() and p.name[0].isdigit())
    (day / "unfinished.ts.partial").write_bytes(b"x")
    (site.root / "System Volume Information").mkdir()
    (site.root / "System Volume Information" / "IndexerVolumeGuid").write_bytes(b"x")
    assert (site.root / layout.START_HERE).is_file() and (site.root / layout.WATCH_DIR).is_dir()
    code, doc = verify("drive", site.root)
    assert code == 0, doc["problems"]
    assert any("Thumbs.db" in n for n in doc["notes"]) and any(".partial" in n for n in doc["notes"])


def test_a_folder_that_is_not_a_sentinel_drive_cannot_be_checked(tmp_path: Path) -> None:
    (tmp_path / "x.txt").write_text("x")
    code, doc = verify("drive", tmp_path)
    assert code == 2 and doc["not_checked"][0]["code"] == "nothing_found"
    assert verify("drive", tmp_path / "absent")[0] == 2


# ================================================================== review drive
def test_genuine_review_export_is_consistent_and_matches_sentinels_records(site: Site) -> None:
    target, _drive = _review_export(site)
    root = Path(target.root)
    code, doc = verify("drive", root)
    assert code == 0, doc["problems"]
    items = site.ledger.query("SELECT i.dest_rel_path, i.sha256 FROM export_items i JOIN export_batches b "
                              "ON b.batch_id=i.batch_id WHERE i.state='VERIFIED'")
    verified = {r["dest_rel_path"]: r["sha256"] for r in items}
    sums_rel = next(p for p in verified if p.endswith("/SHA256SUMS.txt"))
    # SHA256SUMS.txt lists every file but itself; the verifier reports it with the other lists.
    # The chain-of-custody form is an export item but in no list on the drive (hardening 2026-12-11); it is
    # checked by what it states (test_the_custody_form_is_checked_against_the_drive_not_ignored).
    assert doc["files"] == {p: h for p, h in verified.items()
                            if p != sums_rel and not p.startswith("Chain_of_Custody_")}
    # The lists not covered by any list are reported with their SHA-256, which Sentinel's log also holds.
    batch = site.ledger.query("SELECT * FROM export_batches")[0]
    lists = {x["path"]: x["sha256"] for x in doc["lists"]}
    assert lists[batch["manifest_rel_path"]] == batch["manifest_sha256"]
    assert lists[sums_rel] == batch["sums_sha256"] == verified[sums_rel]
    manifest = json.loads((root / batch["manifest_rel_path"]).read_bytes())
    assert [(h["seq"], h["hash"]) for h in doc["heads"]] == [(manifest["recording_log_head"]["seq"],
                                                               manifest["recording_log_head"]["hash"])]
    # ... and the log agrees with the head the export saved, in both implementations.
    site.close()
    assert assert_ledgers_agree(site.db, drives=(root,))[0] == 0


@pytest.mark.parametrize("tamper", ["byte", "delete", "add"])
def test_tampered_review_export_is_found(site: Site, tamper: str) -> None:
    target, _ = _review_export(site)
    root = Path(target.root)
    items = {r["dest_rel_path"]: r["sha256"] for r in site.ledger.query(
        "SELECT dest_rel_path, sha256 FROM export_items WHERE state='VERIFIED' AND kind='original'")}
    rel = sorted(items)[1]
    if tamper == "byte":
        _flip_byte(root / rel)
        expected = ("file_altered", rel)
        assert hashlib.sha256((root / rel).read_bytes()).hexdigest() != items[rel]     # Sentinel's record differs too
    elif tamper == "delete":
        _writable(root / rel)
        (root / rel).unlink()
        expected = ("file_missing", rel)
    else:
        rel = "Recordings/2026-12-11/120000-130000_UTC.mp4"
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"planted")
        expected = ("file_unlisted", rel)
    code, doc = verify("drive", root)
    assert code == 1 and rel in problem_paths(doc, expected[0])


def test_review_drive_with_two_exports_and_a_later_picture_check_record(site: Site) -> None:
    target, _ = _review_export(site)
    root = Path(target.root)
    mdir = next((root / "Manifests").iterdir())
    (mdir / "Content_Verification_20261211T120000Z.json").write_text(json.dumps(
        {"format": "sentinel-content-verification", "videos": [{"path": "x.mp4", "result": "OK"}]}), "utf-8")
    code, doc = verify("drive", root)
    assert code == 0, doc["problems"]
    assert any("Content_Verification" in n for n in doc["notes"])


# ================================================================== frames
def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", *args], check=True, timeout=120,
                   capture_output=True)


@requires_ffmpeg
def test_frames_agree_with_sentinels_per_picture_list_and_content_hash(tmp_path: Path) -> None:
    from sentinel.media.videohash import compute_content_hash

    parts = []
    for i, pattern in enumerate(("testsrc", "smptebars")):
        p = tmp_path / f"seg_{i}.ts"
        _ffmpeg("-f", "lavfi", "-i", f"{pattern}=size=96x64:rate=10", "-t", "1", "-c:v", "mpeg2video", "-g", "5",
                "-f", "mpegts", str(p))
        parts.append(p)
    sidecars, hashes = [], []
    for p in parts:
        fh = p.with_suffix(".framehash.txt")
        ch = compute_content_hash(p, frames_out=fh)          # Sentinel's own per-picture list
        sidecars.append(fh)
        hashes.append(ch)
    code, doc = verify("frames", parts[0], sidecars[0])
    assert code == 0, doc
    assert doc["content_sha256_video"] == hashes[0].sha256 and doc["pictures"] == hashes[0].frame_count
    # An MP4 made from both by stream copy (as Sentinel's review export does) against both lists in order.
    lst = tmp_path / "list.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), "utf-8")
    mp4 = tmp_path / "both.mp4"
    _ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(mp4))
    code, doc = verify("frames", mp4, *sidecars)
    assert code == 0, doc
    # One picture's hash changed in the list: found, at that picture.
    lines = sidecars[1].read_text("ascii").splitlines()
    n = next(i for i, ln in enumerate(lines) if ln and not ln.startswith("#"))
    lines[n + 3] = lines[n + 3][:-1] + ("0" if lines[n + 3][-1] != "0" else "1")
    sidecars[1].write_text("\n".join(lines) + "\n", "ascii")
    code, doc = verify("frames", mp4, *sidecars)
    assert code == 1 and doc["differing"] == [hashes[0].frame_count + 3]
    # A list in the wrong order is not the same pictures either.
    assert verify("frames", mp4, sidecars[1], sidecars[0])[0] == 1


def test_frames_without_ffmpeg_cannot_be_checked(tmp_path: Path) -> None:
    video = tmp_path / "v.ts"
    video.write_bytes(b"\x47" * 188)
    side = tmp_path / "v.framehash.txt"
    side.write_text("#format: frame checksums\n0, 0, 0, 1, 10, SHA256=" + "ab" * 32 + "\n", "ascii")
    code, doc = verify("frames", video, side, "--ffmpeg", tmp_path / "no-such-ffmpeg.exe")
    assert code == 2 and doc["not_checked"]


# ================================================================== packaging
def test_build_puts_the_verifier_in_the_program_folder(tmp_path: Path) -> None:
    sys.path.insert(0, str(ROOT / "packaging"))
    try:
        import build
    finally:
        sys.path.remove(str(ROOT / "packaging"))
    app = tmp_path / "Sentinel"
    app.mkdir()
    dest = build.copy_independent_verifier(app)
    assert dest == app / "tools" / "sentinel_verify.py"
    assert dest.read_bytes() == TOOL.read_bytes()
    meta = build.write_tree_manifest(app, {})
    assert meta["files"]["tools/sentinel_verify.py"] == hashlib.sha256(TOOL.read_bytes()).hexdigest()


def test_drive_check_handles_a_copy_made_elsewhere(site: Site) -> None:
    """The office copies the whole drive into a new folder and checks the copy there."""
    site.archive()
    copy = site.tmp / "office" / "SSD_1_2026-12-11"
    shutil.copytree(site.root, copy)
    code, doc = verify("drive", copy)
    assert code == 0, doc["problems"]


# ---------------------------------------------------------------------- the chain-of-custody form (hardening 2026-12-11)
def _form(root: Path) -> Path:
    forms = sorted(root.glob("Chain_of_Custody_*.txt"))
    assert len(forms) == 1, forms
    return forms[0]


def test_the_custody_form_is_checked_against_the_drive_not_ignored(site: Site) -> None:
    """The form is in no list, so its bytes are not protected; what it states is checked instead."""
    target, _drive = _review_export(site)
    root = Path(target.root)
    form = _form(root)
    code, doc = verify("drive", root)
    assert code == 0 and not codes(doc), doc["problems"]
    # The hash written on the form is changed: a custody discrepancy.
    text = form.read_text("utf-8")
    sums = next(m for m in root.glob("Manifests/*/SHA256SUMS.txt"))
    real = hashlib.sha256(sums.read_bytes()).hexdigest()
    assert real in text
    _writable(form)
    form.write_text(text.replace(real, "0" * 64), "utf-8")
    code, doc = verify("drive", root)
    assert code == 1 and "custody_form_mismatch" in codes(doc)
    form.write_text(text, "utf-8")
    # A form naming an export that is not on the drive.
    fake = root / "Chain_of_Custody_2026-01-01_000000_UTC_deadbeef.txt"
    fake.write_text("Export ID:    00000000-not-on-this-drive\n", "utf-8")
    code, doc = verify("drive", root)
    assert code == 1 and "custody_form_unmatched" in codes(doc)
    fake.unlink()
    assert verify("drive", root)[0] == 0
