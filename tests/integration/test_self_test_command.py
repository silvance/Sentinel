"""``Sentinel.exe self-test`` (hardening 2026-12-11): the program records a test picture and checks its own work."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import requires_ffmpeg

from sentinel import selftest_run

pytestmark = [pytest.mark.integration, requires_ffmpeg]


def test_the_self_test_passes_and_writes_its_report(tmp_path: Path) -> None:
    lines: list[str] = []
    passed, report, doc = selftest_run.run_self_test(seconds=24, out_dir=tmp_path / "out", say=lines.append)
    assert passed, "\n".join(lines)
    names = [c["name"] for c in doc["checks"]]
    for must in ("known answer: sha256", "known answer: picture_hash", "file hashes recomputed",
                 "picture hashes recomputed", "camera-off time is a gap", "no gap over footage", "recording log",
                 "tamper: one bit of a recording", "tamper: a log entry changed", "tamper: end of the log removed"):
        assert must in names, must
    assert report.read_text("utf-8").startswith("SENTINEL TOOL SELF-TEST")
    assert "not a validation" in report.read_text("utf-8")
    assert json.loads(report.with_suffix(".json").read_text("utf-8"))["result"] == "PASS"
    assert not Path(lines[0].split("Working folder: ")[1]).exists()          # the temporary recordings are gone


def test_a_check_that_fails_makes_the_whole_self_test_fail(tmp_path: Path, monkeypatch) -> None:
    """If tamper detection did not work, the report must say FAIL (here: the check of a changed byte is
    defeated by a verifier that finds nothing)."""
    from sentinel import ledgerchain

    real = ledgerchain.verify_ledger
    calls = {"n": 0}

    def blind_after_first(*a, **k):  # noqa: ANN002, ANN003, ANN202
        calls["n"] += 1
        rep = real(*a, **k)
        if calls["n"] == 2:                      # the first tamper check
            rep.findings.clear()
        return rep

    monkeypatch.setattr(ledgerchain, "verify_ledger", blind_after_first)
    passed, report, doc = selftest_run.run_self_test(seconds=24, out_dir=tmp_path / "out", say=lambda _s: None)
    assert not passed and doc["result"] == "FAIL"
    bad = [c for c in doc["checks"] if not c["ok"]]
    assert [c["name"] for c in bad] == ["tamper: one bit of a recording"] and "NOT reported" in bad[0]["detail"]
