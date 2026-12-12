"""TC-PROV: provenance (claim CL-10) - which software made the evidence, and can that be established independently.

    PYTHONPATH="src;tests;tests/unit;tests/integration" python validation/tests/integrity/tc_prov.py <work folder>

Uses <work>/site (make_site.py: the 0.3.33 code recorded with the BUNDLED FFmpeg/FFprobe of the 0.3.32 build in
dist/Sentinel/ffmpeg) and a COPY of the built program folder dist/Sentinel (0.3.32 build; the original is never
changed). CL-10 (validation/03_FORENSIC_CLAIMS.md): "Each run records the Sentinel version, the FFmpeg version and
the host. Each start records the SHA-256 of the FFmpeg and FFprobe used (event self_test). The build manifest lists
the SHA-256 of every program file (about --verify). ... Expected: the logged FFmpeg SHA-256 equals the SHA-256 of the
binary that ran; a bundled binary that differs from the manifest stops the recorder. Accept: the logged hashes equal
hashes computed independently (Get-FileHash) of the binaries used."

EXPECTED (written before the run):
TC-PROV-01  Every self_test event's tools.ffmpeg / tools.ffprobe sha256 equals Get-FileHash AND certutil of the
            binary the recorder was configured with; its path is that binary; every run's command_redacted starts
            with that same FFmpeg path.
TC-PROV-02  Every run row: app_version = "0.3.33" (the code that ran); ffmpeg_version = the first line of
            `<bundled ffmpeg> -version`; host = this PC's name (compared here, never written to results).
TC-PROV-03  `Sentinel.exe about --verify` in an unchanged copy of dist/Sentinel: exit 0, "installed files match the
            build manifest", and it names itself "Sentinel 0.3.32" (the build is 0.3.32, not 0.3.33).
TC-PROV-04  One byte changed in a listed text file (licences/Sentinel-LICENSE.txt): exit 4, the file named "changed".
TC-PROV-05  One byte appended to ffmpeg/ffmpeg.exe: exit 4, named "changed"; and the 0.3.33 start-up check
            (selftest.startup_check, pointed at this folder) reports a problem that stops the recorder.
TC-PROV-06  A listed file deleted (licences/SOURCE-OFFER.txt): exit 4, named "missing".
TC-PROV-07  A file ADDED to _internal/ (not in the manifest): verify_manifest's docstring says it reports "Files whose
            SHA-256 differs from the build manifest"; an added file is expected NOT to be reported (limit).
TC-PROV-08  A listed file changed AND BUILD-MANIFEST.json rewritten with its new SHA-256: expected NOT detected by
            about --verify (the manifest is not self-protecting; the signed update file is not tested here).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import DIST, RESULTS, certutil_sha256, env_record, get_filehash_many, write_json  # noqa: E402

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def about_verify(folder: Path) -> dict[str, Any]:
    cp = subprocess.run([str(folder / "Sentinel.exe"), "about", "--verify"], capture_output=True, timeout=300,
                        creationflags=NO_WINDOW, cwd=str(folder))
    out = cp.stdout.decode("utf-8", "replace")
    lines = out.splitlines()
    return {"exit": cp.returncode, "first_line": lines[0] if lines else "",
            "verify_lines": [ln for ln in lines if "manifest" in ln.lower() or ln.startswith("  ")
                             and (":" in ln and ("changed" in ln or "missing" in ln))][-10:],
            "stderr": cp.stderr.decode("utf-8", "replace")[-300:]}


def run(work: Path) -> int:
    site = work / "site"
    info = json.loads((site / "site.json").read_text("utf-8"))
    cases = []
    ff, fp = Path(info["recorder_tools"]["ffmpeg"]), Path(info["recorder_tools"]["ffprobe"])
    gfh = get_filehash_many([ff, fp])
    truth = {"ffmpeg": gfh[str(ff.resolve())], "ffprobe": gfh[str(fp.resolve())]}
    cert = {"ffmpeg": certutil_sha256(ff), "ffprobe": certutil_sha256(fp)}
    c = sqlite3.connect(f"file:{(site / 'data' / 'sentinel.db').as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    events = [json.loads(r["detail"]) for r in c.execute("SELECT detail FROM events WHERE code='self_test'")]
    chained = c.execute("SELECT COUNT(*) FROM ledger_chain l JOIN events e ON l.ref_table='events' AND "
                        "l.ref_key=CAST(e.event_id AS TEXT) WHERE e.code='self_test'").fetchone()[0]
    runs = [dict(r) for r in c.execute("SELECT run_id, app_version, ffmpeg_version, host, command_redacted "
                                       "FROM recording_runs")]
    c.close()
    r1 = []
    for e in events:
        for name, path in (("ffmpeg", ff), ("ffprobe", fp)):
            t = e["tools"][name]
            r1.append({"tool": name, "logged_sha256": t.get("sha256"), "get_filehash": truth[name],
                       "certutil": cert[name], "logged_path_is_configured_binary": Path(t["path"]) == path.resolve(),
                       "manifest_field": t.get("manifest"),
                       "ok": t.get("sha256") == truth[name] == cert[name] and Path(t["path"]) == path.resolve()})
    cmd_ok = all(r["command_redacted"].lstrip('"').startswith(str(ff)) for r in runs)
    cases.append({"id": "TC-PROV-01", "self_test_events": len(events), "self_test_events_chained": chained,
                  "results": r1, "every_run_command_names_that_ffmpeg": cmd_ok,
                  "verdict": "PASS" if events and all(x["ok"] for x in r1) and cmd_ok and chained == len(events)
                  else "FAIL"})
    ver = subprocess.run([str(ff), "-version"], capture_output=True, text=True).stdout.splitlines()[0]
    r2 = [{"run_id": r["run_id"], "app_version": r["app_version"], "app_version_ok": r["app_version"] == "0.3.33",
           "ffmpeg_version": r["ffmpeg_version"], "ffmpeg_version_ok": r["ffmpeg_version"] == ver,
           "host_ok": (r["host"] or "").lower() == platform.node().lower()} for r in runs]
    cases.append({"id": "TC-PROV-02", "runs": r2, "bundled_ffmpeg_version_line": ver,
                  "verdict": "PASS" if r2 and all(x["app_version_ok"] and x["ffmpeg_version_ok"] and x["host_ok"]
                                                  for x in r2) else "FAIL"})

    # ---- the built program folder (a copy)
    copy = work / "dist_copy" / "Sentinel"
    if copy.exists():
        shutil.rmtree(copy.parent)
    shutil.copytree(DIST, copy)
    manifest = json.loads((copy / "BUILD-MANIFEST.json").read_text("utf-8"))
    r3 = about_verify(copy)
    cases.append({"id": "TC-PROV-03", "result": r3, "build_version": manifest.get("version"),
                  "build_git_commit": manifest.get("git_commit"), "manifest_files": len(manifest.get("files", {})),
                  "sentinel_exe_listed": "Sentinel.exe" in manifest.get("files", {}),
                  "verdict": "PASS" if r3["exit"] == 0 and "Sentinel 0.3.32" in r3["first_line"]
                  and any("match the build manifest" in x for x in r3["verify_lines"]) else "FAIL"})

    lic = copy / "licences" / "Sentinel-LICENSE.txt"
    orig = lic.read_bytes()
    lic.write_bytes(orig[:-1] + bytes([orig[-1] ^ 0x01]))
    r4 = about_verify(copy)
    lic.write_bytes(orig)
    cases.append({"id": "TC-PROV-04", "result": r4, "verdict": "PASS" if r4["exit"] == 4 and any(
        "licences/Sentinel-LICENSE.txt: changed" in x for x in r4["verify_lines"]) else "FAIL"})

    exe = copy / "ffmpeg" / "ffmpeg.exe"
    with open(exe, "ab") as fh:
        fh.write(b"\x00")
    r5 = about_verify(copy)
    from sentinel import selftest
    real_folder = selftest._program_folder
    selftest._program_folder = lambda: copy           # the 0.3.33 start-up check, as if run from this folder
    try:
        problems, record = selftest.startup_check(str(exe), str(copy / "ffmpeg" / "ffprobe.exe"))
    finally:
        selftest._program_folder = real_folder
    cases.append({"id": "TC-PROV-05", "about_verify": r5,
                  "startup_check_problems": [p.replace(str(copy), "<copy>") for p in problems],
                  "startup_check_manifest_field": record["tools"]["ffmpeg"].get("manifest"),
                  "verdict": "PASS" if r5["exit"] == 4 and any("ffmpeg/ffmpeg.exe: changed" in x for x in
                                                               r5["verify_lines"])
                  and any("differs from the build manifest" in p for p in problems) else "FAIL"})
    shutil.copyfile(DIST / "ffmpeg" / "ffmpeg.exe", exe)

    so = copy / "licences" / "SOURCE-OFFER.txt"
    so_bytes = so.read_bytes()
    so.unlink()
    r6 = about_verify(copy)
    so.write_bytes(so_bytes)
    cases.append({"id": "TC-PROV-06", "result": r6, "verdict": "PASS" if r6["exit"] == 4 and any(
        "licences/SOURCE-OFFER.txt: missing" in x for x in r6["verify_lines"]) else "FAIL"})

    planted = copy / "_internal" / "planted.dll"
    planted.write_bytes(b"MZ" + b"\x00" * 1022)
    r7 = about_verify(copy)
    planted.unlink()
    cases.append({"id": "TC-PROV-07", "result": r7, "expected": "added file NOT reported (limit)",
                  "verdict": "PASS" if r7["exit"] == 0 else "FAIL",
                  "note": "PASS here means the documented behaviour (only listed files are checked) was observed; "
                          "it is a limitation, not a detection"})

    lic.write_bytes(orig[:-1] + bytes([orig[-1] ^ 0x01]))
    m = json.loads((copy / "BUILD-MANIFEST.json").read_text("utf-8"))
    m["files"]["licences/Sentinel-LICENSE.txt"] = hashlib.sha256(lic.read_bytes()).hexdigest()
    (copy / "BUILD-MANIFEST.json").write_text(json.dumps(m, indent=2), "utf-8")
    r8 = about_verify(copy)
    cases.append({"id": "TC-PROV-08", "result": r8, "expected": "NOT detected (limit)",
                  "verdict": "PASS" if r8["exit"] == 0 else "FAIL",
                  "note": "PASS = the documented limit was observed: the manifest does not protect itself"})
    shutil.rmtree(copy.parent, ignore_errors=True)
    write_json(RESULTS / "tc_prov_results.json", {"environment": env_record(), "cases": cases})
    for cs in cases:
        print(cs["id"], cs["verdict"])
    return 0


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
