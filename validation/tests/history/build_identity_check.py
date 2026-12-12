#!/usr/bin/env python3
"""Which Sentinel build is this program folder? (docs/11 G5: 0.3.18-0.3.28 were installed without a signature
check; the recording log names only the version string, not a build hash, before 0.3.33.)

    python build_identity_check.py <program folder> <release.json> [<release.json> ...] [--json out.json]

For each release.json (releases/<version>/release.json, kept by the developer for every build) the SHA-256 of
every file it lists is compared with the file in the program folder, and files in the folder that it does not
list are named (code files among them are the ones that matter: .exe .dll .pyd .pth .py .zip). Standard library
only; reads only.

What it shows: whether the folder's files are byte-identical to the build that the release record describes. What
it does not show: who made that build (the release record is the developer's own; without a signature it proves
completeness and identity with the record, not origin), or that this folder is the one that ran on a given day.

Exit status: 0 = the folder matches exactly one of the given releases; 1 = no exact match; 3 = cannot read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

CODE = {".exe", ".dll", ".pyd", ".pth", ".py", ".pyc", ".zip", ".ps1", ".cmd", ".bat"}


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def compare(folder: Path, release: Path) -> dict:
    rec = json.loads(release.read_text("utf-8"))
    listed = {k.replace("\\", "/"): v.lower() for k, v in rec["files"].items()}
    present = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
    missing = sorted(k for k in listed if k not in present)
    changed = sorted(k for k in listed if k in present and sha256(folder / k) != listed[k])
    extra = sorted(present - set(listed))
    return {"release": str(release), "version": rec.get("version"), "git_commit": rec.get("git_commit"),
            "files_listed": len(listed), "missing": missing, "changed": changed, "unlisted": extra,
            "unlisted_code": [e for e in extra if Path(e).suffix.lower() in CODE],
            "exact_match": not missing and not changed and not [e for e in extra if Path(e).suffix.lower() in CODE]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("releases", nargs="+")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    folder = Path(a.folder)
    if not folder.is_dir():
        print(f"not a folder: {folder}", file=sys.stderr)
        return 3
    results = [compare(folder, Path(r)) for r in a.releases]
    for r in results:
        print(f"{r['version']} ({(r['git_commit'] or '')[:7]}): {'EXACT MATCH' if r['exact_match'] else 'no match'}"
              f" - {r['files_listed']} listed, {len(r['missing'])} missing, {len(r['changed'])} changed, "
              f"{len(r['unlisted'])} unlisted ({len(r['unlisted_code'])} code)")
        for k in ("changed", "missing", "unlisted_code"):
            for f in r[k][:20]:
                print(f"   {k}: {f}")
    if a.json:
        Path(a.json).write_text(json.dumps(results, indent=1), "utf-8")
    return 0 if sum(r["exact_match"] for r in results) == 1 else 1


if __name__ == "__main__":
    sys.exit(main())
