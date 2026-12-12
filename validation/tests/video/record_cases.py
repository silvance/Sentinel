"""Record the reference stream with the real recorder (tests/integration/harness.py) for TC-VID / TC-TIME.

Usage, from the worktree root (PowerShell or Git Bash), with the repository's virtualenv:
    PYTHONPATH="src;tests;tests/unit;tests/integration" \
    SENTINEL_TEST_TOOLS_DIR="<repo>/dist/Sentinel/ffmpeg" \
    python validation/tests/video/record_cases.py WORKDIR --cases clean4,clean10,outage,freeze,stall --reps 3

WORKDIR must already hold ref/ref.ts and ref/truth.json (refstream.py). For each case and repetition it writes
WORKDIR/runs/<case>_r<rep>/ with: camera.json (the test camera's send log), meta.json (what was done when, on
the wall clock), and the recorder's own spool/ and data/ folders (the recordings and the recording log).

SENTINEL_TEST_TOOLS_DIR makes the recorder use the bundled LGPL FFmpeg/FFprobe (as delivered); the test camera
needs no FFmpeg at all (it sends the pre-encoded reference).

After the harness stops, content hashes the service had not finished are completed by Sentinel's own
IntegrityWorker.hash_segment (what the service does at its next start), so every file gets its sidecar.
"""

from __future__ import annotations

import argparse
import json
import os
import platform as pyplatform
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent

CASES = {
    # name: (recording overrides, timeline)
    "clean4": ({"segment_seconds": 4}, [("wait", 40)]),
    "clean10": ({"segment_seconds": 10}, [("wait", 45)]),
    "outage": ({"segment_seconds": 4}, [("wait", 16), ("cmd", "offline"), ("wait", 8), ("cmd", "online"),
                                         ("wait", 26)]),
    "freeze": ({"segment_seconds": 4, "stall_timeout_s": 15, "io_timeout_s": 30},
               [("wait", 16), ("cmd", "freeze"), ("wait", 8), ("cmd", "resume"), ("wait", 30)]),
    "stall": ({"segment_seconds": 4}, [("wait", 16), ("cmd", "freeze"), ("wait", 10), ("cmd", "resume"),
                                        ("wait", 26)]),
    # Added after the first matrix (see ACCEPTANCE_CRITERIA.md): the stall case with the SHIPPED recording
    # timeouts (config.py defaults) instead of the harness's short test timeouts; a 25 s freeze, long enough
    # that FFmpeg's I/O timeout ends the first run and a second attempt starts while the camera is still frozen.
    "stall_defaults": ({"segment_seconds": 4, "connect_timeout_s": 20.0, "stall_timeout_s": 15.0,
                        "io_timeout_s": 10.0, "stop_grace_s": 8.0, "backoff_initial_s": 1.0, "backoff_max_s": 30.0},
                       [("wait", 16), ("cmd", "freeze"), ("wait", 25), ("cmd", "resume"), ("wait", 40)]),
}


def cpu_load() -> float | None:
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-Command",
                             "(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage "
                             "-Average).Average"], capture_output=True, text=True, timeout=30)
        return float(cp.stdout.strip())
    except Exception:  # noqa: BLE001
        return None


def run_case(work: Path, case: str, rep: int) -> dict:
    from harness import Harness, wait_for  # noqa: PLC0415
    from sentinel.db import Ledger  # noqa: PLC0415
    from sentinel.media.probe import ffmpeg_version  # noqa: PLC0415
    from sentinel.platform import get_platform  # noqa: PLC0415
    from sentinel.recorder.integrity import IntegrityWorker  # noqa: PLC0415

    rec, timeline = CASES[case]
    d = work / "runs" / f"{case}_r{rep}"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    meta: dict = {"case": case, "rep": rep, "recording": rec, "timeline": timeline, "marks": [],
                  "cpu_load_before": cpu_load()}

    def mark(what: str, **kw: object) -> None:
        meta["marks"].append({"t": time.time(), "what": what, **kw})

    cam = subprocess.Popen([sys.executable, str(HERE / "testcamera.py"), str(work / "ref"),
                            "--log", str(d / "camera.json")],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert cam.stdout is not None and cam.stdin is not None
    line = cam.stdout.readline().strip()
    port = int(line.split()[1])
    mark("camera_started", port=port)
    time.sleep(1.0)
    h = Harness(d, f"tcp://127.0.0.1:{port}", recording=dict(rec))
    meta["config"] = {"recording": {k: getattr(h.cfg.recording, k) for k in
                                    ("segment_seconds", "stall_timeout_s", "io_timeout_s", "connect_timeout_s",
                                     "max_internal_gap_s", "timeline_drift_tolerance_s", "frame_hashes",
                                     "content_hash", "validation", "max_clock_drift_ppm")},
                      "ffmpeg": h.cfg.tools.ffmpeg, "ffprobe": h.cfg.tools.ffprobe,
                      "poll_interval_s": h.cfg.service.poll_interval_s}
    mark("harness_start")
    h.start()
    try:
        for kind, val in timeline:
            if kind == "wait":
                time.sleep(float(val))
            else:
                cam.stdin.write(f"{val}\n")
                cam.stdin.flush()
                mark("camera_cmd", cmd=val)
        # Give the deferred content-hash worker a chance to catch up (not required: completed below).
        try:
            wait_for(lambda: sum(1 for s in h.segments() if s["sha256"] and not s["content_sha256"]) == 0,
                     20, what="content hashes")
        except AssertionError:
            pass
        meta["cpu_load_during"] = cpu_load()
    finally:
        mark("harness_stop_requested")
        try:
            h.stop()
            meta["chain_verified_after_stop"] = True
        except AssertionError as exc:
            meta["chain_verified_after_stop"] = False
            meta["stop_error"] = str(exc)
        mark("harness_stopped", exit_code=h.exit_code)
        cam.stdin.write("quit\n")
        cam.stdin.flush()
        cam.wait(30)
        mark("camera_quit")
    # Complete deferred content hashes with Sentinel's own worker (what the service does at its next start).
    db = h.cfg.data_path / "sentinel.db"
    led = Ledger(db)
    try:
        w = IntegrityWorker(h.cfg, led, get_platform(), ffmpeg_version(h.cfg.tools.ffmpeg))
        done = []
        for row in led.segments_needing_content_hash(3):
            ok = w.hash_segment(row["segment_id"])
            done.append({"segment_id": row["segment_id"], "ok": ok})
        meta["content_hash_completed_after_stop"] = done
    finally:
        led.close()
    from sentinel.ledgerchain import verify_ledger  # noqa: PLC0415
    meta["chain_ok_final"] = verify_ledger(db).ok
    meta["spool"] = str(h.cfg.spool_path)
    meta["data"] = str(h.cfg.data_path)
    (d / "meta.json").write_text(json.dumps(meta, indent=1), "utf-8")
    return meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("--cases", default="clean4,clean10,outage,freeze,stall")
    ap.add_argument("--reps", default="1,2,3")
    a = ap.parse_args()
    os.environ.setdefault("SENTINEL_TEXT_STATUS", "1")
    env = {"python": sys.version, "platform": pyplatform.platform(), "cpu_count": os.cpu_count(),
           "SENTINEL_TEST_TOOLS_DIR_set": bool(os.environ.get("SENTINEL_TEST_TOOLS_DIR"))}
    print(json.dumps(env))
    for rep in [int(x) for x in a.reps.split(",")]:
        for case in a.cases.split(","):
            t = time.time()
            try:
                m = run_case(a.work, case, rep)
                print(f"{case} r{rep}: done in {time.time() - t:.0f} s; chain_ok={m['chain_ok_final']} "
                      f"load={m.get('cpu_load_before')}/{m.get('cpu_load_during')}", flush=True)
            except Exception:  # noqa: BLE001
                print(f"{case} r{rep}: ERROR\n{traceback.format_exc()}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
