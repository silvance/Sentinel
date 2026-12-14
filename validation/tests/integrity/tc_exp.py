"""TC-EXP: review exports (CL-08), the chain-of-custody form (CL-09) and archive drives (CL-07) under manipulation.

    PYTHONPATH="src;tests;tests/unit;tests/integration" python validation/tests/integrity/tc_exp.py <work folder>

<work>/site must have been made by make_site.py. Each case works on its own copy of the site.

Checkers (each case says which ones apply):
  V        tools/sentinel_verify.py drive <drive>  (python -I, its own process)
  SUMS     standard tools: Get-FileHash of every file named in the drive's SHA256SUMS.txt, compared with the line;
           plus a Get-ChildItem-style listing of files that no list names (what `sha256sum -c` plus `dir` shows)
  FORM     standard tools: Get-FileHash of SHA256SUMS.txt compared with the value printed on the custody form
  LOG      Sentinel's chained log as the reference: Get-FileHash of SHA256SUMS.txt and Export_Manifest.json compared
           with the export_complete event's sums_sha256 / manifest_sha256 (review), or every VERIFIED archive_copies
           row's sha256 compared with Get-FileHash of the file (archive). The log is read with Python's sqlite3
           (no sqlite3 shell on this PC); its chain is verified INTACT by TC-LOG.
  FRAMES   MP4 cases: verifier `frames` (the MP4 against its originals' per-picture lists) and, independently of
           both Sentinel and the verifier, FFmpeg's own framehash muxer (the FFmpeg on PATH, a different build of
           the same decoder) compared with the same lists, hash column only.
  SENTINEL what Sentinel itself reports: archive drive -> the copier's attach reconcile (the drive taken out and
           put back); review drive -> `export verify-content` (ReviewExporter.verify_content), the only command
           Sentinel has that reads a finished review drive again.

EXPECTED values are written below BEFORE the run, from: docs/13 section 3 (verifier drive checks, custody form),
docs/13 section 7 last bullets ("A rewrite that changes a file and every list that names it, consistently, is not
visible on the drive alone"), CL-08 / CL-09 Limits, docs/04 + archive/worker.py module docstring (attach reconcile:
"every recorded copy must be on the drive with its recorded size", missing ones marked LOST), and for
verify-content its docstring ("Check every MP4 on this drive whose pictures were not yet compared in full").
Values: "detected" / "not detected" / "n/a".

0.3.38 (findings F-EXP-3 and F-EXP-4), written before the first run against the changed code: the SENTINEL column
is now expected to read "detected" for TC-EXP-02..16 (`export verify-content` reads every file of the finished
export again and compares it with this computer's export record; a file that is not part of the export is named)
and for TC-EXP-25 and -27 (the copier reads an attached archive drive again and compares SHA-256). In the run of
0.3.33 (validation/results/integrity/tc_exp_results.json, kept as it is) these were expected and found "not
detected". TC-EXP-22 and -26 stay "not detected": the copier looks at the copies it recorded, not for other files.
Set SENTINEL_VALIDATION_RESULTS to write a later run to another folder.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import (RESULTS, copytree, env_record, flip_bit, get_filehash_many, same_size_change, verifier,  # noqa: E402
                    vsum, writable, write_json)

D, ND, NA = "detected", "not detected", "n/a"


# ----------------------------------------------------------------------------------------- helpers
def review_paths(case: Path) -> dict[str, Path]:
    root = case / "review"
    mdir = next((root / "Manifests").iterdir())
    return {"root": root, "mdir": mdir, "sums": mdir / "SHA256SUMS.txt", "json": mdir / "Export_Manifest.json",
            "csv": mdir / "Export_Manifest.csv", "form": next(root.glob("Chain_of_Custody_*.txt"), None)}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def mp4s(case: Path) -> list[str]:
    return sorted(p.relative_to(case / "review").as_posix() for p in (case / "review" / "Recordings").rglob("*.mp4"))


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", *args], check=True, capture_output=True, timeout=300)


def framehashes(video: Path) -> list[str]:
    cp = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-i", str(video), "-map", "0:v:0", "-an",
                         "-sn", "-dn", "-fps_mode", "passthrough", "-f", "framehash", "-hash", "sha256", "-"],
                        capture_output=True, timeout=300)
    return _hash_column(cp.stdout.decode("ascii", "replace"))


def _hash_column(text: str) -> list[str]:
    """The hash is the last comma-separated field of each non-comment line of FFmpeg's framehash output
    (first run: parsed as 'SHA256=<hex>', a format FFmpeg 9 does not write, so this column read 0 pictures)."""
    return [ln.rsplit(",", 1)[1].strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]


def list_hashes(p: Path) -> list[str]:
    return _hash_column(p.read_text("ascii"))


def rewrite_lists_for(case: Path, rel: str) -> None:
    """The attacker's consistent rewrite after changing ``rel`` on the review drive: its entries in the JSON manifest
    (files[], derivatives[]), the CSV, then SHA256SUMS.txt (file, CSV and JSON lines)."""
    rp = review_paths(case)
    p = rp["root"] / rel
    new_sha, new_size = sha(p), p.stat().st_size
    content = None
    if rel.endswith(".mp4"):
        hs = framehashes(p)
        content = hashlib.sha256("\n".join(hs).encode("ascii")).hexdigest()
    for q in (rp["json"], rp["csv"], rp["sums"]):
        writable(q)
    # CSV
    raw = rp["csv"].read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    hdr = rows[0]
    for r in rows[1:]:
        if r and r[hdr.index("path")] == rel:
            r[hdr.index("sha256")] = new_sha
            r[hdr.index("size_bytes")] = str(new_size)
            if content and "content_sha256" in hdr:
                r[hdr.index("content_sha256")] = content
    out = io.StringIO()
    csv.writer(out, lineterminator="\r\n" if "\r\n" in text else "\n").writerows(rows)
    rp["csv"].write_bytes((b"\xef\xbb\xbf" if bom else b"") + out.getvalue().encode("utf-8"))
    # JSON
    doc = json.loads(rp["json"].read_text("utf-8"))
    for sect in ("files", "derivatives"):
        for e in doc.get(sect) or []:
            if e.get("path") == rel:
                e["sha256"], e["size_bytes"] = new_sha, new_size
                if content and "content_sha256" in e:
                    e["content_sha256"] = content
    csv_rel = rp["csv"].relative_to(rp["root"]).as_posix()
    for e in doc.get("documents") or []:
        if e.get("path") == csv_rel:
            e["sha256"], e["size_bytes"] = sha(rp["csv"]), rp["csv"].stat().st_size
    rp["json"].write_text(json.dumps(doc, indent=2) + "\n", "utf-8")
    # SHA256SUMS.txt
    json_rel = rp["json"].relative_to(rp["root"]).as_posix()
    fresh = {rel: new_sha, csv_rel: sha(rp["csv"]), json_rel: sha(rp["json"])}
    lines = []
    for ln in rp["sums"].read_text("utf-8").splitlines():
        h, path = ln.split("  ", 1)
        lines.append(f"{fresh.get(path, h)}  {path}")
    rp["sums"].write_text("\n".join(lines) + "\n", "utf-8")


def forge_form_hash(case: Path) -> None:
    rp = review_paths(case)
    writable(rp["form"])
    t = rp["form"].read_text("utf-8")
    old = re.search(r"SHA-256 of SHA256SUMS\.txt.*?\n.*?\n\s+([0-9a-f]{64})", t, re.S).group(1)
    rp["form"].write_text(t.replace(old, sha(rp["sums"])), "utf-8")


# ----------------------------------------------------------------------------------------- review drive cases
def r_genuine(case: Path) -> str:
    return "nothing changed"


def r_missing(case: Path) -> str:
    p = case / "review" / "Originals/CAM01"
    f = sorted(p.rglob("*.ts"))[1]
    writable(f)
    f.unlink()
    return f"deleted {f.relative_to(case / 'review').as_posix()}"


def r_duplicated(case: Path) -> str:
    rel = mp4s(case)[0]
    src = case / "review" / rel
    dst = src.with_name(src.stem + " (2).mp4")
    shutil.copyfile(src, dst)
    return f"copied {rel} to {dst.name} beside it"


def r_renamed(case: Path) -> str:
    rel = mp4s(case)[0]
    src = case / "review" / rel
    writable(src)
    src.rename(src.with_name("renamed.mp4"))
    return f"renamed {rel} to renamed.mp4"


def r_truncated(case: Path) -> str:
    rel = mp4s(case)[1]
    p = case / "review" / rel
    writable(p)
    data = p.read_bytes()
    p.write_bytes(data[: len(data) // 2])
    return f"truncated {rel} to half its size"


def r_damaged(case: Path) -> str:
    f = sorted((case / "review" / "Originals/CAM01").rglob("*.ts"))[2]
    flip_bit(f, 5000)
    return f"one bit changed in {f.relative_to(case / 'review').as_posix()}"


def r_damaged_same_size_mp4(case: Path) -> str:
    rel = mp4s(case)[0]
    same_size_change(case / "review" / rel, at=40000, n=188)
    return f"188 bytes rewritten in place in {rel} (same size)"


def r_added(case: Path) -> str:
    # beside the genuine ones, in their day folder (the folder was named for the day of the first run, 2026-12-12,
    # and the case could not run on another day; corrected 2026-12-14)
    p = (case / "review" / mp4s(case)[0]).parent / "023400-023410_UTC.mp4"
    shutil.copyfile(case / "review" / mp4s(case)[0], p)
    return "a planted MP4 added under Recordings/ (a copy of a genuine one under a new time name)"


def _reencode_mp4(case: Path) -> str:
    rel = mp4s(case)[0]
    p = case / "review" / rel
    tmp = p.with_name("tmp_reenc.mp4")
    ffmpeg("-i", str(p), "-vf", "drawbox=x=10:y=10:w=60:h=40:color=red:t=fill", "-c:v", "libx264", "-preset",
           "ultrafast", "-an", str(tmp))
    writable(p)
    p.unlink()
    tmp.rename(p)
    return rel


def r_rewrite_lists(case: Path) -> str:
    rel = _reencode_mp4(case)
    rewrite_lists_for(case, rel)
    return (f"{rel} re-encoded with a red box drawn in; its entries in Export_Manifest.json (files, derivatives, with "
            "a recomputed content_sha256), Export_Manifest.csv and SHA256SUMS.txt rewritten consistently; custody form "
            "left as made")


def r_rewrite_lists_and_form(case: Path) -> str:
    what = r_rewrite_lists(case)
    forge_form_hash(case)
    return what.replace("custody form left as made", "the custody form's SHA-256 of SHA256SUMS.txt replaced too")


def r_audio_added_rewrite_all(case: Path) -> str:
    rel = mp4s(case)[0]
    p = case / "review" / rel
    tmp = p.with_name("tmp_audio.mp4")
    ffmpeg("-i", str(p), "-f", "lavfi", "-i", "sine=frequency=440:duration=10", "-map", "0:v:0", "-map", "1:a:0",
           "-c:v", "copy", "-c:a", "aac", "-shortest", str(tmp))
    writable(p)
    p.unlink()
    tmp.rename(p)
    rewrite_lists_for(case, rel)
    forge_form_hash(case)
    return (f"{rel}: an audio track (440 Hz tone) added by stream-copy remux, pictures untouched; lists and custody "
            "form rewritten consistently")


def r_form_hash_edited(case: Path) -> str:
    rp = review_paths(case)
    writable(rp["form"])
    t = rp["form"].read_text("utf-8")
    real = sha(rp["sums"])
    rp["form"].write_text(t.replace(real, "0" * 64), "utf-8")
    return "custody form: SHA-256 of SHA256SUMS.txt replaced by 64 zeros"


def r_form_operator_edited(case: Path) -> str:
    rp = review_paths(case)
    writable(rp["form"])
    t = rp["form"].read_text("utf-8")
    rp["form"].write_text(re.sub(r"Operator:\s+\S+", "Operator:           someone-else", t), "utf-8")
    return "custody form: Operator line changed (nothing else)"


def r_form_forged_other_export(case: Path) -> str:
    rp = review_paths(case)
    t = rp["form"].read_text("utf-8")
    m = re.search(r"Export ID:\s+(\S+)", t)
    fake = rp["root"] / "Chain_of_Custody_2026-12-12_050000_UTC_deadbeef.txt"
    fake.write_text(t.replace(m.group(1), "deadbeef-0000-4000-8000-000000000000"), "utf-8")
    return "a forged second custody form added, naming an export that is not on the drive"


def r_form_forged_copy(case: Path) -> str:
    rp = review_paths(case)
    t = rp["form"].read_text("utf-8")
    fake = rp["root"] / "Chain_of_Custody_2026-12-12_050000_UTC_eb0c8e13.txt"
    fake.write_text(re.sub(r"Operator:\s+\S+", "Operator:           forger", t).replace("Camera:             CAM01",
                                                                                     "Camera:             CAM99"),
                    "utf-8")
    return "a forged second custody form added: a copy of the genuine one with operator and camera changed"


def r_form_deleted(case: Path) -> str:
    rp = review_paths(case)
    writable(rp["form"])
    rp["form"].unlink()
    return "custody form deleted"


# ----------------------------------------------------------------------------------------- archive drive cases
def arch_files(case: Path) -> list[Path]:
    return sorted((case / "archive_A" / "Sentinel" / "CAM01").glob("2026-*/*.ts"))


def a_genuine(case: Path) -> str:
    return "nothing changed"


def a_missing(case: Path) -> str:
    f = arch_files(case)[1]
    writable(f)
    f.unlink()
    return f"deleted {f.name}"


def a_duplicated(case: Path) -> str:
    f = arch_files(case)[1]
    shutil.copyfile(f, f.with_name(f.stem + " - Copy.ts"))
    return f"copied {f.name} beside it"


def a_renamed(case: Path) -> str:
    f = arch_files(case)[1]
    writable(f)
    f.rename(f.with_name("renamed.ts"))
    return f"renamed {f.name} to renamed.ts"


def a_truncated(case: Path) -> str:
    f = arch_files(case)[2]
    writable(f)
    f.write_bytes(f.read_bytes()[:10000])
    return f"truncated {f.name} to 10000 bytes"


def a_damaged(case: Path) -> str:
    f = arch_files(case)[3]
    flip_bit(f, 3000)
    return f"one bit changed in {f.name} (same size)"


def a_added(case: Path) -> str:
    f = arch_files(case)[0]
    (f.parent / "023000Z_023005Z_planted.ts").write_bytes(f.read_bytes())
    return "a planted .ts added in the day folder"


def a_rewrite_lists(case: Path) -> str:
    f = arch_files(case)[3]
    root = case / "archive_A"
    rel = f.relative_to(root).as_posix()
    old = sha(f)
    same_size_change(f, at=3000, n=188)
    new = sha(f)
    idx = root / "Sentinel" / "CAM01" / "INDEX"
    for name in ("SHA256SUMS.txt", "archive_index.json", "archive_index.csv", "verified_journal.csv"):
        q = idx / name
        writable(q)
        q.write_bytes(q.read_bytes().replace(old.encode(), new.encode()))
    return (f"188 bytes rewritten in place in {rel} (same size); its SHA-256 replaced in SHA256SUMS.txt, "
            "archive_index.json, archive_index.csv and verified_journal.csv")


# ----------------------------------------------------------------------------------------- checkers
def sums_check(root: Path, sums_files: list[Path]) -> dict[str, Any]:
    listed: dict[str, str] = {}
    for s in sums_files:
        for ln in s.read_text("utf-8-sig").splitlines():
            if "  " in ln:
                h, p = ln.split("  ", 1)
                listed[p] = h.lower()
    present = [root / p for p in listed if (root / p).is_file()]
    gfh = get_filehash_many(present)
    missing = sorted(p for p in listed if not (root / p).is_file())
    differ = sorted(p for p in listed if (root / p).is_file() and gfh[str((root / p).resolve())] != listed[p])
    outside_ok = re.compile(r"(^|/)(SHA256SUMS\.txt|Chain_of_Custody_[^/]*\.txt|SENTINEL_DRIVE\.json|START HERE\.txt|"
                            r"README_ARCHIVE\.txt|chain_heads\.log|verified_journal\.csv|gaps\.csv|archive_index\.json|archive_index\.csv)$|^1 - Watch")
    on_drive = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    unlisted = [p for p in on_drive if p not in listed and not outside_ok.search(p)]
    return {"result": D if (missing or differ or unlisted) else ND, "missing": missing, "differ": differ,
            "unlisted": unlisted, "lines": len(listed)}


def form_check(case: Path) -> dict[str, Any]:
    root = case / "review"
    forms = sorted(root.glob("Chain_of_Custody_*.txt"))
    sums = next((root / "Manifests").iterdir()) / "SHA256SUMS.txt"
    if not forms:
        return {"result": ND, "forms": 0, "note": "no custody form on the drive: nothing to compare"}
    actual = get_filehash_many([sums])[str(sums.resolve())]
    out = []
    for f in forms:
        m = re.search(r"SHA-256 of SHA256SUMS\.txt.*?\n.*?\n\s+([0-9a-f]{64})", f.read_text("utf-8"), re.S)
        out.append({"form": f.name, "stated": m.group(1) if m else None, "matches": bool(m and m.group(1) == actual)})
    return {"result": D if not all(o["matches"] for o in out) else ND, "forms": out, "sha256_of_sums_now": actual}


def log_check_review(case: Path) -> dict[str, Any]:
    c = sqlite3.connect(f"file:{(case / 'data' / 'sentinel.db').as_posix()}?mode=ro", uri=True)
    detail = json.loads(c.execute("SELECT detail FROM events WHERE code='export_complete' ORDER BY event_id DESC "
                                  "LIMIT 1").fetchone()[0])
    c.close()
    rp = review_paths(case)
    g = get_filehash_many([rp["sums"], rp["json"]])
    sums_ok = g[str(rp["sums"].resolve())] == detail["sums_sha256"]
    man_ok = g[str(rp["json"].resolve())] == detail["manifest_sha256"]
    return {"result": ND if (sums_ok and man_ok) else D, "sums_matches_log": sums_ok, "manifest_matches_log": man_ok}


def log_check_archive(case: Path) -> dict[str, Any]:
    c = sqlite3.connect(f"file:{(case / 'data' / 'sentinel.db').as_posix()}?mode=ro", uri=True)
    rows = c.execute("SELECT path, sha256, size_bytes FROM archive_copies WHERE state='VERIFIED'").fetchall()
    c.close()
    root = case / "archive_A"
    present = [root / p for p, _, _ in rows if (root / p).is_file()]
    g = get_filehash_many(present)
    bad = [p for p, h, _ in rows if not (root / p).is_file() or g[str((root / p).resolve())] != h]
    return {"result": D if bad else ND, "copies_in_log": len(rows), "differ_or_missing": bad}


def frames_check(case: Path, rel: str) -> dict[str, Any]:
    rp = review_paths(case)
    doc = json.loads(rp["json"].read_text("utf-8"))
    files = {f["path"]: f for f in doc["files"]}
    d = next(x for x in doc["derivatives"] if x["path"] == rel)
    lists = [rp["root"] / files[s["original_path"]]["framehash_path"] for s in d["sources"]]
    v = verifier("frames", rp["root"] / rel, *lists)
    want = [h for p in lists for h in list_hashes(p)]
    got = framehashes(rp["root"] / rel)
    diffs = sum(1 for a, b in zip(want, got) if a != b) + abs(len(want) - len(got))
    if not want or not got:
        diffs = max(diffs, 1) if want != got else diffs
    return {"verifier": {"result": v["result"], "differing": (v.get("differing") or [])[:20],
                         "pictures": v.get("pictures")},
            "ffmpeg_framehash": {"pictures_mp4": len(got), "pictures_lists": len(want), "differing": diffs,
                                 "result": D if diffs else ND},
            "result": D if (v["result"] != "CONSISTENT" or diffs) else ND,
            "manifest_unverifiable_damaged_frames": (d.get("content_check") or {}).get("unverifiable_damaged_frames")}


def sentinel_verify_content(case: Path) -> dict[str, Any]:
    from conftest import make_config
    from sentinel.db import Ledger
    from sentinel.export.engine import ReviewExporter
    from sentinel.export.target import ExportTarget
    cfg = make_config(case, "tcp://127.0.0.1:9", export={"content_check": "full"})
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        target = ExportTarget(case / "review", {"drive_uuid": "rev-validation", "label": "REVIEW"})
        res = ReviewExporter(cfg, target, ledger=led, allow_same_volume=True).verify_content()
        # From 0.3.38 the command also reads the whole drive again (F-EXP-3). A file changed or missing fails it;
        # a file that is not part of the export is named in its message and in the log, and counts as detected.
        named = "not part of the export" in res.message
        return {"state": res.state, "message": res.message[:600], "detail": (res.detail or "")[:600],
                "other_files_named": named,
                "result": D if (res.state not in ("NOTHING_TO_EXPORT", "COMPLETE") or named) else ND}
    finally:
        led.close()


def sentinel_reconcile(case: Path) -> dict[str, Any]:
    from archive_helpers import FakeEjector, SwitchLocator
    from conftest import make_config
    from sentinel.archive.worker import ArchiveWorker
    from sentinel.db import Ledger
    from sentinel.export.target import ExportTarget
    from make_site import ARCH
    import uuid
    cfg = make_config(case, "tcp://127.0.0.1:9", archive=dict(ARCH, drive_path=str(case / "unused")))
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        before = led.query("SELECT copy_id FROM archive_copies WHERE state='LOST'")
        n_att = len(led.query("SELECT 1 FROM events WHERE code='archive_drive_attached'"))
        p0 = len(led.query("SELECT 1 FROM archive_problems"))
        drive = ExportTarget(case / "archive_A", {"drive_uuid": str(uuid.uuid5(uuid.NAMESPACE_URL,
                                                                               "sentinel-test-A")),
                                                  "label": "ARCHIVE_A"})
        loc = SwitchLocator(None)
        w = ArchiveWorker(cfg, ledger=led, locator=loc, allow_same_volume=True, lower_own_priority=False,
                          remover=FakeEjector())
        w.step()                       # the drive is out
        loc.target = drive
        w.step()                       # ... and back. A drive taken out with Swap is on the awaiting-return list and
        w.resume()                     # is not used again until the operator continues on it (worker.resume, the
        w.step()                       # window's "Continue"); then: attach + reconcile (first run: no resume, so the
        #                                reconcile never ran and the SENTINEL column read "reconcile did not run")
        for _ in range(500):           # from 0.3.38 (F-EXP-4) the copier then reads the drive again, one file a step,
            if w.step() != "copied":   # while nothing waits to be copied: step until it has nothing left to do
                break
        lost = led.query("SELECT path, lost_reason FROM archive_copies WHERE state='LOST'")
        att = led.query("SELECT detail FROM events WHERE code='archive_drive_attached' ORDER BY event_id DESC LIMIT 1")
        probs = led.query("SELECT kind, path FROM archive_problems")[p0:]
        again = led.query("SELECT detail FROM events WHERE code='archive_drive_rechecked' ORDER BY event_id DESC LIMIT 1")
        w.stop(10) if hasattr(w, "stop") else None
        reattached = len(led.query("SELECT 1 FROM events WHERE code='archive_drive_attached'")) > n_att
        return {"result": (D if (len(lost) > len(before) or probs) else ND) if reattached else "reconcile did not run",
                "reattached": reattached,
                "marked_lost": [dict(r) for r in lost], "attach_event": json.loads(att[0]["detail"]) if att else None,
                "read_again_event": json.loads(again[0]["detail"]) if again else None,
                "problems_recorded": [dict(r) for r in probs]}
    finally:
        led.close()


# id, title, drive, tamper, expected {checker: value}, citation
REVIEW = "review"
ARCHIVE = "archive"
CASES: list[tuple[str, str, str, Callable[[Path], str], dict[str, str], str]] = [
    ("TC-EXP-01", "review: genuine", REVIEW, r_genuine,
     dict(V=ND, SUMS=ND, FORM=ND, LOG=ND, SENTINEL=ND), "CL-08 Accept 1"),
    ("TC-EXP-02", "review: file missing", REVIEW, r_missing, dict(V=D, SUMS=D, FORM=ND, LOG=ND, SENTINEL=D),
     "docs/13 3 drive: every listed file present"),
    ("TC-EXP-03", "review: file duplicated", REVIEW, r_duplicated, dict(V=D, SUMS=D, FORM=ND, LOG=ND, SENTINEL=D),
     "docs/13 3: every file must be in a list"),
    ("TC-EXP-04", "review: file renamed", REVIEW, r_renamed, dict(V=D, SUMS=D, FORM=ND, LOG=ND, SENTINEL=D),
     "docs/13 3"),
    ("TC-EXP-05", "review: MP4 truncated", REVIEW, r_truncated, dict(V=D, SUMS=D, FORM=ND, LOG=ND, FRAMES=D, SENTINEL=D),
     "docs/13 3 SHA-256 and size as listed"),
    ("TC-EXP-06", "review: original damaged (1 bit)", REVIEW, r_damaged, dict(V=D, SUMS=D, FORM=ND, LOG=ND, SENTINEL=D),
     "docs/13 3; CL-08 Accept 2"),
    ("TC-EXP-07", "review: MP4 damaged, same size", REVIEW, r_damaged_same_size_mp4,
     dict(V=D, SUMS=D, FORM=ND, LOG=ND, FRAMES=D, SENTINEL=D), "docs/13 3"),
    ("TC-EXP-08", "review: file added", REVIEW, r_added, dict(V=D, SUMS=D, FORM=ND, LOG=ND, SENTINEL=D),
     "docs/13 3: every file must be in a list"),
    ("TC-EXP-09", "review: MP4 changed + lists rewritten consistently (form left)", REVIEW, r_rewrite_lists,
     dict(V=D, SUMS=ND, FORM=D, LOG=D, FRAMES=D, SENTINEL=D),
     "CL-08 Limits + Accept 3; docs/13 3 custody form"),
    ("TC-EXP-10", "review: MP4 changed + lists AND custody form rewritten", REVIEW, r_rewrite_lists_and_form,
     dict(V=ND, SUMS=ND, FORM=ND, LOG=D, FRAMES=D, SENTINEL=D),
     "docs/13 7 (not visible on the drive alone); CL-08 Limits: only the log's hashes or the MP4's content hash"),
    ("TC-EXP-11", "review: audio track added to an MP4, pictures untouched, lists and form rewritten", REVIEW,
     r_audio_added_rewrite_all, dict(V=ND, SUMS=ND, FORM=ND, LOG=D, FRAMES=ND, SENTINEL=D),
     "docs/13 3 frames compares the video stream only (-map 0:v:0 -an); CL-03 'not that the audio is unchanged'"),
    ("TC-EXP-12", "review: custody form's SHA-256 edited", REVIEW, r_form_hash_edited,
     dict(V=D, SUMS=ND, FORM=D, LOG=ND, SENTINEL=D), "docs/13 3 custody_form_mismatch; CL-09 Accept"),
    ("TC-EXP-13", "review: custody form's operator edited", REVIEW, r_form_operator_edited,
     dict(V=ND, SUMS=ND, FORM=ND, LOG=ND, SENTINEL=D),
     "docs/13 3: 'Anything else on the form ... is not checked'; CL-09 Limits (documented limit)"),
    ("TC-EXP-14", "review: forged custody form naming another export", REVIEW, r_form_forged_other_export,
     dict(V=D, SUMS=ND, FORM=ND, LOG=ND, SENTINEL=D), "docs/13 3 custody_form_unmatched"),
    ("TC-EXP-15", "review: forged custody form copying the genuine one, operator and camera changed", REVIEW,
     r_form_forged_copy, dict(V=ND, SUMS=ND, FORM=ND, LOG=ND, SENTINEL=D),
     "docs/13 3 + CL-09 Limits: form bytes unprotected (documented limit)"),
    ("TC-EXP-16", "review: custody form deleted", REVIEW, r_form_deleted, dict(V=ND, SUMS=ND, FORM=ND, LOG=ND, SENTINEL=D),
     "CL-09 Limits: the form is in no list (documented limit)"),
    ("TC-EXP-20", "archive: genuine", ARCHIVE, a_genuine, dict(V=ND, SUMS=ND, LOG=ND, SENTINEL=ND), "CL-07 Accept"),
    ("TC-EXP-21", "archive: file missing", ARCHIVE, a_missing, dict(V=D, SUMS=D, LOG=D, SENTINEL=D),
     "docs/13 3; worker docstring: missing -> LOST"),
    ("TC-EXP-22", "archive: file duplicated", ARCHIVE, a_duplicated, dict(V=D, SUMS=D, LOG=ND, SENTINEL=ND),
     "docs/13 3; reconcile checks recorded copies only"),
    ("TC-EXP-23", "archive: file renamed", ARCHIVE, a_renamed, dict(V=D, SUMS=D, LOG=D, SENTINEL=D), "docs/13 3; LOST"),
    ("TC-EXP-24", "archive: file truncated", ARCHIVE, a_truncated, dict(V=D, SUMS=D, LOG=D, SENTINEL=D),
     "docs/13 3; reconcile size check -> LOST"),
    ("TC-EXP-25", "archive: file damaged, same size", ARCHIVE, a_damaged, dict(V=D, SUMS=D, LOG=D, SENTINEL=D),
     "docs/13 3; reconcile compares SIZE only (worker docstring)"),
    ("TC-EXP-26", "archive: file added", ARCHIVE, a_added, dict(V=D, SUMS=D, LOG=ND, SENTINEL=ND), "docs/13 3"),
    ("TC-EXP-27", "archive: file changed (same size) + all four lists rewritten", ARCHIVE, a_rewrite_lists,
     dict(V=ND, SUMS=ND, LOG=D, SENTINEL=D),
     "docs/13 7: not visible on the drive alone; the log's archive_copies (chained) shows it"),
]


def run(work: Path) -> int:
    site = work / "site"
    cases_dir = work / "exp_cases"
    cases_dir.mkdir(exist_ok=True)
    results = []
    for cid, title, drive, tamper, expected, cite in CASES:
        case = copytree(site, cases_dir / cid)
        what = tamper(case)
        actual: dict[str, Any] = {}
        if drive == REVIEW:
            rp = review_paths(case) if list((case / "review" / "Manifests").iterdir()) else None
            v = verifier("drive", case / "review")
            actual["V"] = dict(vsum(v), result=D if v["result"] != "CONSISTENT" else ND, verifier_result=v["result"])
            actual["SUMS"] = sums_check(case / "review", [rp["sums"]])
            actual["FORM"] = form_check(case)
            actual["LOG"] = log_check_review(case)
            if "FRAMES" in expected:
                rel = next((m for m in mp4s(case) if m in json.dumps(json.loads(rp["json"].read_text("utf-8"))
                                                                     ["derivatives"])), None)
                changed = [m for m in mp4s(case) if (case / "review" / m).is_file()
                           and sha(case / "review" / m) != sha(site / "review" / m)] if rel else []
                actual["FRAMES"] = frames_check(case, changed[0]) if changed else {"result": "n/a"}
            actual["SENTINEL"] = sentinel_verify_content(case)
        else:
            v = verifier("drive", case / "archive_A")
            actual["V"] = dict(vsum(v), result=D if v["result"] != "CONSISTENT" else ND, verifier_result=v["result"])
            actual["SUMS"] = sums_check(case / "archive_A", [case / "archive_A/Sentinel/CAM01/INDEX/SHA256SUMS.txt"])
            actual["LOG"] = log_check_archive(case)
            actual["SENTINEL"] = sentinel_reconcile(case)
        per = {k: ("PASS" if actual.get(k, {}).get("result") == e else "FAIL") for k, e in expected.items()}
        results.append({"id": cid, "title": title, "citation": cite, "tampering": what, "expected": expected,
                        "actual": actual, "verdict_per_checker": per,
                        "verdict": "PASS" if all(x == "PASS" for x in per.values()) else "FAIL"})
        print(f"{cid} {title[:70]:70} " + " ".join(f"{k}={actual.get(k, {}).get('result', '?')}"
                                                   f"{'' if per[k] == 'PASS' else '(FAIL)'}" for k in expected))
    write_json(RESULTS / "tc_exp_results.json", {"environment": env_record(), "cases": results})
    shutil.rmtree(cases_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
