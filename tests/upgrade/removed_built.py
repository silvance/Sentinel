"""Recordings deleted by hand, then accounted for, with the BUILT programs (2026-12-16, 0.3.38).

    python tests/upgrade/removed_built.py <old program folder> <new program folder> <empty site folder>

What happened on the field laptop in December 2026, played through:

1. The OLD program records (with the camera's own sound kept if that version can, from 0.3.34). Some sealed
   recordings are then deleted from the recording folder.
2. The NEW program records on in the same folders: it must report them as missing, list them, refuse a review
   drive, and refuse the statement without administrator rights.
3. The statement is written while the new program's recorder is running. The alert must end, the log must check,
   and a review drive must be made and name them.
4. A recording deleted AFTER the statement must be reported as before.
5. The OLD program must still accept the log (going back).

**The statement itself is NOT written by the built program here**: ``Sentinel.exe removed-by-hand`` needs an
administrator, and this script runs without. It is written by the same function from this repository's source
(``sentinel.removed.account``). NOT covered either: the window, the Windows services, the real camera.
It does not run under pytest.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
for p in ("src", "tests", "tests/unit", "tests/integration"):
    sys.path.insert(0, str(REPO / p))

from sentinel import removed  # noqa: E402
from sentinel.config import load_config  # noqa: E402
from sentinel.db import Ledger  # noqa: E402
from sentinel.sim.rtsp_camera import RtspG711Camera  # noqa: E402

old_dir, new_dir, site = (Path(a).resolve() for a in sys.argv[1:4])
OLD, NEW = old_dir / "Sentinel.exe", new_dir / "Sentinel.exe"
FFMPEG = new_dir / "ffmpeg" / "ffmpeg.exe"
cfg_path = site / "config" / "sentinel.toml"
db, spool = site / "data" / "sentinel.db", site / "spool"
SEALED = "state IN ('FINALIZED','INTERRUPTED','CORRUPT')"
results: list[tuple[str, bool]] = []
procs: list[subprocess.Popen] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}"[:420], flush=True)
    return bool(ok)


def run(exe: Path, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL)


def q(sql: str) -> list[sqlite3.Row]:
    for _ in range(40):
        try:
            c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
            c.row_factory = sqlite3.Row
            try:
                return c.execute(sql).fetchall()
            finally:
                c.close()
        except sqlite3.OperationalError:
            time.sleep(0.25)
    raise RuntimeError(sql)


def sealed() -> int:
    return len(q(f"SELECT 1 FROM segments WHERE {SEALED}")) if db.exists() else 0


def alerts() -> list[str] | None:
    """The codes the recorder's status shows; None when the status cannot be read just now."""
    try:
        return [str(a.get("code")) for a in json.loads((site / "status" / "status.json").read_text("utf-8"))["alerts"]]
    except (OSError, ValueError, KeyError):
        return None


def wait(pred, seconds: float) -> float | None:  # noqa: ANN001
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        if pred():
            return time.monotonic() - t0
        time.sleep(0.5)
    return None


def start(exe: Path, label: str) -> subprocess.Popen:
    (site / "run-logs").mkdir(exist_ok=True)
    out = open(site / "run-logs" / f"{label}.log", "ab")                           # noqa: SIM115
    p = subprocess.Popen([str(exe), "recorder", "run", "--config", str(cfg_path)], stdout=out,
                         stderr=subprocess.STDOUT)
    procs.append(p)
    return p


def stop(exe: Path, p: subprocess.Popen, label: str) -> None:
    run(exe, "stop", "--config", str(cfg_path), "--timeout", "90", timeout=150)
    try:
        p.wait(60)
    except subprocess.TimeoutExpired:
        p.terminate()
        p.wait(30)
    check(f"{label}: stopped properly", p.returncode == 0, f"exit {p.returncode}")


def verify(exe: Path, label: str, intact: bool) -> str:
    r = run(exe, "ledger", "verify", "--config", str(cfg_path), "--check-files")
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    check(f"{label}: the log check {'passes' if intact else 'reports the missing files'}",
          (r.returncode == 0) is intact, f"exit {r.returncode}: {lines[0] if lines else ''}")
    for ln in lines:
        if "by hand" in ln or "retention" in ln or ((r.returncode == 0) is not intact):
            print(f"      {ln}"[:300], flush=True)
    return "\n".join(lines)


def delete(rows: list[sqlite3.Row]) -> int:
    """Delete the recordings and their sound files from the test's own recording folder."""
    n = 0
    for r in rows:
        files = [r["rel_path"]]
        if q("SELECT 1 FROM sqlite_master WHERE name='audio_files'"):
            files += [a["rel_path"] for a in q(f"SELECT rel_path FROM audio_files WHERE segment_id='{r['segment_id']}'")]
        for f in files:
            (spool / f).chmod(0o600)            # sealed files are read-only; File Explorer deletes them all the same
            (spool / f).unlink()
            n += 1
    return n


def export(name: str) -> tuple[subprocess.CompletedProcess, Path]:
    target = site / name
    target.mkdir()
    return run(NEW, "export", "run", "--config", str(cfg_path), "--target", str(target), "--operator-id", "rehearsal",
               "--allow-same-volume", timeout=900), target


def main() -> int:
    if site.exists() and any(site.iterdir()):
        print(f"{site} is not empty")
        return 2
    old_v, new_v = (run(e, "about").stdout.splitlines()[0].strip() for e in (OLD, NEW))
    own_sound = tuple(int(x) for x in old_v.split()[1].split(".")) >= (0, 3, 34)
    print(f"OLD: {old_v} ({'sound on, own sound kept' if own_sound else 'sound off'})\nNEW: {new_v}\n", flush=True)
    with RtspG711Camera(law="l16", ffmpeg=str(FFMPEG), seconds_of_sound=1200) as cam:
        cfg_path.parent.mkdir(parents=True)
        s = lambda p: json.dumps(str(p))                                            # noqa: E731
        cfg_path.write_text(
            f'[camera]\nid = "CAM01"\nname = "Rehearsal"\nurl = "{cam.url}"\ntransport = "tcp"\n'
            f'include_audio = {"true" if own_sound else "false"}\n\n'
            '[recording]\ndisplay_timezone = "America/New_York"\nsegment_seconds = 10\n\n'
            f'[storage]\nspool_dir = {s(spool)}\ndata_dir = {s(site / "data")}\n'
            f'log_dir = {s(site / "logs")}\nstatus_dir = {s(site / "status")}\n', "utf-8")

        print("== 1. The old program records; recordings are then deleted by hand", flush=True)
        p = start(OLD, "old")
        check("old program sealed 6 files", wait(lambda: sealed() >= 6, 180) is not None, f"{sealed()} sealed")
        stop(OLD, p, "old program")
        verify(OLD, "old program, before the deletion", True)
        first = q(f"SELECT segment_id, rel_path FROM segments WHERE {SEALED} ORDER BY start_utc LIMIT 4")
        print(f"      deleted {delete(first)} files of {len(first)} recordings", flush=True)
        verify(OLD, "old program, after the deletion", False)

        print("\n== 2. The new program on the same folders", flush=True)
        p = start(NEW, "new")
        t = wait(lambda: "V-001" in (alerts() or []), 240)
        check("new program reports them (V-001)", t is not None, f"after {t:.0f} s" if t else f"alerts {alerts()}")
        verify(NEW, "new program, before the statement", False)
        r = run(NEW, "removed-by-hand", "--list", "--config", str(cfg_path))
        check("the list names 4 recordings", r.returncode == 0 and "4 recordings" in r.stdout,
              " | ".join(r.stdout.strip().splitlines()[:3]))
        found = json.loads(run(NEW, "removed-by-hand", "--json", "--config", str(cfg_path)).stdout.splitlines()[-1])
        check("the list for the window is the same", found["files"] == 4, f"{found['files']} files")
        r = run(NEW, "removed-by-hand", "--config", str(cfg_path), "--who", "Rehearsal", "--reason", "x",
                "--confirm", "REMOVED")
        check("the statement is refused without administrator rights",
              r.returncode != 0 and "administrator" in r.stdout and not q("SELECT 1 FROM retention_deletions"),
              f"exit {r.returncode}: {r.stdout.strip()[:120]}")
        r, _ = export("review-before")
        check("a review drive is refused before the statement", r.returncode != 0,
              f"exit {r.returncode}: {((r.stdout or r.stderr).strip().splitlines() or [''])[-1][:160]}")

        print("\n== 3. The statement, while the recorder is running (written from the source, see above)", flush=True)
        cfg = load_config(cfg_path)
        led = Ledger(db)
        try:
            res = removed.account(led, cfg, who="Rehearsal", reason="recorded by mistake during a leave",
                                  expect=found["fingerprint"])
        finally:
            led.close()
        check("4 recordings were stated; the source and the built program see the same list",
              len(res.segment_ids) == 4 and not res.skipped)
        t = wait(lambda: (a := alerts()) is not None and "V-001" not in a, 240)
        check("the alert ends while the recorder goes on", t is not None, f"after {t:.0f} s" if t else str(alerts()))
        time.sleep(75)                          # longer than it took to be found the first time
        check("... and does not come back", (a := alerts()) is not None and "V-001" not in a, f"alerts {a}")
        n = sealed()
        check("recording goes on", wait(lambda: sealed() >= n + 2, 90) is not None, f"{sealed()} sealed")
        text = verify(NEW, "new program, after the statement", True)
        check("the log check counts them as removed by hand", "by hand" in text)
        r = run(NEW, "removed-by-hand", "--list", "--config", str(cfg_path))
        check("nothing is listed any more", "No recording is missing" in r.stdout, r.stdout.strip()[:120])
        r, target = export("review-after")
        made = list(target.glob("Manifests/*/Export_Manifest.json"))
        check("a review drive is made again", r.returncode == 0 and bool(made),
              ((r.stdout or r.stderr).strip().splitlines() or [""])[-1][:160])
        if made:
            check("the review drive names them", "removed_by_hand" in made[0].read_text("utf-8"))
        v = subprocess.run([sys.executable, "-I", str(new_dir / "tools" / "sentinel_verify.py"), "ledger", str(db)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        # no archive drive in this trial, so nothing outside the log confirms it: 2 is the best it can say
        check("the independent verifier finds nothing wrong with the log", v.returncode in (0, 2),
              f"exit {v.returncode}: " + " | ".join(ln for ln in v.stdout.splitlines() if ln.strip())[:260])

        print("\n== 4. One more recording goes missing afterwards", flush=True)
        stop(NEW, p, "new program")
        later = q(f"SELECT segment_id, rel_path FROM segments WHERE {SEALED} AND local_deleted_utc IS NULL "
                  "ORDER BY start_utc LIMIT 1")
        kept = {f: (spool / f).read_bytes() for f in [later[0]["rel_path"], *(
            [a["rel_path"] for a in q(f"SELECT rel_path FROM audio_files WHERE segment_id='{later[0]['segment_id']}'")])]}
        delete(later)
        verify(NEW, "new program, a later deletion", False)
        for f, data in kept.items():
            (spool / f).write_bytes(data)
        verify(NEW, "new program, with that file put back", True)

        print("\n== 5. Going back", flush=True)
        verify(OLD, "old program, on the log with the statement", True)
        p = start(OLD, "old-again")
        n = sealed()
        check("old program records on", wait(lambda: sealed() >= n + 2, 120) is not None, f"{sealed()} sealed")
        stop(OLD, p, "old program again")
        verify(NEW, "new program, after going back and recording", True)
    bad = [n for n, ok in results if not ok]
    print(f"\nREMOVED BY HAND {old_v} -> {new_v}: {'PASS' if not bad else 'FAIL'} "
          f"({len(results) - len(bad)} of {len(results)})")
    for n in bad:
        print(f"  failed: {n}")
    return 0 if not bad else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        for proc in procs:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
    sys.exit(code)
