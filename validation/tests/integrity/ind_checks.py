"""Independence evaluation of tools/sentinel_verify.py: measurable parts (validation/results/independence/REPORT.md).

    PYTHONPATH="src;tests;tests/unit;tests/integration" python validation/tests/integrity/ind_checks.py <work folder>

<work>/site from make_site.py. What it measures:
IND-01  what the verifier imports (all standard library?) and what it shares with Sentinel at run time
        (interpreter, OpenSSL behind hashlib, the SQLite library).
IND-02  which format tables the verifier holds are IDENTICAL to Sentinel's code (copied) - covered tables/columns,
        sealed states, kinds, transition column sets.
IND-03  common mode, concrete: a review MP4 re-timed by remux (-itsscale 2: plays at half speed, pictures
        untouched). EXPECTED before the run: Sentinel's own content hash (sentinel.media.videohash) and the verifier's
        `frames` both report the pictures unchanged (the per-picture hash covers decoded pixels, not timing); ffprobe
        shows the duration changed. Both agree; for a question about timing both are uninformative.
IND-04  common mode, concrete: a row of an UNCOVERED table edited in the log (export_items.sha256 of an exported
        MP4, docs/12 5.1 "Other tables (exports, drives, settings) are not covered"). EXPECTED: Sentinel INTACT and the
        verifier CONSISTENT.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import shutil
import sqlite3
import ssl
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import REPO, TOOL, copytree, env_record, scrub, sentinel_ledger_cli, ssum, verifier, vsum  # noqa: E402

from sentinel import ledgerchain as lc  # noqa: E402

OUT = REPO / "validation" / "results" / "independence"


def tool_module():
    spec = importlib.util.spec_from_file_location("sv_under_test", TOOL)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run(work: Path) -> int:
    res: dict = {"environment": env_record()}
    # IND-01
    tree = ast.parse(TOOL.read_text("utf-8"))
    mods = sorted({(a.name if isinstance(n, ast.Import) else n.module).split(".")[0]
                   for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                   for a in (n.names if isinstance(n, ast.Import) else [n])})
    res["IND-01"] = {"imports": mods, "all_stdlib": all(m in sys.stdlib_module_names or m == "__future__" for m in mods),
                     "imports_sentinel": "sentinel" in mods,
                     "shared_at_run_time": {"python": sys.version.split()[0], "hashlib_backend": ssl.OPENSSL_VERSION,
                                            "sqlite_library": sqlite3.sqlite_version,
                                            "json_string_escaping": "both use the json module's C encoder "
                                            "(Sentinel: json.encoder.encode_basestring; verifier: json.dumps "
                                            "ensure_ascii=False)",
                                            "number_digits": "both take the shortest round-trip digits from Python "
                                            "repr(float)",
                                            "picture_decoding": "both run FFmpeg (-f framehash -hash sha256)"}}
    # IND-02
    v = tool_module()
    same = {
        "covered_tables_and_columns": {t: (v.COVERED[t][0], tuple(v.COVERED[t][1])) == (pk, tuple(cols))
                                       for t, (pk, cols) in lc.COVERED.items()} | {
            "same_table_set": set(v.COVERED) == set(lc.COVERED)},
        "sealed_states": set(v.SEALED) == set(lc.TERMINAL),
        "kinds": (set(v.ROW_KINDS) | set(v.LOG_KINDS)) == set(lc.VALID_KINDS),
        "log_kinds": set(v.LOG_KINDS) == set(lc.STRUCTURAL_KINDS),
        "segment_write_once": set(v.SEG_WRITE_ONCE) == set(lc.SEGMENT_WRITE_ONCE),
        "set_once_rules": {t: (set(v.SET_ONCE[t][0]) == set(once),
                               {k: set(x) for k, x in v.SET_ONCE[t][1].items()} == {k: set(x) for k, x in moves.items()})
                           for t, (once, moves) in lc._SET_ONCE_RULES.items()},
        "later_tables": set(v.LATER_TABLES) == set(lc._LATER_TABLES),
        "verifier_has_per_table_kind_list (docs/12 8.2)": hasattr(v, "TABLE_KINDS"),
        "verifier_has_snapshot_shape_check (docs/12 8.10)": "data_problem" in TOOL.read_text("utf-8"),
    }
    res["IND-02"] = same

    # IND-03: re-timed MP4
    site = work / "site"
    tmp = work / "ind_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    review = site / "review"
    doc = json.loads(next(review.glob("Manifests/*/Export_Manifest.json")).read_text("utf-8"))
    files = {f["path"]: f for f in doc["files"]}
    d = doc["derivatives"][0]
    lists = [review / files[s["original_path"]]["framehash_path"] for s in d["sources"]]
    src = review / d["path"]
    out = tmp / "retimed.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-itsscale", "2", "-i", str(src), "-c", "copy",
                    str(out)], check=True, capture_output=True)

    def duration(p: Path) -> float:
        return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                     str(p)], capture_output=True, text=True).stdout.strip())
    from sentinel.media.videohash import compute_content_hash
    s_orig = compute_content_hash(src)
    s_new = compute_content_hash(out)
    vf = verifier("frames", out, *lists)
    res["IND-03"] = {"mp4": d["path"], "duration_original_s": duration(src), "duration_retimed_s": duration(out),
                     "sentinel_content_sha256_original": s_orig.sha256, "sentinel_content_sha256_retimed": s_new.sha256,
                     "sentinel_says_pictures_unchanged": s_orig.sha256 == s_new.sha256,
                     "verifier_frames": {"result": vf["result"], "differing": vf.get("differing")},
                     "manifest_content_sha256": d["content_sha256"],
                     "expected": "both report the pictures unchanged; duration changed",
                     "verdict": "OBSERVED" if (s_orig.sha256 == s_new.sha256 and vf["result"] == "CONSISTENT"
                                               and abs(duration(out) - duration(src)) > 1) else "NOT OBSERVED"}
    # IND-04: uncovered table edited
    case = copytree(site, tmp / "case")
    text = (site / "sentinel.toml").read_text("utf-8").replace(str(site).replace("\\", "\\\\"),
                                                               str(case).replace("\\", "\\\\"))
    (case / "sentinel.toml").write_text(text, "utf-8")
    c = sqlite3.connect(case / "data" / "sentinel.db")
    c.execute("UPDATE export_items SET sha256=? WHERE dest_rel_path LIKE '%.mp4'", ("ee" * 32,))
    n = c.total_changes
    c.commit()
    c.close()
    s = sentinel_ledger_cli(case / "sentinel.toml", no_local=True)
    vv = verifier("ledger", case / "data" / "sentinel.db", "--no-local-anchors")
    res["IND-04"] = {"rows_changed": n, "sentinel": ssum(s), "verifier": vsum(vv),
                     "expected": "Sentinel INTACT, verifier CONSISTENT (uncovered table; documented)",
                     "verdict": "OBSERVED" if s["result"] == "INTACT" and vv["result"] == "CONSISTENT" else "NOT OBSERVED"}
    shutil.rmtree(tmp, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ind_checks_results.json").write_text(scrub(json.dumps(res, indent=2, default=str)) + "\n", "utf-8")
    print(scrub(json.dumps({k: res[k] for k in ("IND-01", "IND-02")}, indent=1, default=str))[:3000])
    print("IND-03", res["IND-03"]["verdict"], res["IND-03"]["duration_original_s"], res["IND-03"]["duration_retimed_s"])
    print("IND-04", res["IND-04"]["verdict"])
    return 0


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
