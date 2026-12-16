"""Owner, 2026-12-15: two weeks of recordings made by mistake had to be deleted from the storage folder by hand, and
Sentinel then reported every one as missing for good: "mistaken recordings should be correctable".

``Sentinel.exe removed-by-hand`` states in the recording log that files which are already gone were removed on
purpose: by whom, why, and which. It deletes nothing, changes no earlier entry, and covers only files that are gone
now; anything missing later is reported again."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from archive_helpers import SwitchLocator, drain, make_drive
from sentinel import removed
from sentinel.archive.ledger import ArchiveLedger
from sentinel.config import AppConfig
from sentinel.export.planner import PlanError, Planner
from sentinel.ledgerchain import verify_ledger
from sentinel.platform import get_platform
from sentinel.recorder.integrity import IntegrityWorker
from sentinel.recorder.recovery import Recovery
from test_retention_units import Env, archive_then_remove_drive

T0 = 1_796_000_000.0


@pytest.fixture
def env(tmp_path: Path):  # noqa: ANN201
    e = Env(tmp_path, retention={"enabled": False})
    yield e
    e.close()


def _delete(env: Env, *ids: str) -> None:
    for i in ids:
        p = env.cfg.spool_path / env.ledger.get_segment(i)["rel_path"]
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        p.unlink()


def _audit(env: Env) -> IntegrityWorker:
    w = IntegrityWorker(env.cfg, env.ledger, get_platform(), None)
    w.audit_once()
    return w


def _state(env: Env, **kw: Any) -> removed.Result:
    return removed.account(env.ledger, env.cfg, who="A. Technician", reason="recorded by mistake during leave", **kw)


def _verify(env: Env) -> Any:
    return verify_ledger(env.ledger.path, spool_path=env.cfg.spool_path, check_files=True)


def test_the_reports_about_deleted_files_end_once_the_removal_is_stated(env: Env) -> None:
    ids = env.segments(6, start_epoch=T0)
    _delete(env, *ids[:3])
    w = _audit(env)
    al = ArchiveLedger(env.ledger, env.cfg.camera.id)
    assert w.outstanding_audit_failures() == 3 and al.backlog(None).segments == 6         # V-001, A-004
    res = _state(env)
    assert res.segment_ids == ids[:3]
    assert w.outstanding_audit_failures() == 0 and al.backlog(None).segments == 3
    Recovery(env.cfg, env.ledger, None)._check_sealed_files_exist()     # type: ignore[arg-type]
    assert not env.ledger.query("SELECT 1 FROM events WHERE code='sealed_file_missing'")


def test_the_log_says_who_why_and_which_and_still_checks_intact(env: Env) -> None:
    ids = env.segments(3, start_epoch=T0)
    before = [dict(env.ledger.get_segment(i)) for i in ids]
    _delete(env, ids[1])
    assert any(f.code == "file_missing" for f in _verify(env).findings)
    _state(env)
    rows = env.ledger.query("SELECT * FROM retention_deletions")
    assert [r["segment_id"] for r in rows] == [ids[1]] and rows[0]["state"] == "DONE"
    assert json.loads(rows[0]["archive_copies"]) == []
    assert removed.is_by_hand(rows[0]["reason"])
    assert "A. Technician" in rows[0]["reason"] and "recorded by mistake during leave" in rows[0]["reason"]
    ev = env.ledger.query("SELECT * FROM events WHERE code='recordings_removed_by_hand'")
    d = json.loads(ev[0]["detail"])
    assert len(ev) == 1 and ev[0]["severity"] == "audit" and d["who"] == "A. Technician"
    assert [f["segment_id"] for f in d["files"]] == [ids[1]] and d["files"][0]["sha256"] == before[1]["sha256"]
    assert "not known" in d["when_removed"]                         # only when it was stated is known
    after = [dict(env.ledger.get_segment(i)) for i in ids]
    for a, b in zip(before, after):                                 # every other fact about the recording stays
        assert {k for k in a if a[k] != b[k]} <= {"local_deleted_utc", "updated_utc", "audit_status", "last_audit_utc"}
    rep = _verify(env)
    assert rep.ok, rep.render_text()
    assert rep.files_removed_by_hand == 1 and rep.files_removed_by_retention == 0
    text = rep.render_text()
    assert "stated to have been removed by hand" in text and "after they were archived" not in text


def test_nothing_is_ever_deleted_and_files_that_are_there_are_left_out(env: Env) -> None:
    ids = env.segments(4, start_epoch=T0)
    _delete(env, ids[0])
    files = sorted(p for p in env.cfg.spool_path.rglob("*") if p.is_file())
    _state(env)
    assert sorted(p for p in env.cfg.spool_path.rglob("*") if p.is_file()) == files
    assert env.deleted() == ids[:1]


def test_a_file_that_goes_missing_later_is_reported_again(env: Env) -> None:
    ids = env.segments(3, start_epoch=T0)
    _delete(env, ids[0])
    _state(env)
    _delete(env, ids[1])
    assert _audit(env).outstanding_audit_failures() == 1
    assert any(f.code == "file_missing" for f in _verify(env).findings)


def test_only_the_chosen_dates_are_covered(env: Env) -> None:
    old, new = env.segments(1, start_epoch=T0), env.segments(1, start_epoch=T0 + 5 * 86400)
    env.segments(1, start_epoch=T0 + 6 * 86400)
    _delete(env, *old, *new)
    day = removed.survey(env.ledger, env.cfg).periods[0].start_local[:10]
    res = _state(env, first_day=day, last_day=day)
    assert res.segment_ids == old and env.deleted() == old


def test_a_changed_list_is_not_confirmed_unseen(env: Env) -> None:
    ids = env.segments(3, start_epoch=T0)
    _delete(env, ids[0])
    seen = removed.survey(env.ledger, env.cfg).fingerprint
    _delete(env, ids[1])
    with pytest.raises(removed.Refused, match="changed"):
        _state(env, expect=seen)
    assert env.deleted() == []


def test_an_absent_or_empty_recording_folder_is_a_fault_not_a_removal(env: Env) -> None:
    """The drive the recordings are on is not there, or was swapped: everything looks deleted."""
    ids = env.segments(2, start_epoch=T0)
    _delete(env, *ids)
    for p in sorted(env.cfg.spool_path.rglob("*"), reverse=True):
        if p.is_file():
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        p.unlink() if p.is_file() else p.rmdir()
    with pytest.raises(removed.Refused, match="recording folder"):
        _state(env)
    env.cfg.spool_path.rmdir()
    with pytest.raises(removed.Refused, match="recording folder"):
        _state(env)
    assert env.deleted() == []


def test_a_name_and_a_reason_are_required(env: Env) -> None:
    ids = env.segments(2, start_epoch=T0)
    _delete(env, ids[0])
    for who, reason in (("", "x"), ("A", " ")):
        with pytest.raises(removed.Refused):
            removed.account(env.ledger, env.cfg, who=who, reason=reason)
    assert env.deleted() == []


def test_a_recording_whose_sound_file_is_still_there_is_left_alone(env: Env) -> None:
    """The camera's own sound is evidence of its own: it must not be written off with the picture."""
    ids = env.segments(2, start_epoch=T0)
    seg = env.ledger.get_segment(ids[0])
    rel = str(Path(seg["rel_path"]).with_name("aud_000000.mka")).replace("\\", "/")
    (env.cfg.spool_path / rel).write_bytes(b"sound")
    env.ledger.seal_audio({"audio_id": "a1", "camera_id": seg["camera_id"], "run_id": seg["run_id"], "seq": 0,
                           "rel_path": rel, "segment_id": ids[0], "state": "FINALIZED", "sha256": "1" * 64,
                           "size_bytes": 5, "sealed_utc": seg["sealed_utc"], "created_utc": seg["created_utc"]}, [])
    _delete(env, ids[0])
    s = removed.survey(env.ledger, env.cfg)
    assert s.files == [] and s.sound_still_here == 1
    (env.cfg.spool_path / rel).unlink()
    assert _state(env).segment_ids == ids[:1]
    assert env.ledger.query("SELECT local_deleted_utc FROM audio_files")[0]["local_deleted_utc"]
    assert _verify(env).ok


def _plan(env: Env) -> Any:
    return Planner(env.ledger, env.cfg.spool_path, env.cfg.camera.id, ZoneInfo("UTC")).plan("review-x", None, 10**12)


def test_a_review_drive_can_be_made_again_and_says_what_was_removed(env: Env) -> None:
    ids = env.segments(4, start_epoch=T0)
    _delete(env, *ids[:2])
    with pytest.raises(PlanError):
        _plan(env)
    _state(env)
    plan = _plan(env)
    assert {i.segment_id for i in plan.items if i.segment_id} == set(ids[2:])
    w = {x["code"]: x for x in plan.to_json()["warnings"]}
    assert set(w["footage_removed_by_hand"]["segment_ids"]) == set(ids[:2])
    assert "no copy" in w["footage_removed_by_hand"]["message"]
    assert "recorded by mistake during leave" in json.dumps(w["footage_removed_by_hand"])
    assert "footage_only_on_archive_drive" not in w                 # it is on none


def test_a_removed_recording_with_an_archive_copy_is_still_said_to_be_there(env: Env) -> None:
    ids = env.segments(3, start_epoch=T0)
    archive_then_remove_drive(env)
    _delete(env, ids[0])
    _state(env)
    row = env.ledger.query("SELECT * FROM retention_deletions")[0]
    assert [c["state"] for c in json.loads(row["archive_copies"])][:1] == ["VERIFIED"]
    w = {x["code"]: x for x in _plan(env).to_json()["warnings"]}
    assert w["footage_only_on_archive_drive"]["segment_ids"] == ids[:1] and "footage_removed_by_hand" not in w


def test_the_archive_copier_stops_reporting_it_at_once(env: Env, tmp_path: Path) -> None:
    ids = env.segments(3, start_epoch=T0)
    _delete(env, ids[0])
    w = env.worker(SwitchLocator(make_drive(tmp_path, "A")))
    drain(w)
    assert set(w.source_failed) == {ids[0]}                         # A-008
    _state(env)
    w.step()
    assert not w.source_failed                                      # not only an hour later


# ---------------------------------------------------------------------------- the command
def _main(cfg: AppConfig, path: Path, *, admin: bool = True, **kw: Any) -> int:
    return removed.main(path, admin=lambda: admin, interactive=False, load=lambda _p: cfg, **kw)


@pytest.fixture
def cfg_file(tmp_path: Path) -> Path:
    p = tmp_path / "sentinel.toml"
    p.write_text("", "utf-8")
    return p


def test_the_command_lists_first_and_changes_nothing_without_the_words(env: Env, cfg_file: Path, capsys: Any) -> None:
    ids = env.segments(3, start_epoch=T0)
    _delete(env, *ids[:2])
    n = len(env.ledger.query("SELECT 1 FROM events"))
    assert _main(env.cfg, cfg_file, list_only=True, admin=False) == 0
    assert "2 recordings" in capsys.readouterr().out
    assert _main(env.cfg, cfg_file, who="A", reason="r") == removed.EXIT_REFUSED
    assert _main(env.cfg, cfg_file, who="A", reason="r", confirm="REMOVED", admin=False) == removed.EXIT_REFUSED
    assert "administrator" in capsys.readouterr().out
    assert env.deleted() == [] and len(env.ledger.query("SELECT 1 FROM events")) == n
    assert _main(env.cfg, cfg_file, who="A", reason="r", confirm="REMOVED") == 0
    assert env.deleted() == ids[:2]
    assert _main(env.cfg, cfg_file, who="A", reason="r", confirm="REMOVED") == 0
    assert "No recording is missing" in capsys.readouterr().out


def test_the_list_for_the_window(env: Env, cfg_file: Path, capsys: Any) -> None:
    ids = env.segments(4, start_epoch=T0)
    _delete(env, ids[0], ids[1], ids[3])
    assert _main(env.cfg, cfg_file, as_json=True) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["files"] == 3 and [p["files"] for p in d["periods"]] == [2, 1] and d["fingerprint"]
    assert d["with_archive_copy"] == 0


def test_the_command_is_wired_up() -> None:
    from sentinel.launcher.cli import build_parser

    a = build_parser().parse_args(["removed-by-hand", "--list", "--from", "2026-12-01", "--until", "2026-12-14"])
    assert a.cmd == "removed-by-hand" and a.first_day == "2026-12-01" and a.last_day == "2026-12-14"


def test_the_independent_verifier_accepts_the_log_afterwards(env: Env) -> None:
    from test_independent_verifier import verify

    ids = env.segments(4, start_epoch=T0)
    _delete(env, *ids[:2])
    _state(env)
    code, doc = verify("ledger", env.ledger.path)
    assert code == 0, doc
