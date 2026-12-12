"""Per run: run end reasons, between-run gaps (reason, length), the camera's freeze length, pictures sent but not stored."""
import json, sys
from pathlib import Path
out = Path(sys.argv[1])
for p in sorted((out / "runs").glob("*.json")):
    d = json.loads(p.read_text("utf-8"))
    led = d["ledger"]
    ends = [(r["end_reason"], round(r["last_stream_time_s"] or 0, 1)) for r in led["runs"]]
    gaps = [(g["reason"], round(g["duration_s"] or -1, 2)) for g in led.get("gaps", []) if g["kind"] == "between_runs"]
    ev = d["camera"]["events"]
    fz = [e["t"] for e in ev if e.get("cmd") in ("freeze", "resume")]
    frozen = round(fz[1] - fz[0], 2) if len(fz) == 2 else None
    acc = d["accounting"]
    warn = sorted({w for f in d["files"] for w in f["warnings"]})
    print(f"{d['run']}: verdicts={ {k: v for k, v in d['verdicts'].items() if v != 'PASS'} or 'all PASS'} runs={ends} "
          f"gaps={gaps} frozen={frozen}s sent_not_stored={len(acc['missing_sent_not_stored'])} file_warnings={warn}")
