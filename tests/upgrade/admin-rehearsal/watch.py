"""Administrator rehearsal: runs check_state.py by itself after each update step (no administrator rights).

    python tests/upgrade/admin-rehearsal/watch.py <folder for the results> [steps to wait for, default 3] [hours, default 3]

Every update, going back or install ends by writing ``C:\\Program Files\\Sentinel.updates\\last_update.json``.
This waits for that file to change, gives the recorder a minute, runs ``check_state.py`` with what the step
should have left, and keeps the output as ``step-<n>-<outcome>-<version>.txt``. It ends after the steps asked
for, at once when a step did not end as it should (so that it is noticed), or after the hours given.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("SENTINEL_REHEARSAL_ROOT") or os.environ["ProgramFiles"])
RESULT = ROOT / "Sentinel.updates" / "last_update.json"
GOOD = {("update", "updated"), ("rollback", "rolled_back"), ("install", "installed")}


def read() -> dict:
    try:
        doc = json.loads(RESULT.read_text("utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def main() -> int:
    out = Path(sys.argv[1]).resolve()
    steps = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    hours = float(sys.argv[3]) if len(sys.argv) > 3 else 3.0
    out.mkdir(parents=True, exist_ok=True)
    seen = read().get("finished_utc")
    end = time.monotonic() + hours * 3600
    n = 0
    print(f"watching {RESULT}", flush=True)
    while time.monotonic() < end and n < steps:
        time.sleep(3)
        doc = read()
        if not doc.get("finished_utc") or doc.get("finished_utc") == seen:
            continue
        seen = doc["finished_utc"]
        n += 1
        action, outcome = str(doc.get("action")), str(doc.get("outcome"))
        good = (action, outcome) in GOOD
        installed = str(doc.get("version") or "")
        print(f"\nSTEP {n}: {action} ended as '{outcome}' at {seen}: {doc.get('message')}", flush=True)
        time.sleep(50)                                   # the recorder restarts and begins a file
        args = [sys.executable, str(HERE / "check_state.py")]
        if good:
            other = doc.get("from_version") if doc.get("to_version") == installed else doc.get("to_version")
            args += [installed, "--previous", str(other), "--outcome", outcome, "--wait", "150"]
        else:
            # not what was asked for: say what is installed now and whether it records
            try:
                st = subprocess.run([str(ROOT / "Sentinel" / "Sentinel.exe"), "update", "status"],
                                    capture_output=True, text=True, timeout=120).stdout
            except OSError:
                st = ""
            now = next((ln.split()[-1] for ln in st.splitlines() if ln.startswith("Installed:")), "unknown")
            args += [now]
        r = subprocess.run(args, capture_output=True, text=True, timeout=1200, encoding="utf-8", errors="replace")
        name = f"step-{n}-{outcome}-{installed or 'unknown'}.txt"
        (out / name).write_text(f"{action} -> {outcome}: {doc.get('message')}\n\n{r.stdout}{r.stderr}", "utf-8")
        last = [ln for ln in r.stdout.splitlines() if ln.strip()][-1:] or ["(no output)"]
        print(f"        {last[0]}   -> {name}", flush=True)
        for ln in r.stdout.splitlines():
            if ln.startswith(("FAIL", "  failed:")):
                print(f"        {ln}"[:300], flush=True)
        if not good:
            print("        this step did NOT end as asked; stopping the watch", flush=True)
            return 1
    print(f"\n{n} of {steps} steps seen.", flush=True)
    return 0 if n >= steps else 2


if __name__ == "__main__":
    sys.exit(main())
