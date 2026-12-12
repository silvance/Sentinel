"""TC-AUD-14: the recording log's start time of every file against the camera's own time of that file's first
picture (the documentation: "times in the recording log are those of the pictures").

The first picture of each file is decoded and its second number read from the picture (testcam /
rtsp_l16_camera marker); the camera sent picture 15 N + j at t0 + N + j/15 (its own schedule).

    python validation/tests/audio/labels.py <work folder> <results folder>
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import audlib as A


def first_picture(path: Path) -> tuple[float, bool, int] | None:
    cp = A.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-frames:v", "16",
                "-fps_mode", "passthrough", "-vf", "scale=24:8:flags=area,format=gray", "-f", "rawvideo", "-"])
    raw = cp.stdout
    if len(raw) < 192:
        return None
    pts = A.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#16", "-show_entries",
                 "frame=pts_time", "-of", "csv=p=0", str(path)]).stdout.decode().split()
    marks = []
    for k in range(min(len(raw) // 192, len(pts))):
        f = raw[k * 192:(k + 1) * 192]
        flash = sum(f[0:96]) / 96 > 128
        bits = sum(1 << b for b in range(12) if sum(f[r * 24 + 2 * b + c] for r in range(4, 8) for c in (0, 1)) / 8 > 128)
        marks.append((float(pts[k].split(",")[0]), flash, bits))
    # second number of the first picture: the counter is valid on every picture of that second
    p0, _, n0 = marks[0]
    # pictures before the first flash in this file belong to second n0; position within the second from the
    # next flash (pictures are 1/15 s apart)
    nxt = next((m for m in marks if m[1]), None)
    if nxt is None:
        return None
    frac = 1.0 - (nxt[0] - p0) if nxt[0] > p0 + 1e-6 else 0.0
    return p0, nxt[2] - (1 if nxt[0] > p0 + 1e-6 else 0), frac


def main(work: Path, results: Path) -> int:
    out = {}
    for rj in sorted((results / "raw").glob("run_*.json")):
        d = json.loads(rj.read_text("utf-8"))
        rec = d["recording"]
        name = rec["name"]
        rundir = work / name
        if not rundir.exists():
            continue
        t0 = (rec.get("camera_log") or {}).get("t0_unix") or rec.get("camera_t0_unix")
        spool = next((rundir / "rec").glob("spool"), None)
        rows = []
        for s in rec["segments"]:
            if s["state"] not in ("FINALIZED", "INTERRUPTED") or not s["start_utc"]:
                continue
            fp = first_picture(spool / s["rel_path"])
            if fp is None:
                continue
            pts, second, frac = fp
            cam = t0 + second + frac
            st = datetime.fromisoformat(s["start_utc"].replace("Z", "+00:00")).timestamp()
            rows.append({"run_id": s["run_id"], "seq": s["seq"], "start_utc": s["start_utc"],
                         "duration_s": s["duration_s"], "first_picture_second": second,
                         "first_picture_frac_s": round(frac, 4),
                         "label_minus_camera_ms": round((st - cam) * 1000, 1)})
        out[name] = rows
        print(name, [(r["seq"], r["label_minus_camera_ms"]) for r in rows])
    (results / "time_labels.json").write_text(json.dumps(out, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))
