"""Administrator rehearsal, preparation (no administrator rights): a test site where the laptop's is.

    python tests/upgrade/admin-rehearsal/prepare_site.py <old program folder>

The laptop keeps its settings, recordings and recording log in ``%ProgramData%\\Sentinel``, made by the old
version's own first-run setup. This makes the same here:

1. sets this computer's own ``%ProgramData%\\Sentinel`` aside as ``Sentinel.aside-for-rehearsal`` (a rename;
   ``9-RESTORE.cmd`` renames it back),
2. lets the OLD program's ``setup`` make a new one (its folders and their permissions are the old version's),
   for the test camera ``rtsp://127.0.0.1:18554/stream`` (``cameras.py`` must be running),
3. shortens the recording files to 30 seconds, so that there are finished files to look at,
4. records three files with the old program and stops it properly.

Nothing here needs or uses administrator rights. It refuses when a Sentinel program is running, when a
rehearsal site is there already, or when something was set aside before and not put back.
"""
from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

MARKER = "REHEARSAL-SITE.txt"
ASIDE = "Sentinel.aside-for-rehearsal"
CAMERA_PORT = 18554
SEGMENT_S = 30


def say(text: str) -> None:
    print(text, flush=True)


def sentinel_running() -> list[str]:
    r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=60)
    return [ln.split(",")[0].strip('"') for ln in r.stdout.splitlines()
            if ln.lower().startswith(('"sentinel.exe"', '"sentinelservice'))]


def camera_answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            return True
    except OSError:
        return False


def sealed(db: Path) -> int:
    if not db.exists():
        return 0
    try:
        c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            return c.execute("SELECT COUNT(*) FROM segments WHERE state IN ('FINALIZED','INTERRUPTED','CORRUPT')"
                             ).fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error:
        return 0


def main() -> int:
    old = Path(sys.argv[1]).resolve() / "Sentinel.exe"
    site = Path(os.environ["ProgramData"]) / "Sentinel"
    aside = site.with_name(ASIDE)
    if not old.is_file():
        say(f"No Sentinel.exe in {old.parent}")
        return 2
    running = sentinel_running()
    if running:
        say(f"A Sentinel program is running ({', '.join(sorted(set(running)))}). Stop it first; nothing was changed.")
        return 2
    if (site / MARKER).exists():
        say(f"{site} is a rehearsal site already. Run 9-RESTORE.cmd first; nothing was changed.")
        return 2
    if aside.exists():
        say(f"{aside} exists: something was set aside before and not put back. Nothing was changed.")
        return 2
    if not camera_answers(CAMERA_PORT):
        say(f"The test camera does not answer on 127.0.0.1:{CAMERA_PORT}. Start cameras.py first; nothing was changed.")
        return 2

    version = subprocess.run([str(old), "about"], capture_output=True, text=True, timeout=120).stdout.splitlines()[0]
    say(f"Old program: {version.strip()}  ({old.parent})")
    if site.exists():
        site.rename(aside)
        say(f"Set aside: {site}  ->  {aside.name}")
    else:
        say(f"{site} did not exist; nothing to set aside.")

    # The old version's own first-run setup, with the answers a technician would type: camera address, stream
    # path, port, no camera account, label, time zone, the default folder.
    answers = f"127.0.0.1\nstream\n{CAMERA_PORT}\n\nRehearsal camera\nAmerica/New_York\n\n"
    r = subprocess.run([str(old), "setup"], input=answers, capture_output=True, text=True, timeout=300,
                       encoding="utf-8", errors="replace")
    cfg = site / "config" / "sentinel.toml"
    if r.returncode != 0 or not cfg.is_file():
        say(f"The old program's setup did not finish (exit {r.returncode}):\n{(r.stdout or '')[-1500:]}\n{r.stderr or ''}")
        if aside.exists() and not site.exists():
            aside.rename(site)
            say("This computer's own folder was put back.")
        elif aside.exists():
            say(f"NOTE: {site} was partly made. Look at it, remove it, and rename {aside.name} back to Sentinel.")
        return 1
    (site / MARKER).write_text(
        "This folder was made for the rehearsal of the Sentinel update as administrator.\n"
        f"It holds recordings of a test camera only. This computer's own folder is beside it as {ASIDE}.\n"
        "tests/upgrade/admin-rehearsal/9-RESTORE.cmd puts everything back.\n", "utf-8")
    say(f"Made by the old program's setup: {cfg}")

    text = cfg.read_text("utf-8")
    if "[recording]\n" not in text or "segment_seconds" in text:
        say("The settings file is not as expected ([recording] section); recording files keep their length.")
    else:
        cfg.write_text(text.replace("[recording]\n", f"[recording]\nsegment_seconds = {SEGMENT_S}\n", 1), "utf-8")
        say(f"Recording files shortened to {SEGMENT_S} seconds (the laptop's are one hour).")
    r = subprocess.run([str(old), "check-config"], capture_output=True, text=True, timeout=120, encoding="utf-8",
                       errors="replace")
    say(f"check-config (old program): exit {r.returncode}: {(r.stdout or r.stderr).strip().splitlines()[-1]}")
    if r.returncode != 0:
        say((r.stdout or "") + (r.stderr or ""))
        return 1

    db = site / "data" / "sentinel.db"
    say("Recording three files with the old program...")
    rec = subprocess.Popen([str(old), "recorder", "run"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 240
    while time.monotonic() < end and sealed(db) < 3 and rec.poll() is None:
        time.sleep(1)
    n = sealed(db)
    r = subprocess.run([str(old), "stop", "--timeout", "120"], capture_output=True, text=True, timeout=180)
    try:
        rec.wait(60)
    except subprocess.TimeoutExpired:
        rec.terminate()
    say(f"Recorded and sealed: {sealed(db)} files (recorder ended with {rec.returncode}).")
    if n < 3 or rec.returncode != 0:
        say("The old program did not record as expected; look at " + str(site / "logs"))
        return 1
    r = subprocess.run([str(old), "ledger", "verify", "--check-files"], capture_output=True, text=True, timeout=300,
                       encoding="utf-8", errors="replace")
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    verdict = next((ln.strip() for ln in lines if "INTACT" in ln or "ALTERED" in ln), lines[0] if lines else "")
    say(f"Recording log check (old program): exit {r.returncode}: {verdict}")
    say("\nREADY: the test site is prepared." if r.returncode == 0 else "\nNOT READY: the log did not check.")
    return 0 if r.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
