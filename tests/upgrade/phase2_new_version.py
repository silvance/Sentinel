"""Upgrade test, phase 2 - run with the merged hardening code on PYTHONPATH, on the folders phase 1 (0.3.28) left.

Checks that nothing genuine reads as altered after the update, and that the new version records on.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

from archive_helpers import SwitchLocator, drain, make_drive
from conftest import make_config
from harness import Harness, wait_for

from sentinel import __version__
from sentinel import ledgerchain as lc
from sentinel.archive.worker import ArchiveWorker
from sentinel.db import Ledger
from sentinel.sim.camera import SimulatedCamera

base = Path(sys.argv[1])
repo = Path(sys.argv[2])
VERIFIER = repo / "tools" / "sentinel_verify.py"
ARCH = {"enabled": True, "drive_path": str(base / "unused"), "require_drive_marker": False, "reserve_free_mb": 0.0,
        "poll_interval_s": 0.05, "chunk_mib": 1, "fsync_every_mib": 2, "max_rate_mb_s": 1000.0,
        "resume_policy": "any_drive"}
cfg = make_config(base, archive=ARCH)
db = cfg.data_path / "sentinel.db"
A, B = base / "archive_A", base / "archive_B"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def verify(drive, label, expect):
    found, notes = lc.anchors_from(drive)
    rep = lc.verify_ledger(db, spool_path=cfg.spool_path, check_files=True, anchors=found, drives=[str(drive)],
                           camera_id=cfg.camera.id, status_path=cfg.status_path)
    code = lc.exit_status(rep)
    first = rep.first.message if rep.first else (rep.unconfirmed[0].message if rep.unconfirmed else "")
    check(f"Sentinel ledger verify against {label}: exit {code} (expected {expect})", code == expect, first[:160])
    return rep


def independent(*args, expect):
    cp = subprocess.run([sys.executable, "-I", str(VERIFIER), *map(str, args)], capture_output=True, text=True,
                        timeout=600)
    last = [ln for ln in cp.stdout.splitlines() if ln.strip()][-1:] or [cp.stderr.strip()[-200:]]
    check(f"independent verifier {' '.join(a if isinstance(a, str) else a.name for a in args)}: exit "
          f"{cp.returncode} (expected {expect})", cp.returncode == expect, last[0][:160])


print("code version", __version__)
# 1. the log written by 0.3.28, as it is, before the new version has touched it
verify(B, "drive B (copies of this log)", 0)
verify(A, "drive A (only the test log's copies; nothing of this log)", 2)
aside = sorted((cfg.data_path / "previous-recording-logs").iterdir())[0] / "sentinel.db"
found, _ = lc.anchors_from(A)
rep = lc.verify_ledger(aside, anchors=found, drives=[str(A)], camera_id=cfg.camera.id, use_local_anchors=False)
check(f"the set-aside test log against drive A: exit {lc.exit_status(rep)} (expected 0)", lc.exit_status(rep) == 0,
      rep.first.message[:160] if rep.first else "")
independent("ledger", db, "--anchors-from", B, "--camera", cfg.camera.id, expect=0)
independent("drive", B, expect=0)
independent("drive", A, expect=0)

# 2. the new version records on the same folders
with SimulatedCamera(fps=15) as cam:
    h = Harness(base, cam.url, archive=ARCH).start()
    alerts = set()
    try:
        wait_for(lambda: h.status().get("overall") == "RECORDING", 60, what="recording with the new version")
        t_end = time.time() + 20
        while time.time() < t_end:
            alerts |= {a["code"] for a in h.status().get("alerts", [])}
            time.sleep(0.5)
    finally:
        h.stop()                                    # the harness verifies the log after the stop
st = [json.loads(r["detail"]) for r in h.events("self_test")]
check("new version: start-up self-test passed and is in the log", bool(st) and all(c["ok"] for c in st[-1]["checks"]),
      str([c["name"] for c in st[-1]["checks"]]) if st else "no self_test event")
# Z-001: the test camera. A-007 (archive copying not running): this test runs the copier separately, after the
# recording; on a real computer the copier runs beside the recorder.
check("new version: no alert other than the test camera's and A-007", alerts <= {"Z-001", "A-007"}, str(sorted(alerts)))
led = Ledger(db)
try:
    w = ArchiveWorker(cfg, ledger=led, locator=SwitchLocator(make_drive(base, "B")),   # the drive as it is
                      allow_same_volume=True, lower_own_priority=False)
    print("copier:", drain(w)[-3:])
finally:
    led.close()
verify(B, "drive B after the new version copied to it", 0)
independent("ledger", db, "--anchors-from", B, "--camera", cfg.camera.id, expect=0)
independent("drive", B, expect=0)
print("UPGRADE TEST:", "PASS" if all(ok for _, ok in results) else "FAIL",
      f"({sum(ok for _, ok in results)} of {len(results)})")
