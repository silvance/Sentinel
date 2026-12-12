"""Hardening 2026-12-11, archive drives and local retention (open findings of the 2026-12-10 code review).

* Retention relied on a standby or full archive drive still in the dock after ONE scan missed it.
* Three ways a genuine drive failed the office check (docs/10 step 5) for good: files of an earlier recording
  log left by Return to service, Safely remove while copying is stopped, a journal line torn by an unplug.
* The rolling audit read 12 one-hour files every 10 minutes; now a byte budget per period.
* Every copy the copier records as verified was read back from the drive after it was written.
* The drive waiting to be taken out was forgotten after two scans that could not read the volume list.

Drives are temporary folders; the archive copier is the real one."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from archive_helpers import drain, make_drive, sha_file
from conftest import make_config
from drive_fakes import FakeInspector, data_part, protected_for, system_disk, usb_disk, vol
from sentinel.archive import index as idx
from sentinel.archive import layout
from sentinel.archive.io import ArchiveIO
from sentinel.archive.ledger import ArchiveLedger
from sentinel.archive.locator import DriveScan
from sentinel.archive.status import ST_UP_TO_DATE, STATUS_FILE
from sentinel.archive.worker import ArchiveWorker
from sentinel.db import Ledger
from sentinel.drives import cli
from sentinel.drives import eject as ej
from sentinel.drives.marker import MARKER_NAME, RootContents
from sentinel.drives.policy import DrivePolicy
from sentinel.export.target import ManualRemovalFallback
from sentinel.platform import get_platform
from sentinel.recorder import integrity
from sentinel.recorder.integrity import IntegrityWorker
from sentinel.retention.manager import RetentionManager
from sentinel.storage.monitor import GB
from test_archive_return import OneBay, _request, _result, _to_office_and_back
from test_archive_two_drives import Bays, CappedIO
from test_retention_units import SpoolDisk
from tools.archive_bench import add_synthetic_run

MIB = 1024 * 1024
SEG = 300_000
HOUR_FILE = 3599.6          # a one-hour recording as the recorder cuts them (a little under an hour)


class Clock:
    """The copier's monotonic clock, with time that can be made to pass."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset


def office_check(root: Path) -> list[str]:
    """What the docs/10 step 5 PowerShell check reports: a listed file missing or with another SHA-256
    (PROBLEM), and a recording or per-frame list that no SHA256SUMS.txt lists (NOT LISTED)."""
    listed: dict[str, str] = {}
    for sums in root.rglob("SHA256SUMS.txt"):
        for ln in sums.read_text("utf-8").splitlines():
            if ln:
                h, rel = ln.split("  ", 1)
                listed[rel] = h
    out = []
    for rel, h in sorted(listed.items()):
        p = root / rel
        if not p.is_file() or sha_file(p).lower() != h.lower():
            out.append(f"PROBLEM: {rel}")
    for p in sorted(root.rglob("*")):
        if p.is_file() and (p.name.endswith(".ts") or p.name.endswith(layout.FRAMEHASH_SUFFIX)):
            if p.relative_to(root).as_posix() not in listed:
                out.append(f"NOT LISTED: {p.relative_to(root).as_posix()}")
    return out


def _archive_cfg(tmp: Path, policy: str = "this_drive", **sections: Any) -> Any:
    return make_config(tmp, archive={
        "enabled": True, "drive_path": str(tmp / "unused"), "require_drive_marker": False,
        "reserve_free_mb": 0.0, "poll_interval_s": 0.05, "chunk_mib": 1, "fsync_every_mib": 2,
        "max_rate_mb_s": 1000.0, "resume_policy": policy}, **sections)


def _worker(cfg: Any, led: Ledger, locator: Any, **kw: Any) -> ArchiveWorker:
    kw.setdefault("io", ArchiveIO(read_chunk=MIB))
    return ArchiveWorker(cfg, ledger=led, locator=locator, allow_same_volume=True, lower_own_priority=False, **kw)


def _swap(w: ArchiveWorker) -> None:
    w.request_swap()
    for _ in range(20):
        if w.step() == "swapped":
            return
    raise AssertionError("the swap did not finish")


def _open_sessions(led: Ledger) -> dict[str, int]:
    return {r["drive_id"]: r["n"] for r in led.query(
        "SELECT drive_id, COUNT(*) n FROM archive_drive_sessions WHERE gone_utc IS NULL GROUP BY drive_id")}


# ============================================================================ 1. retention and drives in the dock
def test_one_missed_scan_of_a_full_drive_in_the_dock_does_not_count_it_as_taken_out(tmp_path: Path) -> None:
    """Review 2026-12-10 (medium): two drives, A full and waiting in the dock, B in use. One scan that did not see A
    (a volume briefly not ready) closed A's presence session, and retention then deleted recordings whose only
    copy was on A, still in the dock. Now a drive counts as gone only after several scans over several minutes."""
    cfg = _archive_cfg(tmp_path, "any_drive", retention={
        "enabled": True, "floor_free_gb": 3 * SEG / GB, "margin_gb": 0.0, "keep_recent_hours": 0.0})
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        add_synthetic_run(led, cfg, 4, SEG)
        a, b = sorted([make_drive(tmp_path, "A"), make_drive(tmp_path, "B")], key=lambda t: t.drive_key)
        bays, clock = Bays(a, b), Clock()
        w = _worker(cfg, led, bays, io=CappedIO({Path(a.root): 2 * SEG + 60_000}), mono=clock)
        for _ in range(6):
            if drain(w)[-1] == "idle":
                break
        da = a.drive_key
        assert w.att is not None and w.att.drive_id == b.drive_key and da in w._full_drives
        on_a = {r["segment_id"] for r in led.query("SELECT segment_id FROM archive_copies WHERE drive_id=?", (da,))}
        assert on_a
        # The retention rule's own look at the drives finds nothing here: only the copier's sessions are tested.
        rm = RetentionManager(cfg, led, disk_usage=SpoolDisk(cfg.spool_path, 0), now=lambda: time.time() + 86400,
                              scan_drives=DriveScan)

        bays.targets = [b]                       # one scan does not see A (not ready for a moment)
        w.step()
        assert da in _open_sessions(led), "one missed scan closed the session of a drive still in the dock"
        assert rm.removed_drives() == set()
        assert rm.run_once().deleted == 0
        bays.targets = [a, b]                    # seen again: the same session goes on
        w.step()
        assert _open_sessions(led).get(da) == 1
        assert len(led.query("SELECT * FROM archive_drive_sessions WHERE drive_id=?", (da,))) == 1

        bays.targets = [b]                       # two scans without it, ten minutes apart: still not proven gone
        w.step()
        clock.offset += 600
        w.step()
        assert da in _open_sessions(led)
        clock.offset += 600
        w.step()                                 # the third scan in a row, long after the first: taken out
        s = led.query("SELECT * FROM archive_drive_sessions WHERE drive_id=?", (da,))
        assert len(s) == 1 and s[0]["gone_utc"] and s[0]["gone_how"] == "removed"
        rep = rm.run_once()
        deleted = {r["segment_id"] for r in led.query("SELECT segment_id FROM segments WHERE local_deleted_utc "
                                                      "IS NOT NULL")}
        assert rep.deleted > 0 and deleted <= on_a
    finally:
        led.close()


def test_retention_looks_for_the_drive_itself_before_relying_on_it(tmp_path: Path) -> None:
    """Whatever the copier recorded, a drive the retention rule finds connected (or a drive it cannot read, or a
    volume list it cannot read) is not relied on; its copies count once the drive is really not there."""
    cfg = _archive_cfg(tmp_path, retention={"enabled": True, "floor_free_gb": 3 * SEG / GB, "margin_gb": 0.0,
                                            "keep_recent_hours": 0.0})
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        add_synthetic_run(led, cfg, 5, SEG)
        a = make_drive(tmp_path, "A")
        drain(_worker(cfg, led, OneBay(a)))
        ArchiveLedger(led, cfg.camera.id).sync_sessions(set(), keep_open=False)   # the copier says: gone
        scans = {"connected": DriveScan([a]), "unreadable": DriveScan(unusable=[("X:\\", "drive marker unreadable")]),
                 "no volume list": DriveScan(uncertain="volume list unavailable: OSError")}
        for what, scan in scans.items():
            rm = RetentionManager(cfg, led, disk_usage=SpoolDisk(cfg.spool_path, 0), scan_drives=lambda s=scan: s)
            rep = rm.run_once()
            assert rep.deleted == 0, what
            assert rm.count_reclaimable() == 0, what
        rm = RetentionManager(cfg, led, disk_usage=SpoolDisk(cfg.spool_path, 0), scan_drives=DriveScan)
        assert rm.run_once().deleted == 3
    finally:
        led.close()


# ============================================================================ 2a. files of an earlier log
def _drive_with_an_earlier_log(cfg: Any, drive: Any) -> str:
    """A drive holding a copy verified by an earlier recording log (a reinstalled laptop): file + journal line."""
    root = Path(drive.root)
    rel = f"Sentinel/{layout.safe(cfg.camera.id)}/2026-01-01/000000Z_010000Z_deadbeef.ts"
    data = b"recording of the earlier log" * 1000
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(data)
    os.chmod(root / rel, stat.S_IREAD)
    j = root / layout.index_files(cfg.camera.id)["journal"]
    j.parent.mkdir(parents=True, exist_ok=True)
    j.write_bytes((idx.JOURNAL_HEADER + idx.journal_line("2026-01-01T01:00:00.000Z", cfg.camera.id, "deadbeef-0000",
                                                         "original", hashlib.sha256(data).hexdigest(), len(data),
                                                         rel)).encode())
    return rel


def test_return_to_service_also_clears_the_files_of_an_earlier_log_the_office_copied(tmp_path: Path) -> None:
    """Review 2026-12-10 (medium): Return deleted this log's files and the index, but the files an earlier log
    put there (listed in the index the office checked) stayed, unlisted from then on: every later office check
    said NOT LISTED. They are now deleted with the rest, and the return event says which they were."""
    cfg = _archive_cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        drive = make_drive(tmp_path, "A", marker=True)
        root = Path(drive.root)
        old = _drive_with_an_earlier_log(cfg, drive)
        w = _worker(cfg, led, OneBay(drive))
        add_synthetic_run(led, cfg, 2, SEG)
        drain(w)
        _to_office_and_back(w, drive)
        assert office_check(root) == []          # what the office copied and checked, the earlier file included
        _request(cfg, drive)
        w.step()
        res = _result(cfg)
        assert res["ok"], res
        assert not (root / old).exists()
        ev = json.loads(led.query("SELECT detail FROM events WHERE code='archive_drive_returned'")[0]["detail"])
        assert [e["path"] for e in ev["carried_forward"]] == [old]
        assert ev["carried_forward"][0]["sha256"] == hashlib.sha256(b"recording of the earlier log" * 1000).hexdigest()
        add_synthetic_run(led, cfg, 1, SEG)
        drain(w)
        _swap(w)
        assert office_check(root) == []          # failed for ever before: NOT LISTED for the earlier file
        stray = root / f"Sentinel/{layout.safe(cfg.camera.id)}/2026-01-02/000000Z_010000Z_cafebabe.ts"
        stray.parent.mkdir(parents=True, exist_ok=True)
        stray.write_bytes(b"put there by hand")   # a drive changed after its swap still fails
        assert office_check(root) == [f"NOT LISTED: {stray.relative_to(root).as_posix()}"]
    finally:
        led.close()


def test_an_interrupted_return_clears_the_files_of_an_earlier_log_too(tmp_path: Path) -> None:
    cfg = _archive_cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        drive = make_drive(tmp_path, "A", marker=True)
        root = Path(drive.root)
        old = _drive_with_an_earlier_log(cfg, drive)
        w = _worker(cfg, led, OneBay(drive))
        add_synthetic_run(led, cfg, 2, SEG)
        drain(w)
        _to_office_and_back(w, drive)
        real = w._clear_drive
        w._clear_drive = lambda *a, **k: (_ for _ in ()).throw(OSError("power cut"))  # type: ignore[method-assign]
        _request(cfg, drive)
        w.step()                                 # the transfer is recorded, then the clearing is cut short
        assert not _result(cfg)["ok"] and (root / old).exists()
        w._clear_drive = real                    # type: ignore[method-assign]
        w2 = _worker(cfg, led, OneBay(drive))    # restarted: finishes the return when it sees the drive
        add_synthetic_run(led, cfg, 1, SEG)
        drain(w2)
        assert not (root / old).exists()
        _swap(w2)
        assert office_check(root) == []
    finally:
        led.close()


def test_a_drive_whose_index_was_changed_keeps_the_files_of_an_earlier_log(tmp_path: Path) -> None:
    """Files the ledger does not know are deleted only on the word of the index Sentinel wrote and recorded: an
    index changed since then is not believed (nothing of the earlier log is deleted; the event says why)."""
    cfg = _archive_cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        drive = make_drive(tmp_path, "A", marker=True)
        root = Path(drive.root)
        old = _drive_with_an_earlier_log(cfg, drive)
        w = _worker(cfg, led, OneBay(drive))
        add_synthetic_run(led, cfg, 1, SEG)
        drain(w)
        _to_office_and_back(w, drive)
        jp = root / layout.index_files(cfg.camera.id)["json"]
        doc = json.loads(jp.read_text("utf-8"))
        doc["carried_forward"][0]["path"] = "SENTINEL_DRIVE.json"
        os.chmod(jp, stat.S_IREAD | stat.S_IWRITE)
        jp.write_text(json.dumps(doc), "utf-8")
        _request(cfg, drive)
        w.step()
        assert _result(cfg)["ok"]
        assert (root / old).exists() and (root / "SENTINEL_DRIVE.json").exists()
        assert led.query("SELECT * FROM events WHERE code='archive_return_index_changed'")
    finally:
        led.close()


# ============================================================================ 2b. Safely remove while stopped
class EjectWorld:
    """One archive drive with a marker, the real copier on it, and ``drives eject`` on the same data folder."""

    def __init__(self, tmp: Path) -> None:
        self.cfg = _archive_cfg(tmp)
        self.ledger = Ledger(self.cfg.data_path / "sentinel.db")
        self.drive = make_drive(tmp, "A", marker=True)
        self.root = Path(self.drive.root)
        self.worker = _worker(self.cfg, self.ledger, OneBay(self.drive), remover=ManualRemovalFallback())
        marker = json.loads((self.root / "SENTINEL_DRIVE.json").read_text("utf-8"))
        v = vol("c0ffee00-0000-0000-0000-00000000cccc", "ntfs", label="SSD_1", letter="E")
        self.disk = usb_disk(disk_id="4", partitions=(data_part(1, v),))
        self.env = SimpleNamespace(
            policy=DrivePolicy(erase_enabled=True), protected=protected_for(), windows=True, cfg=self.cfg,
            enumerate=lambda: [self.disk, system_disk()],
            inspector=FakeInspector({v.volume_id: RootContents(readable=True, entries=(MARKER_NAME, "Sentinel"),
                                                               marker=marker, sentinel_signs=("marker",))}),
            # The volume is a temporary folder here: how the copier finds it, and that it may share the volume.
            archive_locator=OneBay(self.drive), archive_allow_same_volume=True)

    def hourly_recordings(self, n: int) -> None:
        for _ in range(n):                       # one sealed per hour, copied at once
            add_synthetic_run(self.ledger, self.cfg, 1, 100_000, seconds_each=HOUR_FILE)
            drain(self.worker)

    def eject(self) -> int:
        return cli.cmd_eject(self.env, cli.build_parser().parse_args(["eject", "--disk", "4"]))


@pytest.fixture()
def removals(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def fake_safe_remove(d, disks, protected, *, enumerate_fn):  # noqa: ANN001, ANN202
        seen.append(d.disk_id)
        return ej.SafeRemoveResult(True, "SAFE TO REMOVE DRIVE", needs_admin=False)

    monkeypatch.setattr(ej, "safe_remove", fake_safe_remove)
    return seen


def test_safely_remove_while_copying_is_stopped_brings_the_index_up_to_date(tmp_path: Path, removals: list[str],
                                                                             capsys) -> None:
    """Review 2026-12-10 (medium): with one-hour files the index lags the drive by up to an hour of copies. Safely
    remove with the copier stopped recorded the drive as taken out for the office, but nothing rewrote its index,
    so the office check said NOT LISTED. The removal now writes the index first, under the copier's own lock."""
    world = EjectWorld(tmp_path)
    try:
        drain(world.worker)
        world.hourly_recordings(3)
        assert any(x.startswith("NOT LISTED") for x in office_check(world.root))    # the state the review found
        (world.cfg.data_path / STATUS_FILE).unlink()          # the copier stopped (crashed: nothing more written)
        assert world.eject() == cli.EXIT_OK and removals == ["4"]
        assert office_check(world.root) == []
        assert "recorded as taken out for the office" in capsys.readouterr().out
        office = tmp_path / "office_copy"                     # a copy changed at the office still fails
        shutil.copytree(world.root, office)
        ts = sorted(office.rglob("*.ts"))[0]
        os.chmod(ts, stat.S_IREAD | stat.S_IWRITE)
        with open(ts, "r+b") as fh:
            first = fh.read(1)
            fh.seek(0)
            fh.write(bytes([first[0] ^ 0xFF]))
        assert office_check(office) == [f"PROBLEM: {ts.relative_to(office).as_posix()}"]
        w2 = _worker(world.cfg, world.ledger, OneBay(world.drive))    # back at the laptop after the office
        _request(world.cfg, world.drive)
        w2.step()
        assert _result(world.cfg)["ok"], _result(world.cfg)
    finally:
        world.ledger.close()


def test_safely_remove_does_not_write_while_the_copier_holds_its_lock(tmp_path: Path, removals: list[str],
                                                                      capsys) -> None:
    """The copier's status may be stale while it still runs: the index is only written by the process holding
    the copier's lock. Here another process holds it, so nothing is written to the drive; the drive is still
    taken out (as before) and the person is told to have it swapped before the office copies it."""
    world = EjectWorld(tmp_path)
    try:
        drain(world.worker)
        world.hourly_recordings(3)
        (world.cfg.data_path / STATUS_FILE).unlink()
        lock = get_platform().acquire_instance_lock(world.cfg.data_path / "archive.lock")
        try:
            before = {p: p.stat().st_mtime_ns for p in world.root.rglob("*") if p.is_file()}
            assert world.eject() == cli.EXIT_OK
            assert {p: p.stat().st_mtime_ns for p in world.root.rglob("*") if p.is_file()} == before
        finally:
            lock.close()
        out = capsys.readouterr().out
        assert "list of recordings" in out and "Swap and safely remove" in out
    finally:
        world.ledger.close()


def test_the_copier_brings_the_index_up_to_date_when_it_stops(tmp_path: Path) -> None:
    cfg = _archive_cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        drive = make_drive(tmp_path, "A", marker=True)
        root = Path(drive.root)
        add_synthetic_run(led, cfg, 3, 100_000, seconds_each=HOUR_FILE)
        w = _worker(cfg, led, OneBay(drive)).start()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if (w.state == ST_UP_TO_DATE and
                    led.query("SELECT COUNT(*) n FROM archive_copies WHERE state='VERIFIED'")[0]["n"] == 3):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the copier did not copy the three recordings")
        assert any(x.startswith("NOT LISTED") for x in office_check(root))
        w.stop()
        assert not w.alive
        assert office_check(root) == []
        assert led.query("SELECT reason FROM archive_indexes ORDER BY generation DESC LIMIT 1")[0]["reason"] == "stop"
    finally:
        led.close()


# ============================================================================ 2c. a journal line torn by an unplug
def _jl(n: int) -> str:
    return idx.journal_line(f"2026-12-11T10:0{n}:00.000Z", "CAM01", f"seg-{n}", "original", f"{n:064x}", 1000 + n,
                            f"Sentinel/CAM01/2026-12-11/10{n}000Z_11{n}000Z_0000000{n}.ts")


def test_a_line_appended_after_a_torn_journal_line_starts_a_line_of_its_own(tmp_path: Path) -> None:
    """Review 2026-12-10 (low): after an unclean unplug the journal ended without a newline and the next copy's
    line was appended onto it, so the reader skipped both. The next line now starts on a line of its own."""
    io = ArchiveIO()
    j = tmp_path / "verified_journal.csv"
    io.append_line(j, idx.JOURNAL_HEADER)
    io.append_line(j, _jl(1))
    with open(j, "ab") as fh:
        fh.write(_jl(2)[:40].encode())          # torn by the unplug
    io.append_line(j, _jl(3))
    assert [e["segment_id"] for e in idx.parse_journal(j.read_bytes())] == ["seg-1", "seg-3"]


def test_a_journal_line_glued_to_a_torn_line_is_read_back(tmp_path: Path) -> None:
    """Drives written before the fix: the line glued onto the torn one is recovered, wherever the cut was."""
    line2 = _jl(2)
    for cut in range(1, len(line2) - 1):
        data = (idx.JOURNAL_HEADER + _jl(1) + line2[:cut] + _jl(3)).encode()
        got = idx.parse_journal(data)
        assert [e["segment_id"] for e in got] == ["seg-1", "seg-3"], (cut, got)
        assert got[1]["verified_utc"] == "2026-12-11T10:03:00.000Z" and got[1]["path"].endswith("_00000003.ts")


def test_a_drive_with_a_torn_journal_line_passes_the_office_check_from_a_reinstalled_laptop(tmp_path: Path) -> None:
    cfg = _archive_cfg(tmp_path / "laptop1")
    led = Ledger(cfg.data_path / "sentinel.db")
    drive = make_drive(tmp_path, "A", marker=True)
    root = Path(drive.root)
    try:
        add_synthetic_run(led, cfg, 2, SEG)
        w = _worker(cfg, led, OneBay(drive))
        drain(w)
        j = root / layout.index_files(cfg.camera.id)["journal"]
        with open(j, "ab") as fh:
            fh.write(b"2026-12-11T10:00:00.000Z,CAM01,seg-x,orig")      # a line cut off by an unplug
        add_synthetic_run(led, cfg, 1, SEG)
        drain(w)                                  # this copy's line comes after the torn one
    finally:
        led.close()
    cfg2 = _archive_cfg(tmp_path / "laptop2")     # the laptop reinstalled: a new recording log
    led2 = Ledger(cfg2.data_path / "sentinel.db")
    try:
        w2 = _worker(cfg2, led2, OneBay(drive))
        drain(w2)
        _swap(w2)
        assert office_check(root) == []
        doc = json.loads((root / layout.index_files(cfg.camera.id)["json"]).read_text("utf-8"))
        assert len(doc["carried_forward"]) == 3
    finally:
        led2.close()


# ============================================================================ 3. the rolling audit
@pytest.fixture()
def audit_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    ids = add_synthetic_run(led, cfg, 24, 100_000)
    hashed: list[str] = []
    real = integrity.sha256_file

    def counting(p: Path) -> tuple[str, int]:
        hashed.append(Path(p).name)
        return real(p)

    monkeypatch.setattr(integrity, "sha256_file", counting)
    yield SimpleNamespace(cfg=cfg, led=led, ids=ids, hashed=hashed)
    led.close()


def test_the_audit_reads_every_original_once_per_period_not_twelve_files_every_ten_minutes(audit_env) -> None:  # noqa: ANN001
    """Review 2026-12-10 (medium): the audit re-read 12 one-hour files every 10 minutes (35-70 MB/s for ever). It
    now reads a share of the stored bytes each time, so that every original is re-hashed once per period."""
    e = audit_env
    iw = IntegrityWorker(e.cfg, e.led, get_platform(), None, audit_interval_s=600.0, audit_period_s=6 * 600.0)
    per_tick = []
    for _ in range(6):
        before = len(e.hashed)
        assert iw.audit_once(elapsed_s=600.0) == []
        per_tick.append(len(e.hashed) - before)
    assert sorted(e.hashed) == sorted({f"seg_{i:06d}.ts" for i in range(24)})    # each original exactly once
    assert max(per_tick) <= 5 and min(per_tick) >= 1                            # about 24/6 per tick, not 12


def test_the_audit_still_finds_a_modified_original(audit_env) -> None:  # noqa: ANN001
    e = audit_env
    iw = IntegrityWorker(e.cfg, e.led, get_platform(), None, audit_interval_s=600.0, audit_period_s=6 * 600.0)
    seg = e.led.get_segment(e.ids[20])
    p = e.cfg.spool_path / seg["rel_path"]
    os.chmod(p, stat.S_IREAD | stat.S_IWRITE)            # the seal defeated: found at the next audit, whatever turn
    failures = iw.audit_once(elapsed_s=600.0)
    assert [(f["segment_id"], f["status"]) for f in failures] == [(e.ids[20], "not_read_only")]
    assert iw.audit_once(elapsed_s=600.0) == []          # reported once, not at every audit
    assert len(e.led.query("SELECT * FROM events WHERE code='audit_not_read_only'")) == 1
    with open(p, "r+b") as fh:                           # changed, same size, and sealed again: only the hash tells
        first = fh.read(1)
        fh.seek(0)
        fh.write(bytes([first[0] ^ 0xFF]))
    os.chmod(p, stat.S_IREAD)
    found = []
    for _ in range(6):                                   # within one period
        found += iw.audit_once(elapsed_s=600.0)
    assert [(f["segment_id"], f["status"]) for f in found] == [(e.ids[20], "hash_mismatch")]
    other = e.led.get_segment(e.ids[3])
    q = e.cfg.spool_path / other["rel_path"]
    os.chmod(q, stat.S_IREAD | stat.S_IWRITE)
    with open(q, "ab") as fh:
        fh.write(b"x")
    os.chmod(q, stat.S_IREAD)
    assert [(f["segment_id"], f["status"]) for f in iw.audit_once(elapsed_s=600.0)] == [(e.ids[3], "hash_mismatch")]
    os.chmod(q, stat.S_IREAD | stat.S_IWRITE)
    q.unlink()
    assert [(f["segment_id"], f["status"]) for f in iw.audit_once(elapsed_s=600.0)] == [(e.ids[3], "missing")]


def test_the_audit_period_is_a_setting(tmp_path: Path) -> None:
    from sentinel.config import ConfigError

    assert make_config(tmp_path).service.audit_period_hours == 24.0
    with pytest.raises(ConfigError):
        make_config(tmp_path, service={"audit_period_hours": 0})


# ============================================================================ every verified copy was read back
class RecordingIO(ArchiveIO):
    """Notes every evidence file written to the drive and every complete read-back from it, in order."""

    def __init__(self) -> None:
        super().__init__(read_chunk=MIB)
        self.log: list[tuple[str, str]] = []

    def write_new(self, dest: Path, chunks: Any, expected_sha256: str | None = None,
                  fsync_every: int | None = None) -> tuple[str, int]:
        out = super().write_new(dest, chunks, expected_sha256, fsync_every)
        self.log.append(("write", Path(dest).as_posix()))
        return out

    def read_back(self, path: Path) -> tuple[Iterator[bytes], str]:
        chunks, method = super().read_back(path)

        def whole() -> Iterator[bytes]:
            yield from chunks
            self.log.append(("read", Path(path).as_posix()))

        return whole(), method


def test_every_copy_recorded_as_verified_was_read_back_from_the_drive_after_it_was_written(tmp_path: Path) -> None:
    """New copies, copies already on the drive (an earlier, lost ledger row), a different file already at the
    place of a copy, and per-frame lists: every VERIFIED row has a complete read-back of that file on the drive
    after the last write of it, and the different file is set aside, never claimed."""
    cfg = _archive_cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        ids = add_synthetic_run(led, cfg, 4, SEG, sidecars=True)
        a = make_drive(tmp_path, "A")
        root = Path(a.root)
        drain(_worker(cfg, led, OneBay(a)))
        led.query("DELETE FROM archive_copies")              # the rows lost (an older ledger backup restored)
        wrong = root / layout.rel_path_for(led.get_segment(ids[1]), layout.KIND_ORIGINAL)
        os.chmod(wrong, stat.S_IREAD | stat.S_IWRITE)
        wrong.write_bytes(os.urandom(SEG))                   # and one file on the drive is not the recording
        ids += add_synthetic_run(led, cfg, 2, SEG, sidecars=True)
        io = RecordingIO()
        drain(_worker(cfg, led, OneBay(a), io=io))
        rows = led.query("SELECT * FROM archive_copies WHERE state='VERIFIED'")
        assert len(rows) == 12
        for r in rows:
            p = (root / r["path"]).as_posix()
            events = [i for i, x in enumerate(io.log) if x[1] == p]
            writes = [i for i in events if io.log[i][0] == "write"]
            reads = [i for i in events if io.log[i][0] == "read"]
            assert reads and (not writes or max(reads) > max(writes)), r["path"]
            assert sha_file(root / r["path"]) == r["sha256"]
        by = {(r["segment_id"], r["kind"]): r for r in rows}
        assert by[(ids[1], "original")]["already_present"] == 0          # copied again, not taken as it was
        assert by[(ids[0], "original")]["already_present"] == 1
        assert list(wrong.parent.glob(wrong.name + layout.SET_ASIDE_MARK + "*"))
    finally:
        led.close()


# ============================================================================ the drive waiting to be taken out
class Scans:
    def __init__(self, target: Any) -> None:
        self.target = target
        self.next: list[DriveScan] = []

    def scan(self) -> DriveScan:
        if self.next:
            return self.next.pop(0)
        return DriveScan([self.target])


def test_the_drive_waiting_to_be_taken_out_is_not_forgotten_while_the_volume_list_cannot_be_read(
        tmp_path: Path) -> None:
    """Review 2026-12-10 (low, 2026-11-12 list): two scans that could not read the volume list made the copier
    forget the drive it had prepared for removal, so Return to service no longer refused a drive that never left."""
    cfg = _archive_cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        drive = make_drive(tmp_path, "A", marker=True)
        loc = Scans(drive)
        w = _worker(cfg, led, loc)
        add_synthetic_run(led, cfg, 1, SEG)
        drain(w)
        _swap(w)
        loc.next = [DriveScan(uncertain="volume list unavailable: OSError") for _ in range(3)]
        for _ in range(3):
            w.step()
        assert w._swapped_drive == drive.drive_key
        _request(cfg, drive)
        w.step()
        res = _result(cfg)
        assert not res["ok"] and "prepared for removal but has not been taken out" in res["message"]
        loc.next = [DriveScan(), DriveScan()]           # really taken out: two scans that read the list
        w.step()
        w.step()
        assert w._swapped_drive is None
    finally:
        led.close()
