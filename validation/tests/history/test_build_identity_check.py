"""Tests of build_identity_check.py: a synthetic program folder and release record made here (ground truth), and,
when SENTINEL_BUILD_DIR and SENTINEL_RELEASES are set, the real 0.3.32 build against the release records.

    set SENTINEL_BUILD_DIR=<repo>\\dist\\Sentinel      (the 0.3.32 build)
    set SENTINEL_RELEASES=<repo>\\releases
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import build_identity_check as bic  # noqa: E402


def _make(tmp: Path) -> tuple[Path, Path]:
    folder = tmp / "Sentinel"
    (folder / "_internal").mkdir(parents=True)
    files = {"Sentinel.exe": b"MZ program", "_internal/base_library.zip": b"PK zip", "READ-ME-FIRST.txt": b"hello"}
    for k, v in files.items():
        (folder / k).write_bytes(v)
    rel = tmp / "release.json"
    rel.write_text(json.dumps({"version": "9.9.9", "git_commit": "abc1234",
                               "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}), "utf-8")
    return folder, rel


def test_identical_folder_matches(tmp_path: Path) -> None:
    folder, rel = _make(tmp_path)
    assert bic.main([str(folder), str(rel)]) == 0


def test_one_changed_byte_and_a_planted_dll_are_found(tmp_path: Path) -> None:
    folder, rel = _make(tmp_path)
    (folder / "Sentinel.exe").write_bytes(b"MZ prograM")
    r = bic.compare(folder, rel)
    assert r["changed"] == ["Sentinel.exe"] and not r["exact_match"]
    folder2, rel2 = _make(tmp_path / "b")
    (folder2 / "_internal" / "evil.dll").write_bytes(b"x")
    r2 = bic.compare(folder2, rel2)
    assert r2["unlisted_code"] == ["_internal/evil.dll"] and not r2["exact_match"]


BUILD, RELEASES = os.environ.get("SENTINEL_BUILD_DIR"), os.environ.get("SENTINEL_RELEASES")


@pytest.mark.skipif(not (BUILD and RELEASES), reason="SENTINEL_BUILD_DIR / SENTINEL_RELEASES not set")
def test_the_real_0332_build_matches_its_record_and_not_0328() -> None:
    r32 = bic.compare(Path(BUILD), Path(RELEASES) / "0.3.32" / "release.json")
    r28 = bic.compare(Path(BUILD), Path(RELEASES) / "0.3.28" / "release.json")
    print(json.dumps({"0.3.32": {k: (len(v) if isinstance(v, list) else v) for k, v in r32.items()},
                      "0.3.28": {k: (len(v) if isinstance(v, list) else v) for k, v in r28.items()}}))
    assert r32["exact_match"], (r32["changed"][:5], r32["missing"][:5], r32["unlisted_code"][:5])
    assert not r28["exact_match"]
