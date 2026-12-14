"""One trial on this computer: the reference camera in its own process, Sentinel's recorder beside it, then
the comparison.

    python validation/tests/reference/trial_local.py DATASET WORKDIR --name NAME [--seconds 300]
           [--segment-seconds 60] [--script FILE] [--results FOLDER] [--tools-dir FFMPEG_BIN]

This is a development trial, not the real-camera campaign: both ends run on one computer over the loopback
address, and the recorder is Sentinel's service started from the source tree by the test harness
(``tests/integration/harness.py``), with the FFmpeg in ``--tools-dir`` (the bundled build). It shows that the
reference kit works and what Sentinel does with this source. On the test network the reference camera runs on
a second computer (``refcam.py --host <its address>``), the installed Sentinel records it like any camera, and
``refcheck.py`` is run on a copy of the recording.

Steps: start ``refcam.py`` (with the fault script, if any); start the recorder with sound on and native sound
kept; wait; stop the recorder normally; stop the reference camera; let Sentinel check its own recording log
(REF-L1); run ``refcheck.py``. Writes <results>/<name>.json, .txt, and <name>.sent.jsonl (the reference
camera's log).

``--recheck`` records nothing: it runs the two checks again on the recording an earlier trial of that name left
in WORKDIR (after a change to ``refcheck.py``), keeps what that trial noted about itself, and says in the report
that it is a second check of the same recording.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset", type=Path)
    ap.add_argument("workdir", type=Path)
    ap.add_argument("--name", required=True)
    ap.add_argument("--seconds", type=float, default=300.0)
    ap.add_argument("--segment-seconds", type=int, default=60)
    ap.add_argument("--script", type=Path, default=None)
    ap.add_argument("--results", type=Path, default=None)
    ap.add_argument("--recheck", action="store_true", help="check an earlier trial's recording again")
    ap.add_argument("--tools-dir", type=Path,
                    default=ROOT / "third_party" / "ffmpeg-n9.0.2-48-gd4070a14ce-win64-lgpl-9.0" / "bin")
    a = ap.parse_args()
    os.environ["SENTINEL_TEST_TOOLS_DIR"] = str(a.tools_dir)
    for p in (ROOT / "src", ROOT / "tests", ROOT / "tests" / "integration", HERE):
        sys.path.insert(0, str(p))
    from harness import Harness, wait_for  # noqa: PLC0415

    import refcheck  # noqa: PLC0415
    from sentinel import __version__  # noqa: PLC0415
    from sentinel.ledgerchain import verify_ledger  # noqa: PLC0415

    work = a.workdir / a.name
    results = a.results or work
    sent = work / "sent.jsonl"
    if a.recheck:
        found = sorted((work / "site").rglob("sentinel.db")) if work.is_dir() else []
        if not found or not sent.is_file() or not (work / "site" / "spool").is_dir():
            raise SystemExit(f"{work} does not hold an earlier trial's recording")
        con = sqlite3.connect(f"file:{found[0].as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row

        def q(sql: str) -> list[dict]:
            return [dict(r) for r in con.execute(sql)]

        old = results / f"{a.name}.json"
        before = json.loads(old.read_text("utf-8")) if old.is_file() else {}
        trial = dict(before.get("trial") or {"kind": "development trial on one computer (loopback); not the real "
                                                     "camera, not a real network"})
        trial["checked_again_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        trial["first_report_made_utc"] = before.get("made_utc")
        trial["note"] = ("a second check of the same recording with a later refcheck.py; nothing was recorded "
                         "again. The first report is in this file's history.")
        return finish(a, sent, found[0], work / "site" / "spool", q, results, trial, refcheck, verify_ledger)
    if work.exists():
        raise SystemExit(f"{work} exists already; give a new name or remove it")
    work.mkdir(parents=True)
    results.mkdir(parents=True, exist_ok=True)
    port = free_port()
    argv = [sys.executable, str(HERE / "refcam.py"), str(a.dataset), "--log", str(sent), "--port", str(port)]
    if a.script:
        argv += ["--script", str(a.script)]
    cam = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def listening() -> bool:
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return True
        except OSError:
            return False

    try:
        wait_for(listening, 60, what="the reference camera to listen")
        site = work / "site"
        site.mkdir()
        h = Harness(site, f"rtsp://127.0.0.1:{port}/stream0", camera={"include_audio": True, "input_format": None},
                    recording={"segment_seconds": a.segment_seconds}).start()
        t0 = time.monotonic()
        try:
            while time.monotonic() - t0 < a.seconds:
                time.sleep(1.0)
                if cam.poll() is not None:
                    raise SystemExit("the reference camera stopped by itself")
        finally:
            h.stop(timeout=300)
        time.sleep(1.0)
    finally:
        try:
            assert cam.stdin is not None
            cam.stdin.write("quit\n")
            cam.stdin.flush()
            cam.wait(20)
        except (OSError, subprocess.TimeoutExpired):
            cam.kill()
    trial = {
        "kind": "development trial on one computer (loopback); not the real camera, not a real network",
        "sentinel_version": __version__, "recorder": "service from the source tree, test harness",
        "ffmpeg_dir": a.tools_dir.name if a.tools_dir.name != "bin" else a.tools_dir.parent.name,
        "seconds": a.seconds, "segment_seconds": a.segment_seconds,
        "fault_script": a.script.read_text("utf-8").splitlines() if a.script else [],
    }
    return finish(a, sent, h.cfg.data_path / "sentinel.db", h.cfg.spool_path, h.q, results, trial, refcheck,
                  verify_ledger)


def finish(a, sent, db, spool, q, results, trial, refcheck, verify_ledger) -> int:  # noqa: ANN001
    """Sentinel's own check of the recording log (REF-L1), the comparison, and the report."""
    rep = verify_ledger(db, spool_path=spool, check_files=True)
    files = len(q("SELECT 1 FROM segments")) + len(q("SELECT 1 FROM audio_files"))
    own = {"id": "REF-L1", "criterion": "Sentinel's own check of the recording log: INTACT, every file checked",
           "pass": bool(rep.ok and rep.files_checked == files),
           "measured": {"ok": rep.ok, "files_checked": rep.files_checked, "files_in_the_log": files}}
    code = refcheck.main([str(a.dataset), "--log", str(sent), "--ledger", str(db), "--recordings",
                          str(spool), "--out", str(results), "--name", a.name])
    out = results / f"{a.name}.json"
    report = json.loads(out.read_text("utf-8"))
    report["criteria"].append(own)
    trial.update(
        events=q("SELECT ts_utc, severity, code, message FROM events ORDER BY event_id")[:400],
        segment_states=[r["state"] for r in q("SELECT state FROM segments ORDER BY rowid")],
        sound_file_states=[r["state"] for r in q("SELECT state FROM audio_files ORDER BY rowid")],
        # What the recording log states for each file, for the reader of the report (times, warnings).
        video_files_in_the_log=q("SELECT rel_path, stream_start_s, stream_end_s, start_utc, end_utc, duration_s, "
                                 "warnings FROM segments ORDER BY rowid"),
        sound_files_in_the_log=q("SELECT rel_path, stream_start_s, stream_end_s, start_utc, end_utc, duration_s, "
                                 "warnings FROM audio_files ORDER BY rowid"))
    report["trial"] = trial
    out.write_text(json.dumps(report, indent=1, default=str), "utf-8")
    if not (results / f"{a.name}.sent.jsonl").is_file() or not a.recheck:
        shutil.copyfile(sent, results / f"{a.name}.sent.jsonl")
    line = f"{'PASS' if own['pass'] else 'FAIL'}  REF-L1  {own['criterion']}\n      {json.dumps(own['measured'])}\n"
    with (results / f"{a.name}.txt").open("a", encoding="utf-8") as f:
        f.write(line)
    print(line)
    ok = code == 0 and own["pass"]
    print(f"TRIAL {a.name}: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
