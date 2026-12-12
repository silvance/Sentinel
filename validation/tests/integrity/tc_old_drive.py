"""TC-EXP-28..30: an archive drive written by 0.3.28 whose index lags its files (claim CL-07, Limits).

Preparation (as tests/upgrade/README.md; 0.3.28 is commit ecc67cb):
    git worktree add --detach <old> ecc67cb
    cd <old>; PYTHONPATH="src;tests;tests/unit;tests/integration" python <repo>/tests/upgrade/phase1_old_version.py <old_site>
Then, from this repository:
    PYTHONPATH="src;tests;tests/unit;tests/integration" python validation/tests/integrity/tc_old_drive.py <old_site>

Phase 1 records with the 0.3.28 code and copies to drive A without a swap, then starts a new recording log with only
drive B inserted. Drive A therefore holds copies listed ONLY by verified_journal.csv: its index (archive_index.json,
SHA256SUMS.txt) was written at attach, before the copies, and lists nothing. The earlier ("set-aside") log is in
data/previous-recording-logs/<stamp>/sentinel.db.

EXPECTED (written before the run), from CL-07 Limits ("Drives used with 0.3.28 or earlier and never swapped can
carry an index listing nothing; the journal lists them") and docs/13 section 3 (archive drive: journal lines written
after the index must be on the drive as listed; a rewrite of a file and every list naming it is not visible on the
drive alone):
TC-EXP-28  genuine drive A: index copies[] = 0 and SHA256SUMS.txt empty (the lag is real); verifier drive CONSISTENT;
           standard tools (Get-FileHash against the newest journal line of each file) all match, nothing on the
           drive outside index+journal; Sentinel 0.3.33 verify of the set-aside log against drive A: INTACT; the
           verifier's ledger check of the set-aside log against drive A: CONSISTENT; the CURRENT log against drive A:
           NOT CONFIRMED in both (it holds only the earlier log's heads; upgrade README).
TC-EXP-29  one bit changed in a copy listed only by the journal: verifier ALTERED (file_altered); standard tools
           detect it; the set-aside log's archive_copies (chained) detects it.
TC-EXP-30  the same copy changed (same size) AND its journal line rewritten: verifier CONSISTENT (not visible on the
           drive alone); standard tools against the journal: not detected; the set-aside log's archive_copies: detected.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import RESULTS, copytree, env_record, flip_bit, get_filehash_many, same_size_change, verifier, vsum, \
    writable, write_json  # noqa: E402

from sentinel import ledgerchain as lc  # noqa: E402


def journal(root: Path) -> dict[str, str]:
    j = next(root.glob("Sentinel/*/INDEX/verified_journal.csv"))
    out = {}
    for r in csv.DictReader(io.StringIO(j.read_text("utf-8"))):
        out[r["path"]] = r["sha256"]          # the newest line of a path wins
    return out


def std_journal_check(root: Path) -> dict[str, Any]:
    jl = journal(root)
    present = [root / p for p in jl if (root / p).is_file()]
    g = get_filehash_many(present)
    differ = sorted(p for p in jl if (root / p).is_file() and g[str((root / p).resolve())] != jl[p])
    missing = sorted(p for p in jl if not (root / p).is_file())
    evidence = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
                and p.suffix in (".ts", ".txt") and "/INDEX/" not in p.relative_to(root).as_posix()
                and p.name.endswith((".ts", ".framehash.txt"))]
    unlisted = sorted(p for p in evidence if p not in jl)
    return {"result": "detected" if (differ or missing or unlisted) else "not detected", "journal_files": len(jl),
            "differ": differ, "missing": missing, "unlisted": unlisted}


def log_check(aside: Path, root: Path) -> dict[str, Any]:
    c = sqlite3.connect(f"file:{aside.as_posix()}?mode=ro", uri=True)
    rows = c.execute("SELECT path, sha256 FROM archive_copies WHERE state='VERIFIED'").fetchall()
    c.close()
    present = [root / p for p, _ in rows if (root / p).is_file()]
    g = get_filehash_many(present)
    bad = [p for p, h in rows if not (root / p).is_file() or g[str((root / p).resolve())] != h]
    return {"result": "detected" if bad else "not detected", "copies_in_log": len(rows), "differ_or_missing": bad}


def sentinel_vs(db: Path, drive: Path, camera: str = "CAM01") -> dict[str, Any]:
    found, _ = lc.anchors_from(drive)
    rep = lc.verify_ledger(db, anchors=found, drives=[str(drive)], camera_id=camera, use_local_anchors=False)
    code = lc.exit_status(rep)
    return {"exit": code, "result": {0: "INTACT", 1: "ALTERED", 2: "NOT CONFIRMED", 3: "INTACT WITH PROTECTION GAPS"}[code],
            "findings": sorted({f.code for f in rep.findings}), "not_checked": sorted({f.code for f in rep.unconfirmed}),
            "heads_found_on_drive": len(found)}


def run(old_site: Path) -> int:
    cases = []
    work = old_site.parent / "old_cases"
    work.mkdir(exist_ok=True)

    # TC-EXP-28 genuine
    case = copytree(old_site, work / "TC-EXP-28")
    A = case / "archive_A"
    aside = next((case / "data" / "previous-recording-logs").iterdir()) / "sentinel.db"
    idx = json.loads(next(A.glob("Sentinel/*/INDEX/archive_index.json")).read_text("utf-8"))
    sums_lines = [ln for ln in next(A.glob("Sentinel/*/INDEX/SHA256SUMS.txt")).read_text("utf-8").splitlines() if ln]
    v = verifier("drive", A)
    std = std_journal_check(A)
    s_aside = sentinel_vs(aside, A)
    v_aside = verifier("ledger", aside, "--anchors-from", A, "--camera", "CAM01", "--no-local-anchors")
    s_cur = sentinel_vs(case / "data" / "sentinel.db", A)
    v_cur = verifier("ledger", case / "data" / "sentinel.db", "--anchors-from", A, "--camera", "CAM01",
                     "--no-local-anchors")
    ok = (len(idx["copies"]) == 0 and not sums_lines and v["result"] == "CONSISTENT" and std["result"] == "not detected"
          and s_aside["result"] == "INTACT" and v_aside["result"] == "CONSISTENT"
          and s_cur["result"] == "NOT CONFIRMED" and v_cur["result"] == "NOT CONFIRMED")
    cases.append({"id": "TC-EXP-28", "title": "0.3.28 drive whose index lags its files: genuine",
                  "index_software": idx.get("software"), "index_copies": len(idx["copies"]),
                  "sha256sums_lines": len(sums_lines), "verifier_drive": vsum(v), "std_journal": std,
                  "sentinel_setaside_log_vs_drive": s_aside, "verifier_setaside_log_vs_drive": vsum(v_aside),
                  "sentinel_current_log_vs_drive": s_cur, "verifier_current_log_vs_drive": vsum(v_cur),
                  "verdict": "PASS" if ok else "FAIL"})

    # TC-EXP-29 one bit in a journal-only copy
    case = copytree(old_site, work / "TC-EXP-29")
    A = case / "archive_A"
    aside = next((case / "data" / "previous-recording-logs").iterdir()) / "sentinel.db"
    rel = sorted(p for p in journal(A) if p.endswith(".ts"))[2]
    flip_bit(A / rel, 4000)
    v = verifier("drive", A)
    std = std_journal_check(A)
    lg = log_check(aside, A)
    ok = v["result"] == "ALTERED" and "file_altered" in vsum(v)["problems"] and std["result"] == "detected" \
        and lg["result"] == "detected"
    cases.append({"id": "TC-EXP-29", "title": "0.3.28 lagging drive: one bit changed in a journal-only copy",
                  "file": rel, "verifier_drive": vsum(v), "std_journal": std, "setaside_log": lg,
                  "verdict": "PASS" if ok else "FAIL"})

    # TC-EXP-30 same-size change + journal line rewritten
    case = copytree(old_site, work / "TC-EXP-30")
    A = case / "archive_A"
    aside = next((case / "data" / "previous-recording-logs").iterdir()) / "sentinel.db"
    old = journal(A)[rel]
    same_size_change(A / rel, at=3000, n=188)
    new = get_filehash_many([A / rel])[str((A / rel).resolve())]
    j = next(A.glob("Sentinel/*/INDEX/verified_journal.csv"))
    writable(j)
    j.write_bytes(j.read_bytes().replace(old.encode(), new.encode()))
    v = verifier("drive", A)
    std = std_journal_check(A)
    lg = log_check(aside, A)
    ok = v["result"] == "CONSISTENT" and std["result"] == "not detected" and lg["result"] == "detected"
    cases.append({"id": "TC-EXP-30", "title": "0.3.28 lagging drive: copy changed and its journal line rewritten",
                  "file": rel, "verifier_drive": vsum(v), "std_journal": std, "setaside_log": lg,
                  "verdict": "PASS" if ok else "FAIL",
                  "note": "PASS = the documented limit was observed for the drive alone; detection needs the log"})
    shutil.rmtree(work, ignore_errors=True)
    write_json(RESULTS / "tc_old_drive_results.json", {"environment": env_record(), "old_version": "0.3.28 (ecc67cb)",
                                                       "cases": cases})
    for c in cases:
        print(c["id"], c["verdict"])
    return 0


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
