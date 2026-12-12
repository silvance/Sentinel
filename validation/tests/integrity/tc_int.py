"""TC-INT: file hashing (claim CL-02) checked with Windows' own SHA-256 implementations.

    PYTHONPATH="src;tests;tests/unit;tests/integration" python validation/tests/integrity/tc_int.py <work folder>

Claim CL-02 (validation/03_FORENSIC_CLAIMS.md), Accept: "logged SHA-256 equals the SHA-256 computed by an
independent implementation (Windows Get-FileHash/certutil) for 100 % of sealed files; a one-bit change is
detected 100 %." Sentinel hashes with Python's hashlib (OpenSSL 3); Get-FileHash and certutil use Windows CNG
(bcrypt.dll), a separate implementation.

EXPECTED (written before the run):
TC-INT-01  Get-FileHash and certutil give the FIPS 180-4 known answers for "abc", the 448-bit message and "".
TC-INT-02  Sentinel's file-hashing path (sentinel.hashing.sha256_file, 4 MiB chunks) equals Get-FileHash and
           certutil for synthetic files of 0, 1, 4 MiB - 1, 4 MiB, 4 MiB + 1 and 3 x 4 MiB + 7 bytes (chunk edges).
TC-INT-03  For 100 % of sealed recordings and per-picture lists made by the real recorder (segments.sha256,
           segments.framehash_sha256, with segments.size_bytes), Get-FileHash and certutil equal the logged value.
TC-INT-04  For 100 % of VERIFIED archive copies (archive_copies.sha256) and VERIFIED review-export items
           (export_items.sha256), Get-FileHash equals the logged value.
TC-INT-05  A one-bit change in each sealed recording copy: Get-FileHash and certutil differ from the logged value
           in 100 % of files (8 bit positions per file, one at a time, on a copy).
TC-INT-06  A same-size change (188 bytes rewritten in place) in each copy: differs in 100 %, size unchanged.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import (RESULTS, certutil_sha256, env_record, flip_bit, get_filehash_many, same_size_change,  # noqa: E402
                    write_json)

from sentinel.hashing import CHUNK, sha256_file  # noqa: E402

KAT = [(b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
       (b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"),
       (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")]


def run(work: Path) -> int:
    site = work / "site"
    tmp = work / "int_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    cases = []

    # TC-INT-01: the reference tools themselves against FIPS 180-4 known answers
    kat = []
    for i, (msg, want) in enumerate(KAT):
        p = tmp / f"kat{i}.bin"
        p.write_bytes(msg)
        g = get_filehash_many([p])[str(p.resolve())]
        c = certutil_sha256(p) if msg else None   # certutil refuses an empty file (checked below)
        kat.append({"message_len": len(msg), "expected": want, "get_filehash": g, "certutil": c,
                    "ok": g == want and (c == want or c is None)})
    empty_cert = None
    try:
        empty_cert = certutil_sha256(tmp / "kat2.bin")
    except Exception as exc:   # noqa: BLE001
        empty_cert = f"certutil failed on an empty file: {str(exc).strip()[:120]}"
    cases.append({"id": "TC-INT-01", "assertion": "Get-FileHash and certutil give FIPS 180-4 known answers",
                  "results": kat, "certutil_empty_file": empty_cert,
                  "verdict": "PASS" if all(k["ok"] for k in kat) else "FAIL"})

    # TC-INT-02: Sentinel's chunked file-hashing path at chunk edges, against Windows
    sizes = [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK + 7]
    rnd = os.urandom(3 * CHUNK + 7)
    files = []
    for n in sizes:
        p = tmp / f"edge_{n}.bin"
        p.write_bytes(rnd[:n])
        files.append(p)
    gfh = get_filehash_many(files)
    edge = []
    for n, p in zip(sizes, files):
        s, size = sha256_file(p)
        c = certutil_sha256(p) if n else None
        edge.append({"bytes": n, "sentinel": s, "get_filehash": gfh[str(p.resolve())], "certutil": c,
                     "ok": s == gfh[str(p.resolve())] and (c is None or c == s) and size == n})
    cases.append({"id": "TC-INT-02", "assertion": "sentinel.hashing.sha256_file equals Windows at chunk edges",
                  "chunk_bytes": CHUNK, "results": edge, "verdict": "PASS" if all(e["ok"] for e in edge) else "FAIL"})

    # TC-INT-03: every sealed file the recorder made
    db = site / "data" / "sentinel.db"
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    segs = c.execute("SELECT segment_id, rel_path, sha256, size_bytes, framehash_rel_path, framehash_sha256, state "
                     "FROM segments WHERE state IN ('FINALIZED','INTERRUPTED','CORRUPT') ORDER BY rowid").fetchall()
    sealed = []
    for s in segs:
        sealed.append((site / "spool" / s["rel_path"], s["sha256"], s["size_bytes"], "recording"))
        if s["framehash_rel_path"]:
            sealed.append((site / "spool" / s["framehash_rel_path"], s["framehash_sha256"], None, "per-picture list"))
    gfh = get_filehash_many([p for p, *_ in sealed])
    rows = []
    for p, logged, size, kind in sealed:
        g = gfh[str(p.resolve())]
        ct = certutil_sha256(p)
        rows.append({"file": p.relative_to(site).as_posix(), "kind": kind, "logged": logged, "get_filehash": g,
                     "certutil": ct, "size_ok": size is None or p.stat().st_size == size,
                     "ok": g == logged == ct and (size is None or p.stat().st_size == size)})
    n_ok = sum(r["ok"] for r in rows)
    cases.append({"id": "TC-INT-03", "assertion": "logged SHA-256 of 100 % of sealed files = Get-FileHash = certutil",
                  "files": len(rows), "matching": n_ok, "results": rows,
                  "verdict": "PASS" if rows and n_ok == len(rows) else "FAIL"})

    # TC-INT-04: archive copies and review-export items as logged
    arch = c.execute("SELECT path, sha256, size_bytes FROM archive_copies WHERE state='VERIFIED'").fetchall()
    items = c.execute("SELECT dest_rel_path, sha256 FROM export_items WHERE state='VERIFIED'").fetchall()
    c.close()
    targets = [(site / "archive_A" / r["path"], r["sha256"], "archive copy") for r in arch] + \
              [(site / "review" / r["dest_rel_path"], r["sha256"], "review export item") for r in items]
    gfh = get_filehash_many([p for p, *_ in targets])
    rows4 = [{"file": p.relative_to(site).as_posix(), "kind": k, "logged": logged,
              "get_filehash": gfh.get(str(p.resolve())), "ok": gfh.get(str(p.resolve())) == logged}
             for p, logged, k in targets]
    n4 = sum(r["ok"] for r in rows4)
    cases.append({"id": "TC-INT-04", "assertion": "logged SHA-256 of 100 % of verified archive copies and export items "
                  "= Get-FileHash", "files": len(rows4), "matching": n4, "results": rows4,
                  "verdict": "PASS" if rows4 and n4 == len(rows4) else "FAIL"})

    # TC-INT-05 / 06: changes on copies of the recordings
    one_bit, same = [], []
    # (first run 2026-12-12: copies of different runs' seg_000000.ts had the same name and overwrote each other;
    # each copy now carries its file's index, so it is compared with its own logged value)
    for idx, (p, logged, size, kind) in enumerate(sealed):
        if kind != "recording":
            continue
        for bit in range(8):
            q = tmp / f"f{idx:02d}_bit{bit}_{p.name}"
            shutil.copyfile(p, q)
            flip_bit(q, at=min(1000 + bit * 997, q.stat().st_size - 1), bit=bit)
            one_bit.append((q, logged))
        q = tmp / f"f{idx:02d}_same_{p.name}"
        shutil.copyfile(p, q)
        same_size_change(q, at=2000, n=188)
        same.append((q, logged, size))
    gfh = get_filehash_many([q for q, _ in one_bit] + [q for q, *_ in same])
    r5 = [{"file": q.name, "logged": logged, "get_filehash": gfh[str(q.resolve())], "certutil": certutil_sha256(q),
           "detected": gfh[str(q.resolve())] != logged} for q, logged in one_bit]
    for r in r5:
        r["detected"] = r["detected"] and r["certutil"] != r["logged"]
    cases.append({"id": "TC-INT-05", "assertion": "a one-bit change is detected in 100 % of cases",
                  "changes": len(r5), "detected": sum(r["detected"] for r in r5), "results": r5,
                  "verdict": "PASS" if r5 and all(r["detected"] for r in r5) else "FAIL"})
    r6 = [{"file": q.name, "size_unchanged": q.stat().st_size == size, "logged": logged,
           "get_filehash": gfh[str(q.resolve())], "certutil": certutil_sha256(q)} for q, logged, size in same]
    for r in r6:
        r["detected"] = r["get_filehash"] != r["logged"] and r["certutil"] != r["logged"]
    cases.append({"id": "TC-INT-06", "assertion": "a same-size change is detected in 100 % of cases",
                  "changes": len(r6), "detected": sum(r["detected"] for r in r6),
                  "all_sizes_unchanged": all(r["size_unchanged"] for r in r6), "results": r6,
                  "verdict": "PASS" if r6 and all(r["detected"] and r["size_unchanged"] for r in r6) else "FAIL"})
    shutil.rmtree(tmp, ignore_errors=True)
    write_json(RESULTS / "tc_int_results.json", {"environment": env_record(), "cases": cases})
    for cs in cases:
        print(cs["id"], cs["verdict"], {k: v for k, v in cs.items() if k in ("files", "matching", "changes", "detected")})
    return 0


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
