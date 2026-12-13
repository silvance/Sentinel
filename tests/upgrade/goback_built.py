"""Going back to the old version after an update, with the BUILT programs (2026-12-13, before the 0.3.36 go-live).

    python tests/upgrade/goback_built.py <old program folder> <new program folder> <empty site folder>

The go-live sheet says: after the update, and before sound is switched on, "Go back to the previous version" is
still possible. This plays that through at the level of the recordings and the recording log:

1. The OLD program records a camera without sound in use.
2. The NEW program records on the same settings file, recordings and log, still without sound (as between the
   update and the moment sound is switched on).
3. The OLD program comes back: it must accept the settings, find its log and files intact, record again, and
   leave a log that both programs still find intact.

NOT covered: the swap of the program folders itself (``update rollback`` needs an administrator); that is the
administrator rehearsal (tests/upgrade/admin-rehearsal). It does not run under pytest.
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
for p in ("src", "tests", "tests/unit", "tests/integration"):
    sys.path.insert(0, str(REPO / p))

from sentinel.sim.rtsp_camera import RtspG711Camera  # noqa: E402

old_dir, new_dir, site = (Path(a).resolve() for a in sys.argv[1:4])
OLD, NEW = old_dir / "Sentinel.exe", new_dir / "Sentinel.exe"
FFMPEG = new_dir / "ffmpeg" / "ffmpeg.exe"
cfg_path = site / "config" / "sentinel.toml"
db = site / "data" / "sentinel.db"
results: list[tuple[str, bool]] = []
procs: list[subprocess.Popen] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}"[:400], flush=True)


def run(exe: Path, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                          errors="replace")


def q(sql: str) -> list[tuple]:
    for _ in range(40):
        try:
            c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
            try:
                return c.execute(sql).fetchall()
            finally:
                c.close()
        except sqlite3.OperationalError:
            time.sleep(0.25)
    raise RuntimeError(sql)


def sealed() -> int:
    return len(q("SELECT 1 FROM segments WHERE state IN ('FINALIZED','INTERRUPTED','CORRUPT')")) if db.exists() else 0


def record(exe: Path, label: str, more: int) -> None:
    """Record with ``exe`` until ``more`` further files are sealed, then stop it properly."""
    before = sealed()
    (site / "run-logs").mkdir(exist_ok=True)
    out = open(site / "run-logs" / f"{label}.log", "ab")                           # noqa: SIM115
    p = subprocess.Popen([str(exe), "recorder", "run", "--config", str(cfg_path)], stdout=out,
                         stderr=subprocess.STDOUT)
    procs.append(p)
    end = time.monotonic() + 150
    while time.monotonic() < end and sealed() < before + more and p.poll() is None:
        time.sleep(0.5)
    check(f"{label}: recorded and sealed {more} more files", sealed() >= before + more,
          f"{sealed() - before} sealed; recorder {'running' if p.poll() is None else 'ended with ' + str(p.returncode)}")
    r = run(exe, "stop", "--config", str(cfg_path), "--timeout", "90", timeout=150)
    try:
        p.wait(60)
    except subprocess.TimeoutExpired:
        p.terminate()
    check(f"{label}: stopped properly", p.returncode == 0, f"exit {p.returncode}; {(r.stdout or '').strip()[-80:]}")


def verify(exe: Path, label: str) -> None:
    r = run(exe, "ledger", "verify", "--config", str(cfg_path), "--check-files")
    head = next((ln for ln in (r.stdout or "").splitlines() if ln.strip()), "")
    check(f"{label}: the log and every file check as intact (exit 0)", r.returncode == 0, f"exit {r.returncode}: {head}")
    if r.returncode != 0:
        for ln in (r.stdout or "").splitlines()[:12]:
            print(f"      {ln}", flush=True)


def main() -> int:
    if site.exists() and any(site.iterdir()):
        print(f"{site} is not empty")
        return 2
    old_v = run(OLD, "about").stdout.splitlines()[0].strip()
    new_v = run(NEW, "about").stdout.splitlines()[0].strip()
    print(f"OLD: {old_v}\nNEW: {new_v}\n", flush=True)
    with RtspG711Camera(law="mulaw", ffmpeg=str(FFMPEG), seconds_of_sound=60) as cam:
        cfg_path.parent.mkdir(parents=True)
        s = lambda p: '"' + str(p).replace("\\", "\\\\") + '"'                      # noqa: E731
        cfg_path.write_text(
            f'[camera]\nid = "CAM01"\nname = "Rehearsal"\nurl = "{cam.url}"\ntransport = "tcp"\n'
            'include_audio = false\n\n[recording]\ndisplay_timezone = "America/New_York"\nsegment_seconds = 10\n\n'
            f'[storage]\nspool_dir = {s(site / "spool")}\ndata_dir = {s(site / "data")}\n'
            f'log_dir = {s(site / "logs")}\nstatus_dir = {s(site / "status")}\n', "utf-8")
        print("== 1. The old program records", flush=True)
        record(OLD, "old program", 3)
        verify(OLD, "old program, before the update")
        print("\n== 2. The new program records on the same folders, sound still off", flush=True)
        r = run(NEW, "check-config", "--config", str(cfg_path))
        check("new program accepts the settings", r.returncode == 0, (r.stdout or r.stderr).strip()[-120:])
        record(NEW, "new program", 3)
        verify(NEW, "new program")
        tables = sorted(t[0] for t in q("SELECT name FROM sqlite_master WHERE type='table'"))
        print(f"      tables in the log now: {', '.join(tables)}", flush=True)
        print(f"      sound files recorded by the new program: {len(q('SELECT 1 FROM audio_files'))}", flush=True)
        print("\n== 3. Back to the old program", flush=True)
        r = run(OLD, "check-config", "--config", str(cfg_path))
        check("old program accepts the settings again", r.returncode == 0, (r.stdout or r.stderr).strip()[-120:])
        verify(OLD, "old program, on the log the new program wrote to")
        record(OLD, "old program again", 3)
        verify(OLD, "old program, after recording again")
        verify(NEW, "new program, on the log after going back (for a later update)")
    bad = [n for n, ok in results if not ok]
    print(f"\nGOING BACK {new_v} -> {old_v}: {'PASS' if not bad else 'FAIL'} ({len(results) - len(bad)} of {len(results)})")
    for n in bad:
        print(f"  failed: {n}")
    return 0 if not bad else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
    sys.exit(code)
