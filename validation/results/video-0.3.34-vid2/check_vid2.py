"""F-VID-2 re-run check: are the pictures that decode to concealed content now named by Sentinel?

Usage, from the repository root, after record_cases.py and analyze.py (validation/tests/video/):
    python validation/results/video-0.3.34-vid2/check_vid2.py WORKDIR ANALYZED_DIR OUT.json

Standard library only. The ground truth is analyze.py's per-picture table (ANALYZED_DIR/pictures/<run>.csv):
a picture is concealed if its decoded content (system FFmpeg) or Sentinel's per-picture hash differs from
Python's ground truth (TC-VID-01 / TC-VID-03). What Sentinel says is read from its recording log, read-only:
the segment warning ``pictures_without_reference``, ``validation_detail.without_reference`` (lines of the
per-picture list, UTC times) and the log entry ``pictures_without_reference``.

Per run it checks:
* every concealed picture is named, by file and line (k), and nothing else is named (files are matched by
  their place in run order, as analyze.py lists them);
* each named picture's assigned time (TC-TIME-01 formula, analyze.py) lies inside the range Sentinel gives;
* every file that names pictures has the warning and one log entry.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def utc(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


def check_run(rdir: Path, pictures_csv: Path) -> dict:
    db = sqlite3.connect(f"file:{(rdir / 'data' / 'sentinel.db').as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    order = {r["run_id"]: i for i, r in enumerate(db.execute("SELECT run_id FROM recording_runs ORDER BY launched_utc"))}
    segs = sorted((dict(r) for r in db.execute("SELECT * FROM segments")), key=lambda s: (order[s["run_id"]], s["seq"]))
    events = [dict(r) for r in db.execute("SELECT message, detail FROM events WHERE code='pictures_without_reference'")]
    db.close()
    # analyze.py lists the pictures file by file in this same order (recording run, then file), each file's pictures
    # from k = 0: the n-th file of its table is the n-th recording file here.
    pics = list(csv.DictReader(pictures_csv.open(encoding="utf-8")))
    nth = -1
    for p in pics:
        if p["k"] == "0":
            nth += 1
        p["file_n"] = nth
    if nth + 1 != len(segs):
        raise SystemExit(f"{rdir.name}: {nth + 1} files in the picture table, {len(segs)} in the recording log")
    concealed = {(p["file_n"], int(p["k"])): p for p in pics
                 if p["decoded_sha_ok"] != "True" or p["sidecar_ok"] not in ("True", "")}
    named: dict[tuple[int, int], dict] = {}
    warned: list[str] = []
    ranges_out: list[dict] = []
    for n, s in enumerate(segs):
        name = s["rel_path"].split("/")[-1]
        if "pictures_without_reference" in json.loads(s["warnings"] or "[]"):
            warned.append(name)
        for r in json.loads(s["validation_detail"] or "{}").get("without_reference") or []:
            ranges_out.append({"file_n": n, "file": name, "why": r["why"], "pictures": r["pictures"],
                               "lines": r["positions"], "from_utc": r.get("from_utc"), "to_utc": r.get("to_utc"),
                               "approximate": r.get("approximate", False)})
            for k in r["positions"]:
                named[(n, k)] = r
    times_ok = [utc(named[key]["from_utc"]) - 1e-6 <= utc(p["assigned_utc"]) < utc(named[key]["to_utc"])
                for key, p in concealed.items() if key in named]
    missed = sorted(set(concealed) - set(named))
    extra = sorted(set(named) - set(concealed))
    out = {
        "run": rdir.name,
        "concealed_pictures": [{"file_n": n, "file": segs[n]["rel_path"].split("/")[-1], "line_k": k,
                                "frame_index": int(concealed[(n, k)]["index"]),
                                "assigned_utc": concealed[(n, k)]["assigned_utc"],
                                "send_utc": concealed[(n, k)]["send_utc"]} for n, k in sorted(concealed)],
        "named_ranges": ranges_out,
        "files_with_warning": warned,
        "log_entries": [{"message": e["message"], "detail": json.loads(e["detail"] or "{}")} for e in events],
        "concealed_not_named": [list(x) for x in missed],
        "named_not_concealed": [list(x) for x in extra],
        "times_inside_named_range": all(times_ok) if times_ok else None,
    }
    files_named = {r["file_n"] for r in ranges_out}
    out["verdict"] = "PASS" if (not missed and not extra and all(times_ok)
                                and len(events) == len(warned) == len(files_named)) else "FAIL"
    return out


def main() -> int:
    work, analyzed, dest = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    results = []
    for rdir in sorted((work / "runs").iterdir()):
        csvp = analyzed / "pictures" / f"{rdir.name}.csv"
        if not csvp.exists():
            continue
        r = check_run(rdir, csvp)
        results.append(r)
        print(f"{r['run']}: {r['verdict']}  concealed={len(r['concealed_pictures'])} "
              f"named={sum(x['pictures'] for x in r['named_ranges'])} "
              f"lines={[(x['file'], x['lines']) for x in r['named_ranges']]} times_ok={r['times_inside_named_range']}")
    dest.write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0 if all(r["verdict"] == "PASS" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
