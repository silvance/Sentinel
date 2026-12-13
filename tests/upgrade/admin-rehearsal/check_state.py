"""Administrator rehearsal: what is installed now, and did the last step do what it should? (reads only)

    python tests/upgrade/admin-rehearsal/check_state.py <installed version expected> [options]
        --previous VERSION     the version expected to be kept as "Sentinel.previous" ("none": no such folder)
        --outcome WORD         what the last update should have recorded: updated | rolled_back | installed
        --wait SECONDS         how long to wait for a recording file sealed after that step (default 120)

Run without administrator rights after each step of STEPS.txt. It looks at the program folders in
C:\\Program Files, at what the update wrote (update.log, last_update.json), at the running programs, at the
recorder's status and at the recording log, and has the installed program check its own files and the log.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(os.environ.get("SENTINEL_REHEARSAL_ROOT") or os.environ["ProgramFiles"])
APP = ROOT / "Sentinel"
EXE = APP / "Sentinel.exe"
WORK = ROOT / "Sentinel.updates"
SITE = Path(os.environ["ProgramData"]) / "Sentinel"
DB = SITE / "data" / "sentinel.db"
results: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}"[:500], flush=True)
    return bool(ok)


def info(text: str) -> None:
    print(f"      {text}", flush=True)


def scrub(text: str) -> str:
    """No account names or numbers in what is kept of this output."""
    text = re.sub(r"S-1-5-21-[\d-]+", "<account>", text)
    user = os.environ.get("USERNAME")
    return re.sub(re.escape(user), "<user>", text, flags=re.IGNORECASE) if user else text


def run(*args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run([str(EXE), *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                          errors="replace")


def ps(command: str) -> str:
    # (without PSModulePath: started from PowerShell 7, Windows PowerShell would look for its modules in the wrong place)
    env = {k: v for k, v in os.environ.items() if k.lower() != "psmodulepath"}
    r = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, timeout=120,
                       env=env)
    return (r.stdout or "").strip()


def q(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    for _ in range(40):
        try:
            c = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=5)
            c.row_factory = sqlite3.Row
            try:
                return c.execute(sql, args).fetchall()
            finally:
                c.close()
        except sqlite3.OperationalError:
            time.sleep(0.25)
    raise RuntimeError(f"could not read the recording log: {sql}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("version")
    ap.add_argument("--previous")
    ap.add_argument("--outcome", choices=("updated", "rolled_back", "installed"))
    ap.add_argument("--wait", type=float, default=120.0)
    a = ap.parse_args()
    os.environ["RROOT"] = str(ROOT)             # read by the PowerShell lines below
    print(f"Checked {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')} UTC. Program folder: {APP}\n", flush=True)

    # ------------------------------------------------------------------ the program folders
    print("== The program folders", flush=True)
    if not check("Sentinel.exe is in the program folder", EXE.is_file()):
        return 1
    st = run("update", "status").stdout
    for ln in st.strip().splitlines():
        info(ln)
    check(f"installed version is {a.version}", f"Installed: Sentinel {a.version}\n" in st + "\n")
    if a.previous:
        kept = re.search(r"Previous version kept: (\S+)", st)
        check(f"version kept beside it is {a.previous}", bool(kept) and kept.group(1) == a.previous,
              kept.group(1) if kept else "")
    v = run("about", "--verify").stdout
    check("every installed file matches its build manifest", "installed files match the build manifest" in v,
          next((ln.strip() for ln in v.splitlines() if "manifest" in ln), v.strip()[-150:]))
    beside = sorted(p.name for p in ROOT.glob("Sentinel.*"))
    info(f"beside the program folder: {', '.join(beside) or 'nothing'}")
    left = [n for n in beside if re.match(r"Sentinel\.(update-|swap-hold|previous-old|failed-)", n)]
    check("no half-finished update folders are left", not left, ", ".join(left))
    check("no update is marked as still going on (pending.json)", not (WORK / "pending.json").exists())

    # ------------------------------------------------------------------ what the update wrote
    finished = None
    if a.outcome:
        print("\n== What the update recorded", flush=True)
        try:
            res = json.loads((WORK / "last_update.json").read_text("utf-8-sig"))
        except (OSError, ValueError) as exc:
            res = {}
            check("last_update.json can be read", False, str(exc))
        if res:
            check(f"the last update ended as '{a.outcome}' with Sentinel {a.version}",
                  res.get("outcome") == a.outcome and res.get("version") == a.version,
                  f"{res.get('outcome')}, version {res.get('version')}: {res.get('message')}")
            info(f"from {res.get('from_version')} to {res.get('to_version')}, finished {res.get('finished_utc')}")
            try:
                finished = datetime.fromisoformat(str(res.get("finished_utc")).replace("Z", "+00:00"))
            except ValueError:
                pass
        try:
            log = (WORK / "update.log").read_text("utf-8-sig", errors="replace").strip().splitlines()
            info(f"update.log, last {min(len(log), 14)} of {len(log)} lines:")
            for ln in log[-14:]:
                info("  " + scrub(ln))
        except OSError as exc:
            info(f"update.log cannot be read: {exc}")
        acl = ps("foreach ($n in 'Sentinel','Sentinel.previous','Sentinel.updates') { $p = Join-Path $env:RROOT $n; "
                 "if (Test-Path -LiteralPath $p) { $a = Get-Acl -LiteralPath $p; $n + ': owner ' + $a.Owner + '; ' + "
                 "(($a.Access | ForEach-Object { $_.IdentityReference.Value + ' ' + $_.FileSystemRights + "
                 "$(if ($_.IsInherited) { ' (inherited)' } else { '' }) }) -join ' | ') } }")
        info("who may do what with the folders:")
        for ln in acl.splitlines():
            info("  " + scrub(ln))

    # ------------------------------------------------------------------ what is running
    print("\n== What is running", flush=True)
    procs = ps("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
               "$_.ExecutablePath.StartsWith($env:RROOT + '\\Sentinel', [StringComparison]::OrdinalIgnoreCase) } | "
               "ForEach-Object { $_.Name + ' | ' + $_.ExecutablePath + ' | ' + $_.CommandLine }")
    lines = [ln for ln in procs.splitlines() if ln.strip()]
    for ln in lines:
        name, path, cmd = (ln.split(" | ", 2) + ["", ""])[:3]
        info(scrub(f"{name}: {path.replace(str(ROOT), '<programs>')}   [{cmd.replace(str(ROOT), '<programs>')[:150]}]"))
    in_app = [ln for ln in lines if f" | {APP}\\".lower() in ln.lower()]
    # A program started as administrator (the update starts the recorder that way) does not show its folder or
    # command line to an account without administrator rights: only that it runs.
    hidden = ps("Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'Sentinel.exe','ffmpeg.exe' -and "
                "-not $_.ExecutablePath } | ForEach-Object { $_.Name }").split()
    if hidden:
        info(f"running as administrator (folder and command line cannot be read from here): "
             f"{hidden.count('Sentinel.exe')} Sentinel.exe, {hidden.count('ffmpeg.exe')} ffmpeg.exe")
        check("Sentinel and FFmpeg programs are running", "Sentinel.exe" in hidden and "ffmpeg.exe" in hidden)
    else:
        check("the recorder runs from the program folder", any(re.search(r"\brecorder\s+run\b", ln) for ln in in_app))
        check("FFmpeg runs from the program folder", any(ln.lower().startswith("ffmpeg.exe") for ln in in_app))
        check("the archive copier runs from the program folder",
              any(re.search(r"\barchive\s+run\b", ln) for ln in in_app))
    check("nothing runs from a folder beside the program folder",
          not [ln for ln in lines if ln not in in_app], f"{len(lines) - len(in_app)} such program(s)")

    # ------------------------------------------------------------------ the recorder and the log
    print("\n== The recorder and the recording log", flush=True)
    try:
        doc = json.loads((SITE / "status" / "status.json").read_text("utf-8"))
    except (OSError, ValueError):
        doc = {}
    age = time.time() - float(doc.get("heartbeat_epoch", 0))
    svc = doc.get("service") or {}
    check("the recorder's status is fresh and says it is recording", age < 30 and doc.get("overall") in (
        "RECORDING", "OK", "HEALTHY"), f"overall {doc.get('overall')}, {age:.0f} s old, camera {doc.get('camera_link')}, "
        f"version {svc.get('version')}, alerts {[x.get('code') for x in doc.get('alerts') or []]}")
    if svc.get("version"):
        check(f"the running recorder is version {a.version}", svc.get("version") == a.version, str(svc.get("version")))
    check("the archive copier is running (Status shows no alert A-007)",
          bool(doc) and "A-007" not in [x.get("code") for x in doc.get("alerts") or []],
          str((doc.get("archive") or {}).get("message", ""))[:120])
    soft = q("SELECT event_id, ts_utc, code, message FROM events WHERE category='software' ORDER BY event_id")
    info(f"software entries in the recording log: {len(soft)}")
    for r in soft:
        info(f"  {r['ts_utc'][:19]}  {r['code']}: {scrub(r['message'])[:170]}")
    if a.outcome:
        want = {"updated": "software_updated", "rolled_back": "software_rolled_back", "installed": "software_installed"}
        ends = [r["code"] for r in soft if r["code"] in (*want.values(), "software_update_failed")]
        check(f"the last update result in the log is {want[a.outcome]}", bool(ends) and ends[-1] == want[a.outcome],
              ends[-1] if ends else "none")
    if finished is not None:
        since = finished.strftime("%Y-%m-%dT%H:%M:%S")
        end = time.monotonic() + a.wait
        n = 0
        while True:
            n = len(q("SELECT 1 FROM segments WHERE state='FINALIZED' AND start_utc > ?", (since,)))
            if n or time.monotonic() > end:
                break
            time.sleep(3)
        check("a recording file begun after that step is finished and sealed", n > 0, f"{n} since {since} UTC")
    states = {r["state"]: r["n"] for r in q("SELECT state, COUNT(*) n FROM segments GROUP BY state")}
    info(f"recording files by state: {states}")
    r = run("ledger", "verify", "--check-files")
    out = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    verdict = next((ln.strip() for ln in out if re.search(r"INTACT|ALTERED|CONSISTENT|RESULT", ln)), out[0] if out else "")
    check("the installed program finds the recording log and every file intact", r.returncode == 0,
          f"exit {r.returncode}: {verdict}")
    if r.returncode != 0:
        for ln in out[:14]:
            info(scrub(ln))

    bad = [n for n, ok in results if not ok]
    print(f"\nSTATE CHECK (Sentinel {a.version}{', after: ' + a.outcome if a.outcome else ''}): "
          f"{'PASS' if not bad else 'FAIL'} ({len(results) - len(bad)} of {len(results)})", flush=True)
    for n in bad:
        print(f"  failed: {n}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
