"""Start-up known-answer self-tests and tool identification (hardening 2026-12-11, sentinel.selftest)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from conftest import make_config

from sentinel import selftest
from sentinel.db import Ledger
from sentinel.service import RecorderService


def test_every_known_answer_test_passes_on_this_computer() -> None:
    checks = selftest.known_answer_tests("ffmpeg")
    assert [c.name for c in checks] == ["sha256", "canonical_json", "ledger_chain", "ed25519", "picture_hash"]
    assert all(c.ok for c in checks), [c for c in checks if not c.ok]


def test_the_chain_known_answer_is_the_specification_formula() -> None:
    """The constant is SHA-256(64 ASCII zeros || record), not something read back from the code under test."""
    want = hashlib.sha256(("0" * 64 + selftest._CHAIN_KAT_RECORD).encode("utf-8")).hexdigest()
    assert want == selftest._CHAIN_KAT_HASH


@pytest.mark.parametrize("target, attr, broken", [
    ("sentinel.ledgerchain", "canonical_json", lambda v: json.dumps(v)),
    ("sentinel.ledgerchain", "entry_hash", lambda prev, rec: hashlib.sha256(rec.encode()).hexdigest()),
    ("sentinel.selftest", "sha256_file", lambda p: ("0" * 64, 0)),
])
def test_a_broken_implementation_fails_its_known_answer_test(monkeypatch, target, attr, broken) -> None:
    import importlib

    monkeypatch.setattr(importlib.import_module(target), attr, broken)
    failed = [c for c in selftest.known_answer_tests(None) if not c.ok and c.name != "picture_hash"]
    assert failed, f"{attr} broken but every test passed"


def test_a_signature_check_that_accepts_anything_fails(monkeypatch) -> None:
    from sentinel.update import ed25519

    monkeypatch.setattr(ed25519, "verify", lambda *a: True)
    assert not next(c for c in selftest.known_answer_tests(None) if c.name == "ed25519").ok


def test_without_ffmpeg_the_picture_test_fails() -> None:
    c = next(c for c in selftest.known_answer_tests(None) if c.name == "picture_hash")
    assert not c.ok and "not available" in c.detail


def test_a_bundled_tool_that_differs_from_the_build_manifest_is_a_problem(tmp_path: Path) -> None:
    folder = tmp_path / "Sentinel"
    (folder / "ffmpeg").mkdir(parents=True)
    exe = folder / "ffmpeg" / "ffmpeg.exe"
    exe.write_bytes(b"the bundled program")
    good = hashlib.sha256(b"the bundled program").hexdigest()
    outside = tmp_path / "elsewhere.exe"
    outside.write_bytes(b"x")
    manifest = {"files": {"ffmpeg/ffmpeg.exe": good}}
    ids = selftest.tool_identity({"ffmpeg": str(exe), "other": str(outside), "gone": str(tmp_path / "no.exe")},
                                 folder, manifest)
    assert ids["ffmpeg"]["manifest"] == "matches" and ids["ffmpeg"]["sha256"] == good
    assert ids["other"]["manifest"] == "not bundled" and ids["other"]["sha256"]
    assert ids["gone"]["problem"] == "not found"
    exe.write_bytes(b"a changed program")
    assert selftest.tool_identity({"ffmpeg": str(exe)}, folder, manifest)["ffmpeg"]["manifest"] == "DIFFERS"
    assert selftest.tool_identity({"ffmpeg": str(exe)}, folder, None)["ffmpeg"]["manifest"] == "no build manifest"


def test_the_recorder_writes_the_self_test_and_tool_hashes_into_the_log(tmp_path: Path, monkeypatch) -> None:
    """Stops at once after the checks: the point is the event, not recording."""
    cfg = make_config(tmp_path)
    svc = RecorderService(cfg)
    monkeypatch.setattr("sentinel.service.Finalizer", _Stop)
    with pytest.raises(_Stopped):
        svc.run()
    led = Ledger(cfg.data_path / "sentinel.db", readonly=True)
    try:
        ev = led.query("SELECT severity, detail FROM events WHERE code='self_test'")
    finally:
        led.close()
    assert len(ev) == 1 and ev[0]["severity"] == "audit"
    d = json.loads(ev[0]["detail"])
    assert all(c["ok"] for c in d["checks"]) and len(d["checks"]) == 5
    assert d["tools"]["ffmpeg"]["sha256"] and d["tools"]["ffprobe"]["sha256"]


def test_a_failed_self_test_keeps_the_recorder_from_recording(tmp_path: Path, monkeypatch) -> None:
    cfg = make_config(tmp_path)
    monkeypatch.setattr(selftest, "known_answer_tests",
                        lambda ff, work=None: [selftest.Check("sha256", False, "gave the wrong answer")])
    svc = RecorderService(cfg)
    monkeypatch.setattr("sentinel.service.Finalizer", _Stop)
    from sentinel.service import EXIT_CONFIG

    assert svc.run() == EXIT_CONFIG
    led = Ledger(cfg.data_path / "sentinel.db", readonly=True)
    try:
        codes = [r["code"] for r in led.query("SELECT code FROM events ORDER BY event_id")]
        failed = led.query("SELECT message FROM events WHERE code='startup_failed'")[0]["message"]
    finally:
        led.close()
    assert "self_test" in codes and "startup_failed" in codes and "self-test sha256 failed" in failed
    status = json.loads((cfg.status_path).read_text("utf-8"))
    assert any(a["code"] == "C-001" for a in status["alerts"])


class _Stopped(Exception):
    pass


class _Stop:
    def __init__(self, *a, **k) -> None:
        raise _Stopped


def test_a_missing_temporary_folder_does_not_stop_the_recorder(tmp_path: Path, monkeypatch) -> None:
    """Full suite 2026-12-11: with the system's temporary folder missing (a service account's can be), the
    self-test failed and the recorder refused to record. It works in the recorder's own data folder."""
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "no-such-folder"))
    assert not all(c.ok for c in selftest.known_answer_tests("ffmpeg"))          # as it failed in the suite
    work = tmp_path / "data"
    work.mkdir()
    assert all(c.ok for c in selftest.known_answer_tests("ffmpeg", work))
    assert list(work.iterdir()) == []                                            # nothing left behind
