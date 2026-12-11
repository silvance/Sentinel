"""Fixes from the code review of 2026-12-10.

1. A recording log whose chain was emptied and rebuilt by the recorder passed ``ledger verify --anchors-from``
   as INTACT against the archive drive that held its true fingerprints: they were set aside as "an earlier
   installation". Fingerprints of another log of this camera now count only when this log says it replaced
   that log ("Start a new recording log"); otherwise the result is NOT CONFIRMED.
2. An update whose new Sentinel.exe could not be started at all ended the update window's script: no going
   back, recording stayed off.
4. "Start a new recording log" emptied every camera's folder on a plugged-in archive drive. A drive shared
   with another camera now keeps that camera's recordings.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from sentinel import ledgerchain as lc
from sentinel import newlog
from sentinel.archive import layout
from sentinel.db import Ledger


def _ledger(path: Path, events: int = 5) -> Ledger:
    led = Ledger(path)
    for i in range(events):
        led.add_event("info", "recorder", f"e{i}", "something happened")
    return led


def _head(led: Ledger) -> lc.ChainHead:
    h = lc.current_chain_head(led)
    assert h is not None
    return h


def _verify(db: Path, drive: Path) -> lc.VerifyReport:
    found, _ = lc.anchors_from(drive)
    return lc.verify_ledger(db, anchors=found, use_local_anchors=False, drives=[str(drive)], camera_id="CAM01")


def _legacy_line(path: Path, seq: int, h: str, anchored: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="ascii", newline="\n") as fh:
        fh.write(f"{anchored} seq={seq} hash={h} entry_utc={anchored} reason=archive_swap\n")


# ---------------------------------------------------------------------- 1. a rebuilt log
def test_a_log_rebuilt_from_its_first_entry_is_not_intact_against_its_drive(tmp_path: Path) -> None:
    """The reviewer's experiment: alter an event, empty the chain and its traces, let the recorder start a new
    chain, and let one fingerprint of the new chain reach the drive."""
    db = tmp_path / "sentinel.db"
    drive = tmp_path / "drive"
    heads = drive / layout.chain_heads_path("CAM01")
    led = _ledger(db)
    lc.append_anchor(heads, _head(led), "archive_attach")
    led.add_event("info", "recorder", "e5", "something else happened")
    lc.append_anchor(heads, _head(led), "archive_swap")
    led.close()
    assert lc.exit_status(_verify(db, drive)) == 0                     # as it was: INTACT

    c = sqlite3.connect(db)
    c.execute("UPDATE events SET message='nothing happened' WHERE code='e2'")
    c.execute("DELETE FROM events WHERE code='e3'")
    c.execute("DELETE FROM ledger_chain")
    c.execute("DELETE FROM schema_meta WHERE key='chain_genesis_utc'")
    c.commit()
    c.close()
    for local in (tmp_path / lc.ANCHOR_LOG_NAME, tmp_path / "status.json"):
        local.unlink(missing_ok=True)
    led = Ledger(db)                                                    # the recorder starts a fresh chain
    lc.append_anchor(heads, _head(led), "archive_swap")
    led.close()

    rep = _verify(db, drive)
    assert lc.exit_status(rep) == 2, rep.render_text()
    assert "INTACT" not in rep.render_text() and "NOT CONFIRMED" in rep.render_text()
    assert any(f.code == "anchor_other_log" and "does not record replacing it" in f.message for f in rep.unconfirmed)


def _new_log(db: Path, aside: Path, prev: dict[str, object]) -> None:
    """What ``newlog.run`` does to the database: the old one set aside, a new one whose first event links it."""
    aside.mkdir(parents=True)
    db.rename(aside / "sentinel.db")
    led = Ledger(db)
    led.add_event("audit", "service", "recording_log_started", "A new recording log was started",
                  {"who": "t", "previous_log": prev})
    led.close()


def test_fingerprints_of_the_log_this_one_replaced_are_a_note(tmp_path: Path) -> None:
    db = tmp_path / "sentinel.db"
    drive = tmp_path / "drive"
    heads = drive / layout.chain_heads_path("CAM01")
    old = _ledger(db)
    old_head = _head(old)
    lc.append_anchor(heads, old_head, "archive_attach")
    old.close()
    _new_log(db, tmp_path / "aside", {"chain_seq": old_head.seq, "chain_hash": old_head.hash, "chain": old_head.chain})
    led = Ledger(db)
    lc.append_anchor(heads, _head(led), "archive_attach")
    led.close()
    rep = _verify(db, drive)
    assert lc.exit_status(rep) == 0 and not rep.unconfirmed, rep.render_text()
    assert any("this log records replacing" in n for n in rep.notes)


def test_a_link_written_before_logs_were_named_still_recognises_their_fingerprints(tmp_path: Path) -> None:
    """Logs started with 0.3.27-0.3.31 name the earlier log by its last entry only; older drive lines name no
    log at all. Fingerprints saved before the new log, and not past the old log's last entry, fit."""
    db = tmp_path / "sentinel.db"
    drive = tmp_path / "drive"
    heads = drive / layout.chain_heads_path("CAM01")
    old = _ledger(db, 8)
    mid = _head(old)
    lc.append_anchor(heads, mid, "archive_attach")                      # named
    _legacy_line(heads, mid.seq - 2, "ab" * 32, "2020-01-01T00:00:00.000000Z")   # not named, and not this log's
    old.add_event("info", "recorder", "last", "x")
    last = _head(old)
    old.close()
    _new_log(db, tmp_path / "aside", {"chain_seq": last.seq, "chain_hash": last.hash})
    led = Ledger(db)
    lc.append_anchor(heads, _head(led), "archive_attach")
    led.close()
    rep = _verify(db, drive)
    assert lc.exit_status(rep) == 0 and not rep.unconfirmed, rep.render_text()


def test_a_fingerprint_past_the_replaced_logs_last_entry_is_not_confirmed(tmp_path: Path) -> None:
    db = tmp_path / "sentinel.db"
    drive = tmp_path / "drive"
    heads = drive / layout.chain_heads_path("CAM01")
    old = _ledger(db)
    h = _head(old)
    old.close()
    lc.append_anchor(heads, lc.ChainHead(h.seq + 30, "cd" * 32, h.utc, "ef" * 32), "archive_swap")
    _new_log(db, tmp_path / "aside", {"chain_seq": h.seq, "chain_hash": h.hash})
    led = Ledger(db)
    lc.append_anchor(heads, _head(led), "archive_attach")
    led.close()
    assert lc.exit_status(_verify(db, drive)) == 2


def test_an_adopted_link_does_not_count(tmp_path: Path) -> None:
    """A recording_log_started event that only entered the chain when it was rebuilt (adopted) proves nothing."""
    db = tmp_path / "sentinel.db"
    drive = tmp_path / "drive"
    heads = drive / layout.chain_heads_path("CAM01")
    led = _ledger(db)
    h = _head(led)
    lc.append_anchor(heads, h, "archive_attach")
    led.add_event("audit", "service", "recording_log_started", "forged",
                  {"previous_log": {"chain_seq": h.seq, "chain_hash": h.hash, "chain": h.chain}})
    led.close()
    c = sqlite3.connect(db)
    c.execute("DELETE FROM ledger_chain")
    c.execute("DELETE FROM schema_meta WHERE key='chain_genesis_utc'")
    c.commit()
    c.close()
    led = Ledger(db)
    lc.append_anchor(heads, _head(led), "archive_swap")
    led.close()
    assert lc.exit_status(_verify(db, drive)) == 2


def test_a_drive_of_another_camera_is_still_only_a_note(tmp_path: Path) -> None:
    db = tmp_path / "sentinel.db"
    drive = tmp_path / "drive"
    other = _ledger(tmp_path / "other.db")
    lc.append_anchor(drive / layout.chain_heads_path("CAM02"), _head(other), "archive_attach")
    other.close()
    led = _ledger(db)
    lc.append_anchor(drive / layout.chain_heads_path("CAM01"), _head(led), "archive_attach")
    led.close()
    rep = _verify(db, drive)
    assert lc.exit_status(rep) == 0 and any("another camera" in n for n in rep.notes)


# ---------------------------------------------------------------------- 1. the new-log step names the log
def test_the_new_log_names_the_log_it_replaced_and_the_ones_before(tmp_path: Path) -> None:
    from test_new_recording_log import Site

    site = Site(tmp_path)
    first_chain = site.old_head.chain
    site.new_log()
    led = Ledger(site.db, readonly=True)
    second_chain = _head(led).chain
    led.close()
    site.new_log()
    led = Ledger(site.db, readonly=True)
    try:
        detail = json.loads(led.query("SELECT detail FROM events WHERE code='recording_log_started'")[0][0])
    finally:
        led.close()
    assert detail["previous_log"]["chain"] == second_chain and first_chain
    assert [e["chain"] for e in detail["earlier_logs"]] == [first_chain]


# ---------------------------------------------------------------------- 4. a shared archive drive
def _put(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_emptying_a_shared_drive_keeps_the_other_cameras_recordings(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    _put(root / layout.README)
    _put(root / layout.START_HERE)
    _put(root / layout.WATCH_HOWTO)
    for cam in ("CAM01", "CAM02"):
        _put(root / layout.ROOT / cam / "2026-12-01" / "000000Z_010000Z_abcd1234.ts")
        _put(root / layout.chain_heads_path(cam))
        _put(root / layout.playlist_rel_path(cam, "2026-12-01"))
        _put(root / layout.clock_dir(cam) / "2026-12-01" / "a.m3u8")
    targets, others = newlog.drive_targets(root, "CAM01")
    assert others == ["CAM02"]
    assert sorted(p.relative_to(root).as_posix() for p in targets) == sorted([
        f"{layout.ROOT}/CAM01", layout.playlist_rel_path("CAM01", "2026-12-01"), layout.clock_dir("CAM01")])
    for p in targets:
        newlog._remove(p)
    left = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert not any("CAM01" in f for f in left)
    assert sum("CAM02" in f for f in left) == 4 and layout.START_HERE in left and layout.README in left


def test_a_drive_used_by_this_camera_alone_is_emptied_as_before(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    _put(root / layout.README)
    _put(root / layout.START_HERE)
    _put(root / layout.ROOT / "CAM01" / "x.ts")
    _put(root / layout.playlist_rel_path("CAM01", "2026-12-01"))
    targets, others = newlog.drive_targets(root, "CAM01")
    assert others == [] and sorted(p.name for p in targets) == sorted([layout.ROOT, layout.WATCH_DIR, layout.START_HERE])


def test_the_new_log_step_says_which_cameras_are_kept(tmp_path: Path) -> None:
    from test_new_recording_log import Site

    site = Site(tmp_path)
    other = Path(site.drive.root) / layout.ROOT / "CAM02" / "2026-12-01" / "kept.ts"
    _put(other)
    plan = newlog.survey(site.cfg, locator=site.locator, same_volume_ok=True)
    assert plan.drives[0].other_cameras == ["CAM02"]
    assert any("CAM02 on it are KEPT" in line for line in newlog.describe(plan, site.cfg))
    site.new_log()
    assert other.is_file()
    assert not (Path(site.drive.root) / layout.ROOT / site.cfg.camera.id).exists()


# ---------------------------------------------------------------------- 2. an update whose program cannot start
@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_an_update_whose_program_cannot_start_goes_back(tmp_path: Path) -> None:
    """The update window runs the real script. The new Sentinel.exe is not a program at all, so Windows cannot
    start it. Before the fix the script ended there (``$ErrorActionPreference = 'Stop'``): the broken version
    stayed installed and recording stayed off. It must go back to the version installed before."""
    import os
    import shutil
    import subprocess
    from dataclasses import asdict

    from sentinel.update import apply as ap

    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    ps = system / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not ps.is_file():
        pytest.skip("no Windows PowerShell")
    app = tmp_path / "Sentinel"
    folders = ap.Folders(app)
    app.mkdir()
    # The installed version: any program that starts and ends (it is asked to "update restart" afterwards).
    shutil.copy2(system / "System32" / "whoami.exe", app / "Sentinel.exe")
    (app / "version.txt").write_text("old")
    staged = folders.staging("0.3.99")
    staged.mkdir()
    (staged / "Sentinel.exe").write_bytes(b"this is not a program")
    (staged / "version.txt").write_text("new")
    folders.work.mkdir()
    p = ap.Pending("update", "0.3.31", "0.3.99", str(app), str(staged), str(folders.previous), None,
                   asdict(ap.RecordingState()))
    p.reopen = False
    p.write(folders.state)
    script = folders.work / "finish-test.ps1"
    script.write_text(ap.finisher_script(p, folders, None), encoding="utf-8-sig")
    r = subprocess.run([str(ps), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                       capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    out = r.stdout + r.stderr
    assert (app / "version.txt").read_text() == "old", out                 # the version from before is back
    assert (app.parent / "Sentinel.failed-0.3.99" / "version.txt").read_text() == "new", out
    assert "could not be started" in out and "going back" in out, out
    assert not folders.state.exists(), out                                 # the window shows the real status


# ---------------------------------------------------------------------- 3. the gap switch waits its turn
def test_a_change_of_gap_reason_is_queued_behind_the_files_and_never_merged(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from conftest import make_config

    from sentinel.recorder.finalizer import Finalizer, GapJob, GapSwitchJob
    from sentinel.recorder.supervisor import RecordingSupervisor

    cfg = make_config(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    fin = Finalizer(cfg, led, None, None, None)                  # not started: the queue only
    sup = RecordingSupervisor.__new__(RecordingSupervisor)
    sup.cfg, sup.finalizer = cfg, fin
    sup.clock = SimpleNamespace(wall=lambda: 1_800_000_000.0)
    sup.ledger = SimpleNamespace(switch_open_gap=lambda *a, **k: pytest.fail("switched ahead of the queue"))
    fin.submit(GapJob("run-1", "motion_idle", {}))
    sup._switch_gap("resuming", "recording_resumed")
    sup._switch_gap("resuming", "recording_resumed")
    jobs = [fin._q.get_nowait() for _ in range(fin.pending())]
    assert [type(j).__name__ for j in jobs] == ["GapJob", "GapSwitchJob", "GapSwitchJob"]
    assert jobs[1].at_utc == "2027-01-15T08:00:00.000000Z" and jobs[1].new_reason == "resuming"
    # Done in the queue, it is the ledger's switch.
    led.begin_gap(cfg.camera.id, "2027-01-15T07:00:00.000000Z", "motion_idle", None, None, "segment_end", {})
    fin._run_job(jobs[1])
    gaps = led.query("SELECT reason, start_utc, end_utc FROM recording_gaps ORDER BY gap_id")
    assert [(g["reason"], g["end_utc"]) for g in gaps] == [("motion_idle", jobs[1].at_utc), ("resuming", None)]
    led.close()
