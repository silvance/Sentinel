"""Make the synthetic evidence that TC-INT, TC-LOG, TC-EXP and TC-PROV work on, with the REAL Sentinel code.

    PYTHONPATH="src;tests;tests/unit;tests/integration" python validation/tests/integrity/make_site.py <empty work folder>

What it makes, inside <work>/site:
* a recording log (data/sentinel.db) and sealed recordings (spool/) made by the real RecorderService, recording
  the simulated camera (sentinel.sim.camera, loopback only) with the BUNDLED FFmpeg of the 0.3.32 build
  (dist/Sentinel/ffmpeg, the same FFmpeg version as 0.3.33): two runs with a gap between them;
* per-picture lists (content hashes) completed by the real IntegrityWorker;
* an archive drive (archive_A/) written by the real ArchiveWorker, then swapped (index written);
* a review drive (review/) written by the real ReviewExporter, with MP4 videos, originals, per-picture lists,
  manifests, SHA256SUMS.txt and the chain-of-custody form;
* sentinel.toml, the configuration Sentinel's command line needs to check this log;
* site.json: paths and the SHA-256 of every file made (the media itself is not committed).

The simulated camera uses the FFmpeg on PATH (it needs libx264, which the bundled LGPL build lacks).
No real camera, network or personal data is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import DIST, env_record, scrub, write_config  # noqa: E402

BUNDLED = DIST / "ffmpeg"
os.environ["SENTINEL_TEST_TOOLS_DIR"] = str(BUNDLED)        # the recorder uses the bundled FFmpeg/FFprobe

from archive_helpers import FakeEjector, SwitchLocator, drain, make_drive  # noqa: E402
from conftest import base_config_dict, make_config  # noqa: E402
from harness import Harness, wait_for  # noqa: E402
from sentinel import __version__  # noqa: E402
from sentinel.archive.worker import ArchiveWorker  # noqa: E402
from sentinel.db import Ledger  # noqa: E402
from sentinel.export.engine import ReviewExporter  # noqa: E402
from sentinel.export.target import ExportTarget  # noqa: E402
from sentinel.media.probe import ffmpeg_version  # noqa: E402
from sentinel.platform import get_platform  # noqa: E402
from sentinel.recorder.integrity import IntegrityWorker  # noqa: E402
from sentinel.sim.camera import SimulatedCamera  # noqa: E402

ARCH = {"enabled": True, "drive_path": "unused", "require_drive_marker": False, "reserve_free_mb": 0.0,
        "poll_interval_s": 0.05, "chunk_mib": 1, "fsync_every_mib": 2, "max_rate_mb_s": 1000.0,
        "resume_policy": "any_drive"}
TZ = {"display_timezone": "UTC"}


def main(work: Path) -> int:
    site = work / "site"
    if site.exists() and any(site.iterdir()):
        raise SystemExit(f"{site} must be empty")
    site.mkdir(parents=True, exist_ok=True)
    arch = dict(ARCH, drive_path=str(site / "unused"))
    t0 = time.time()
    cam = SimulatedCamera(fps=15).start()
    h = Harness(site, cam.url, recording=dict(TZ), archive=arch)
    h.start()
    try:
        h.wait_sealed(3, timeout=90)
        cam.drop_clients()                                    # a gap and a second run
        wait_for(lambda: len(h.runs()) >= 2, 60, what="second run")
        h.wait_sealed(6, timeout=90)
    finally:
        h.stop()
        cam.stop()
    cfg_dict = base_config_dict(site, "tcp://127.0.0.1:9", recording=dict(TZ), archive=arch,
                                export={"content_check": "full"})
    cfg_path = write_config(cfg_dict, site / "sentinel.toml")
    cfg = make_config(site, "tcp://127.0.0.1:9", recording=dict(TZ), archive=arch, export={"content_check": "full"})
    db = cfg.data_path / "sentinel.db"
    led = Ledger(db)
    try:
        w = IntegrityWorker(cfg, led, get_platform(), ffmpeg_version(cfg.tools.ffmpeg))
        for s in led.segments_needing_content_hash():
            w.hash_segment(s["segment_id"])
        drive = make_drive(site, "A", marker=True)
        aw = ArchiveWorker(cfg, ledger=led, locator=SwitchLocator(drive), allow_same_volume=True,
                           lower_own_priority=False, remover=FakeEjector())
        drain(aw)
        aw.request_swap()
        swap = aw.step()
        review = site / "review"
        review.mkdir()
        target = ExportTarget(review, {"drive_uuid": "rev-validation", "label": "REVIEW"})
        res = ReviewExporter(cfg, target, ledger=led, allow_same_volume=True, operator_id="op-validation").run()
        assert res.state == "COMPLETE", res
    finally:
        led.close()
    files = {}
    for top in (site / "spool", site / "archive_A", site / "review"):
        for p in sorted(top.rglob("*")):
            if p.is_file():
                files[p.relative_to(site).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    doc = {"made_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "seconds": round(time.time() - t0, 1),
           "sentinel_version_code": __version__, "archive_swap_step": swap,
           "config": str(cfg_path), "db": str(db), "spool": str(cfg.spool_path), "data": str(cfg.data_path),
           "archive_drive": str(site / "archive_A"), "review_drive": str(review),
           "recorder_tools": {"ffmpeg": cfg.tools.ffmpeg, "ffprobe": cfg.tools.ffprobe},
           "environment": env_record(), "files_sha256": files}
    (site / "site.json").write_text(json.dumps(doc, indent=2), "utf-8")
    print(scrub(json.dumps({k: v for k, v in doc.items() if k != "files_sha256"}, indent=2)))
    print("files:", len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
