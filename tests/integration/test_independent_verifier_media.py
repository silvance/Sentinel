"""tools/sentinel_verify.py (docs/13) on real recordings: RecorderService + SimulatedCamera + FFmpeg record,
the real ReviewExporter makes a review drive with MP4 videos, and the verifier (its own process, ``python -I``,
no Sentinel code) checks the drive, every picture of every video against Sentinel's per-picture lists, and the
recording log against the head the export saved. Both implementations must agree."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from conftest import make_config, requires_ffmpeg
from harness import Harness, wait_for
from sentinel import ledgerchain as lc
from sentinel.db import Ledger
from sentinel.export.engine import ReviewExporter
from sentinel.export.target import ExportTarget
from sentinel.media.probe import ffmpeg_version
from sentinel.platform import get_platform
from sentinel.recorder.integrity import IntegrityWorker
from sentinel.sim.camera import SimulatedCamera

pytestmark = [pytest.mark.integration, requires_ffmpeg]

TOOL = Path(__file__).resolve().parents[2] / "tools" / "sentinel_verify.py"
TZ = {"display_timezone": "America/New_York"}


def verify(*args: Any) -> tuple[int, dict[str, Any]]:
    cp = subprocess.run([sys.executable, "-I", str(TOOL), *map(str, args), "--json"], capture_output=True,
                        timeout=600)
    doc = json.loads(cp.stdout.decode("utf-8"))
    assert doc["exit_code"] == cp.returncode
    return cp.returncode, doc


def test_real_recordings_review_drive_pictures_and_log(tmp_path: Path) -> None:
    cam = SimulatedCamera(fps=15).start()
    h = Harness(tmp_path, cam.url, recording=dict(TZ))
    h.start()
    try:
        h.wait_sealed(3, timeout=60)
        cam.drop_clients()                                    # a gap and a second run
        wait_for(lambda: len(h.runs()) >= 2, 30, what="second run")
        h.wait_sealed(5, timeout=60)
    finally:
        h.stop()
        cam.stop()
    cfg = make_config(tmp_path, "tcp://127.0.0.1:9", recording=dict(TZ), export={"content_check": "full"})
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        w = IntegrityWorker(cfg, led, get_platform(), ffmpeg_version(cfg.tools.ffmpeg))
        for s in led.segments_needing_content_hash():          # per-picture lists still deferred at shutdown
            w.hash_segment(s["segment_id"])
        root = tmp_path / "review"
        root.mkdir()
        target = ExportTarget(root, {"drive_uuid": "rev-media", "label": "REVIEW"})
        res = ReviewExporter(cfg, target, ledger=led, allow_same_volume=True, operator_id="op-1").run()
        assert res.state == "COMPLETE", res
        verified = {r["dest_rel_path"]: r["sha256"] for r in led.query("SELECT * FROM export_items WHERE "
                                                                          "state='VERIFIED'")}
    finally:
        led.close()

    # 1. The drive: every file as listed, nothing else, the same files Sentinel recorded as verified.
    code, doc = verify("drive", root)
    assert code == 0, doc["problems"]
    # The chain-of-custody form is in no list on the drive; the verifier checks what it states instead.
    assert doc["files"] == {p: s for p, s in verified.items()
                            if not p.endswith("/SHA256SUMS.txt") and not p.startswith("Chain_of_Custody_")}
    manifest_rel = next(p for p in verified if p.endswith("Export_Manifest.json"))
    manifest = json.loads((root / manifest_rel).read_bytes())
    assert manifest["derivatives"], "the export made no MP4 video"

    # 2. Every picture of every MP4 against the per-picture lists of its originals, in order. Pictures Sentinel
    #    itself could not compare (damaged final pictures of an interrupted recording) are the only differences.
    for d in manifest["derivatives"]:
        lists = [root / next(f["framehash_path"] for f in manifest["files"] if f["path"] == s["original_path"])
                 for s in d["sources"]]
        code, out = verify("frames", root / d["path"], *lists)
        damaged = d["content_check"]["unverifiable_damaged_frames"]
        assert out["differing"] == damaged, (d["path"], out["problems"], damaged)
        assert code == (1 if damaged else 0)
        if not damaged:
            assert out["content_sha256_video"] == d["content_sha256"]
    # ... and every original against its own list.
    for o in manifest["originals"]:
        if o["framehash_file"]:
            code, out = verify("frames", root / o["exported_path"], root / o["framehash_file"])
            assert code == 0, (o["exported_path"], out["problems"])
            assert out["content_sha256_video"] == o["content_sha256"]

    # 3. The recording log against the head this export saved (and the heads the recorder kept beside it).
    db = cfg.data_path / "sentinel.db"
    code, doc = verify("ledger", db, "--anchors-from", root)
    rep = lc.verify_ledger(db, anchors=lc.anchors_from(root)[0], drives=[str(root)], camera_id=cfg.camera.id)
    assert code == {0: 0, 1: 1, 2: 2, 3: 2}[lc.exit_status(rep)] == 0, (doc["problems"], doc["not_checked"])
    assert doc["head"]["hash"] == rep.head.hash and doc["heads_compared"] == rep.anchors_checked
