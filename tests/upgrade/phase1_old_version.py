"""Upgrade test, phase 1 - run with the 0.3.28 code (worktree at ecc67cb) on PYTHONPATH.

Like the laptop: the recorder records (simulated camera) and its copies go to archive drive A; then
"Start a new recording log" with only drive B plugged in (A keeps the test log's files and fingerprints);
then it records again and copies to drive B.
"""
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from archive_helpers import SwitchLocator, drain, make_drive
from harness import Harness, wait_for

from sentinel import __version__, newlog
from sentinel.archive.worker import ArchiveWorker
from sentinel.db import Ledger
from sentinel.sim.camera import SimulatedCamera

base = Path(sys.argv[1])
base.mkdir(parents=True, exist_ok=True)
ARCH = {"enabled": True, "drive_path": str(base / "unused"), "require_drive_marker": False, "reserve_free_mb": 0.0,
        "poll_interval_s": 0.05, "chunk_mib": 1, "fsync_every_mib": 2, "max_rate_mb_s": 1000.0,
        "resume_policy": "any_drive"}
print("code version", __version__)


class Control:
    name = "test"

    def __init__(self):
        self.running = False

    def is_running(self):
        return self.running

    def stop(self, timeout_s=90.0):
        self.running = False
        return True

    def start(self):
        self.running = True
        return SimpleNamespace(ok=True, code=None, detail="started (test)")


def record(cam, seconds, drive):
    h = Harness(base, cam.url, archive=ARCH).start()
    try:
        wait_for(lambda: h.status().get("overall") == "RECORDING", 40, what="recording")
        time.sleep(seconds)
    finally:
        h.stop()
    led = Ledger(h.cfg.data_path / "sentinel.db")
    try:
        w = ArchiveWorker(h.cfg, ledger=led, locator=SwitchLocator(drive), allow_same_volume=True,
                          lower_own_priority=False)
        print("copier:", drain(w)[-3:])
        w.stop(30) if hasattr(w, "stop") else None
    finally:
        led.close()
    return h


a = make_drive(base, "A", marker=True)
b = make_drive(base, "B", marker=True)
with SimulatedCamera(fps=15) as cam:
    h = record(cam, 20, a)
    print("test log: segments", len(h.segments()), "runs", len(h.runs()))
    res = newlog.run(base / "sentinel.toml", h.cfg, who="Upgrade test", reason="testing finished",
                     control=Control(), locator=SwitchLocator(b), same_volume_ok=True, say=lambda s: None,
                     sleep=lambda s: None)
    print("new log: set aside to", res.set_aside, "drives emptied", [d.label for d in res.drives])
    h2 = record(cam, 20, b)
    print("real log: segments", len(h2.segments()), "runs", len(h2.runs()))
print("PHASE1 DONE", base)
