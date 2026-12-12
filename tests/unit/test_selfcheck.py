"""Self-check, last known good settings, history and restore (sentinel.selfcheck)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from gui_support import base_measurements, status_doc
from sentinel import selfcheck
from sentinel.clock import iso_utc
from sentinel.config import ConfigError, load_config
from sentinel.launcher import setup
from sentinel.paths import Layout


def _cfg(tmp: Path) -> Path:
    r = tmp / "m"
    lay = Layout("machine", r / "config" / "sentinel.toml", r / "config" / "camera.secret", r / "spool", r / "data",
                 r / "logs")
    p, _ = setup.write_setup(setup.SetupAnswers("192.0.2.5", "s", username="viewer", password="pw1"), lay)
    return p


def _reader(doc):  # noqa: ANN001, ANN202
    return lambda: (doc, None if doc else "not running")


def test_healthy_recorder_passes(tmp_path: Path) -> None:
    now = time.time()
    rep = selfcheck.run_checks(_cfg(tmp_path), _reader(status_doc(base_measurements(), now, last_segment_end=now - 30)),
                               now)
    assert rep.ok, rep.summary()
    assert [c.name for c in rep.checks][:3] == ["Settings file", "Recorder running", "Recorder state"]


@pytest.mark.parametrize("problem", ["not_running", "error", "no_files", "critical"])
def test_each_failure_is_named(tmp_path: Path, problem: str) -> None:
    now = time.time()
    doc = {"not_running": None,
           "error": status_doc(base_measurements(component_errors=["C-001"]), now),
           "no_files": status_doc(base_measurements(), now, last_segment_end=now - 3 * 3600),   # 1 h files
           "critical": status_doc(base_measurements(storage_level=__import__("sentinel.models", fromlist=["x"])
                                                    .StorageLevel.CRITICAL, ffmpeg_running=False,
                                                    media_seen_this_run=False, seconds_since_media_advance=None),
                                  now)}[problem]
    rep = selfcheck.run_checks(_cfg(tmp_path), _reader(doc), now)
    assert not rep.ok and rep.failures


def test_first_file_of_a_new_run_is_not_due_until_its_period_ends(tmp_path: Path) -> None:
    """One-hour files (owner request 2026-11-11): after a reconnect the last saved file can be hours old
    while the current one is still open; that is measured from the start of the current run."""
    now = time.time()
    cfg = _cfg(tmp_path)
    doc = status_doc(base_measurements(), now, last_segment_end=now - 5 * 3600)
    doc["recording"]["run_started_utc"] = iso_utc(now - 40 * 60)
    rep = selfcheck.run_checks(cfg, _reader(doc), now)
    assert rep.ok, rep.summary()
    doc["recording"]["run_started_utc"] = iso_utc(now - 3 * 3600)
    assert not selfcheck.run_checks(cfg, _reader(doc), now).ok
    doc = status_doc(base_measurements(), now)
    doc["last_segment"] = None
    doc["recording"]["run_started_utc"] = iso_utc(now - 10 * 60)
    rep = selfcheck.run_checks(cfg, _reader(doc), now)
    assert rep.ok and any("still open" in c.detail for c in rep.checks)


def test_files_are_not_required_right_after_a_restart(tmp_path: Path) -> None:
    now = time.time()
    doc = status_doc(base_measurements(), now, last_segment_end=now - 3600)
    assert selfcheck.run_checks(_cfg(tmp_path), _reader(doc), now, require_saved_file=False).ok


def test_known_good_includes_the_camera_account_and_restore_is_undoable(tmp_path: Path) -> None:
    p = _cfg(tmp_path)
    now = time.time()
    rep = selfcheck.run_checks(p, _reader(status_doc(base_measurements(), now, last_segment_end=now)), now)
    selfcheck.mark_known_good(p, rep)
    secret = Path(load_config(p).camera.credentials_file)
    good_text, good_secret = p.read_bytes(), secret.read_bytes()
    p.write_text(p.read_text(encoding="utf-8").replace('192.0.2.5:', '192.0.2.99:'), encoding="utf-8")
    secret.write_bytes(b"changed")
    backup = selfcheck.restore_known_good(p, clock=lambda: 1_800_000_000.0)
    assert p.read_bytes() == good_text and secret.read_bytes() == good_secret
    assert b"192.0.2.99" in backup.read_bytes()                  # the bad settings are kept: undoable
    assert selfcheck.history(p)[0] == backup


def test_an_invalid_file_is_never_restored(tmp_path: Path) -> None:
    p = _cfg(tmp_path)
    bad = tmp_path / "bad.toml"
    bad.write_text("[camera]\nid = 5\n", encoding="utf-8")
    before = p.read_bytes()
    with pytest.raises(ConfigError):
        selfcheck.restore(p, bad)
    assert p.read_bytes() == before


def test_the_check_after_a_change_ignores_alerts_the_change_did_not_cause(tmp_path: Path) -> None:
    """First review run, 2026-11-12: an open archive alert (e.g. A-004, a swap is overdue) made every check
    after a settings save fail, and the window put old settings back."""
    now = time.time()
    doc = status_doc(base_measurements(), now, last_segment_end=now - 30)
    doc["alerts"] = [{"code": "A-004", "severity": 3}, {"code": "S-002", "severity": 3}]
    cfg = _cfg(tmp_path)
    assert not selfcheck.run_checks(cfg, _reader(doc), now).ok
    before = {"alerts": [{"code": "S-002", "severity": 3}]}
    ignore = selfcheck.unrelated_alerts(_reader(before))
    assert {"A-004", "S-002"} <= ignore
    assert selfcheck.run_checks(cfg, _reader(doc), now, ignore_alerts=ignore).ok
    doc["alerts"].append({"code": "R-005", "severity": 3})     # a new recorder alert still fails the check
    assert not selfcheck.run_checks(cfg, _reader(doc), now, ignore_alerts=ignore).ok


def _offline_doc(now: float) -> dict:
    from sentinel.models import StorageLevel  # noqa: F401 - same helpers as the reviewer's experiment

    return status_doc(base_measurements(ffmpeg_running=False, media_seen_this_run=False,
                                        seconds_since_media_advance=None, seconds_since_last_seal=900,
                                        in_backoff=True, outage_seconds=600.0, last_end_reason="ffmpeg_error",
                                        attempts=20), now)


def _full_doc(now: float) -> dict:
    from sentinel.models import StorageLevel

    return status_doc(base_measurements(ffmpeg_running=False, media_seen_this_run=False,
                                        seconds_since_media_advance=None, seconds_since_last_seal=1500,
                                        storage_level=StorageLevel.CRITICAL, outage_seconds=1500.0,
                                        last_end_reason="storage_critical"), now)


@pytest.mark.parametrize("make", [_offline_doc, _full_doc], ids=["camera_offline", "storage_full"])
def test_a_problem_already_there_before_the_change_does_not_fail_the_check_after_it(tmp_path: Path, make) -> None:  # noqa: ANN001
    """Review 2026-12-10 (window finding 2): with the camera offline (R-003) or storage full (S-002) before a save,
    the check after it could never pass, and 3 minutes later the old settings were put back and the recorder
    restarted once more, although the change did not cause the problem."""
    now = time.time()
    cfg = _cfg(tmp_path)
    doc = make(now)
    assert doc["overall"] not in selfcheck.HEALTHY
    before = selfcheck.before_change(_reader(doc))
    rep = selfcheck.run_checks(cfg, _reader(doc), now, require_saved_file=False, before=before)
    assert rep.ok, rep.summary()
    assert rep.preexisting and all(c.ok is None for c in rep.preexisting)
    assert "before the change" in rep.summary()
    # Without knowing what was there before (System › Check settings) it is still a failure.
    assert not selfcheck.run_checks(cfg, _reader(doc), now, require_saved_file=False).ok


def test_a_new_problem_after_the_change_still_fails_the_check(tmp_path: Path) -> None:
    now = time.time()
    cfg = _cfg(tmp_path)
    before = selfcheck.before_change(_reader(_offline_doc(now)))
    assert not selfcheck.run_checks(cfg, _reader(_full_doc(now)), now, require_saved_file=False, before=before).ok
    healthy = selfcheck.before_change(_reader(status_doc(base_measurements(), now, last_segment_end=now)))
    assert not selfcheck.run_checks(cfg, _reader(_offline_doc(now)), now, require_saved_file=False,
                                    before=healthy).ok
    # a recorder that does not answer after the change is never excused
    assert not selfcheck.run_checks(cfg, _reader(None), now, require_saved_file=False,
                                    before=selfcheck.before_change(_reader(None))).ok
