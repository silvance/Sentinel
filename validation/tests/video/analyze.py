"""Check the recordings made by record_cases.py against the ground truth (TC-VID-01..06, TC-TIME-01).

Usage, from the worktree root:
    python validation/tests/video/analyze.py WORKDIR OUTDIR [--ffmpeg PATH]

Independent of Sentinel: the recording log is read with the standard library's sqlite3 (read-only); stored
files are demuxed by tsparse.py (no FFmpeg) for coded pictures and PTS, and decoded by the SYSTEM FFmpeg
(gyan.dev full build, not the bundled build the recorder used) to raw pictures, which are hashed here in
Python and identified by their barcode. Sentinel's sidecars were made by the bundled FFmpeg.

Writes OUTDIR/pictures/<run>.csv (one row per stored picture), OUTDIR/runs/<run>.json (ledger extract and every
check), and OUTDIR/summary.json.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import sqlite3
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refstream  # noqa: E402
import tsparse  # noqa: E402

PLANNED = {"scheduled_pause", "motion_idle"}
TIME_FLAGS = {"time_correction_limited", "time_correction_held", "lead_in_unverified"}
TOL = 0.5


def utc(s: str | None) -> float | None:
    if s is None:
        return None
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


def iso(t: float | None) -> str | None:
    if t is None:
        return None
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


_HOME = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\"' ]+", re.I)


def scrub(v):  # noqa: ANN001, ANN201
    if isinstance(v, str):
        return _HOME.sub("<home>", v)
    if isinstance(v, dict):
        return {k: (None if k == "host" else scrub(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [scrub(x) for x in v]
    return v


def rows(db: Path, sql: str) -> list[dict]:
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql)]
    finally:
        c.close()


def read_sidecar(p: Path) -> list[tuple[int, str]]:
    out = []
    for line in p.read_text("ascii").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split(",")]
        out.append((int(parts[2]), parts[5].removeprefix("SHA256=")))
    return out


def stats(v: list[float]) -> dict:
    if not v:
        return {"n": 0}
    return {"n": len(v), "min": min(v), "max": max(v), "mean": statistics.fmean(v),
            "median": statistics.median(v), "stdev": statistics.pstdev(v), "max_abs": max(abs(x) for x in v)}


def analyze_run(rdir: Path, truth: dict, ffmpeg: str, outdir: Path) -> dict:
    name = rdir.name
    meta = json.loads((rdir / "meta.json").read_text("utf-8"))
    cam = json.loads((rdir / "camera.json").read_text("utf-8"))
    db = rdir / "data" / "sentinel.db"
    spool = rdir / "spool"
    T = truth["truth_sha256"]
    coded = truth["coded"]
    runs = rows(db, "SELECT * FROM recording_runs ORDER BY launched_utc")
    segs = rows(db, "SELECT * FROM segments ORDER BY rowid")
    gaps = rows(db, "SELECT * FROM recording_gaps ORDER BY gap_id")
    events = rows(db, "SELECT event_id, ts_utc, severity, category, code, message FROM events ORDER BY event_id")
    run_order = {r["run_id"]: i for i, r in enumerate(runs)}
    segs.sort(key=lambda s: (run_order[s["run_id"]], s["seq"]))

    # ---- camera log: what was sent, to which connection, when
    sends: dict[tuple[int, int], float] = {}
    send_unc: list[float] = []
    for f, c, tb, ta, _n in cam["sends"]:
        sends[(f, c)] = ta
        send_unc.append(ta - tb)
    sent_by_client: dict[int, list[int]] = {}
    for f, c, *_ in cam["sends"]:
        sent_by_client.setdefault(c, []).append(f)
    due = {f: (t, st) for f, t, st in cam["due"]}
    clients = cam["clients"]
    # recording run -> camera connection: first connection opened after the run was launched (and before the next)
    run_client: dict[str, int | None] = {}
    for i, r in enumerate(runs):
        lo = utc(r["launched_utc"]) - 0.05
        hi = utc(runs[i + 1]["launched_utc"]) - 0.05 if i + 1 < len(runs) else float("inf")
        cands = [c["client"] for c in clients if lo <= c["connected"] < hi]
        run_client[r["run_id"]] = cands[0] if cands else None

    pics: list[dict] = []
    files: list[dict] = []
    fails: dict[str, list] = {k: [] for k in ("VID01", "VID02", "VID03", "VID04", "VID05", "VID06", "TIME01")}
    run_by_id = {r["run_id"]: r for r in runs}
    # per-run pts offset (docs/03 §4.2: segment 1 first PTS - its listed start)
    run_pts_offset: dict[str, float | None] = {}
    parsed: dict[str, tsparse.TsInfo] = {}
    for s in segs:
        p = spool / s["rel_path"]
        parsed[s["segment_id"]] = tsparse.parse_file(p) if p.exists() else None
    for r in runs:
        rs = [s for s in segs if s["run_id"] == r["run_id"]]
        ref = next((s for s in rs if s["seq"] == 1), rs[0] if rs else None)
        info = parsed.get(ref["segment_id"]) if ref else None
        run_pts_offset[r["run_id"]] = (info.pes[0].pts / 90000 - ref["stream_start_s"]) \
            if info and info.pes and ref["stream_start_s"] is not None else None

    # ---- phase 1: decode every stored file once; read barcodes; hash decoded pictures
    coded_by_pts = {c["pts"]: c["index"] for c in coded}
    coded_by_es = {c["es_sha256"]: c["index"] for c in coded}
    per_file: dict[str, tuple] = {}
    run_offsets: dict[str, set] = {}
    for s in segs:
        p = spool / s["rel_path"]
        if not p.exists():
            continue
        info = parsed[s["segment_id"]]
        dec = refstream.decode_raw(p, ffmpeg)
        bcs = [refstream.read_barcode(fr) for fr in dec]
        hs = [hashlib.sha256(fr).hexdigest() for fr in dec]
        per_file[s["segment_id"]] = (info, bcs, hs)
        for k, (idx, ok) in enumerate(bcs):
            if ok and 0 <= idx < len(coded) and k < len(info.pes) and hs[k] == T[idx]:
                run_offsets.setdefault(s["run_id"], set()).add(coded[idx]["pts"] - info.pes[k].pts)
    # Identity of a picture: its barcode when the barcode's check bits are valid AND the picture equals the
    # truth; otherwise (a picture that did not decode to the reference) its PTS, mapped to the reference with
    # the run's constant PTS offset (measured from the pictures identified by barcode). The coded-picture hash
    # lookup is recorded as a third, independent cross-check.
    offsets_report = {rid: sorted(v) for rid, v in run_offsets.items()}

    for s in segs:
        p = spool / s["rel_path"]
        run = run_by_id[s["run_id"]]
        fi = {"run_id": s["run_id"], "seq": s["seq"], "state": s["state"], "file": s["rel_path"].split("/")[-1],
              "exists": p.exists(), "start_utc": s["start_utc"], "end_utc": s["end_utc"],
              "warnings": json.loads(s["warnings"] or "[]"), "clock_anomaly": s["clock_anomaly"],
              "ledger_packet_count": s["packet_count"], "ledger_decoded_frame_count": s["decoded_frame_count"],
              "sha256_file_ledger": s["sha256"]}
        files.append(fi)
        if not p.exists():
            fails["VID01"].append({"file": fi["file"], "problem": "file missing"})
            continue
        data = p.read_bytes()
        fi["sha256_file_python"] = hashlib.sha256(data).hexdigest()
        fi["sha256_file_match"] = fi["sha256_file_python"] == s["sha256"]
        info, bcs, hs = per_file[s["segment_id"]]
        side = read_sidecar(spool / s["framehash_rel_path"]) if s["framehash_rel_path"] else None
        fi.update(pes=len(info.pes), decoded=len(hs), sidecar_lines=None if side is None else len(side),
                  ts_cc_errors=info.cc_errors)
        if len(info.pes) != len(hs):
            fails["VID01"].append({"file": fi["file"], "problem": f"{len(info.pes)} coded vs {len(hs)} decoded"})
        if side is None:
            fails["VID03"].append({"file": fi["file"], "problem": "no sidecar"})
        elif len(side) != len(hs):
            fails["VID03"].append({"file": fi["file"], "problem": f"sidecar {len(side)} lines vs {len(hs)} decoded"})
        first_pts = info.pes[0].pts if info.pes else None
        start = utc(s["start_utc"])
        brk, shift = run["timeline_break_stream_s"], run["timeline_shift_s"]
        off = run_pts_offset[s["run_id"]]
        offs = run_offsets.get(s["run_id"], set())
        client = run_client[s["run_id"]]
        flagged = bool(s["clock_anomaly"]) or bool(TIME_FLAGS & set(fi["warnings"]))
        errs = []
        for k, h in enumerate(hs):
            bidx, ok = bcs[k]
            pe = info.pes[k] if k < len(info.pes) else None
            truth_ok = ok and 0 <= bidx < len(T) and h == T[bidx]
            if truth_ok:
                idx, src = bidx, "barcode"
            elif pe is not None and len(offs) == 1 and (pe.pts + next(iter(offs))) in coded_by_pts:
                idx, src = coded_by_pts[pe.pts + next(iter(offs))], "pts"
            else:
                idx, src = None, "unknown"
            pic = {"run": name, "run_id": s["run_id"], "seq": s["seq"], "k": k, "index": idx, "identity": src,
                   "barcode_read": bidx, "barcode_ok": ok, "decoded_sha_ok": truth_ok,
                   "index_by_coded_hash": coded_by_es.get(pe.sha256) if pe else None}
            if not truth_ok:
                fails["VID01"].append({"file": fi["file"], "k": k, "index": idx, "identity": src,
                                       "barcode_read": bidx, "barcode_ok": ok,
                                       "index_by_coded_hash": pic["index_by_coded_hash"]})
            es_ok = bool(pe and idx is not None and pe.sha256 == coded[idx]["es_sha256"])
            pic["coded_sha_ok"] = es_ok
            if not es_ok:
                fails["VID02"].append({"file": fi["file"], "k": k, "index": idx})
            if side is not None and k < len(side):
                sc_ok = idx is not None and side[k][1] == T[idx]
                pic["sidecar_ok"] = sc_ok
                pic["sidecar_equals_check_decoder"] = side[k][1] == h
                if not sc_ok:
                    fails["VID03"].append({"file": fi["file"], "k": k, "index": idx, "sidecar": side[k][1],
                                           "sidecar_equals_check_decoder": side[k][1] == h})
            else:
                pic["sidecar_ok"] = None
                pic["sidecar_equals_check_decoder"] = None
            pic["pts"] = pe.pts if pe else None
            pic["ref_pts"] = coded[idx]["pts"] if idx is not None else None
            # ---- time (docs/03 §4.5 step 5)
            if pe is not None and start is not None and first_pts is not None and idx is not None:
                a = start + (pe.pts - first_pts) / 90000
                shifted = False
                if brk is not None and shift and off is not None and s["stream_start_s"] is not None:
                    st = pe.pts / 90000 - off
                    if s["stream_start_s"] < brk < (s["stream_end_s"] or 1e18) and st > brk:
                        a += shift
                        shifted = True
                pic["assigned_utc"] = iso(a)
                pic["shift_applied"] = shifted
                ts = sends.get((idx, client)) if client is not None else None
                if ts is None:
                    cand = [sends[(i2, c2)] for (i2, c2) in sends if i2 == idx]
                    ts = min(cand) if cand else None
                pic["send_utc"] = iso(ts)
                pic["send_t"] = ts
                pic["assigned_t"] = a
                if ts is not None:
                    e = a - ts
                    pic["error_s"] = round(e, 6)
                    errs.append(e)
                    if abs(e) > TOL and not flagged:
                        fails["TIME01"].append({"file": fi["file"], "k": k, "index": idx, "error_s": e})
                else:
                    pic["error_s"] = None
                    fails["VID01"].append({"file": fi["file"], "k": k, "index": idx, "problem": "stored but never sent"})
            pics.append(pic)
        fi["time_error"] = stats(errs)
        fi["time_flagged"] = flagged
        fi["first_index"] = pics[-len(hs)]["index"] if hs else None
        fi["last_index"] = pics[-1]["index"] if hs else None

    # ---- continuity (VID-04) and duplicates (VID-05)
    by_run: dict[str, list[int]] = {}
    for pc in pics:
        if pc["index"] is not None:
            by_run.setdefault(pc["run_id"], []).append(pc["index"])
    for rid, idxs in by_run.items():
        for a, b in zip(idxs, idxs[1:]):
            if a is None or b is None or b != a + 1:
                miss = list(range(a + 1, b)) if (a is not None and b is not None and b > a + 1) else []
                fails["VID04"].append({"run_id": rid, "after": a, "next": b, "missing": len(miss),
                                       "missing_never_sent_by_camera": sum(1 for f in miss if not any(
                                           (f, c) in sends for c in sent_by_client)),
                                       "reordered_or_duplicate": a is not None and b is not None and b <= a})
    for a, b in zip(segs, segs[1:]):
        if a["run_id"] == b["run_id"] and a["end_utc"] and b["start_utc"]:
            dt = utc(b["start_utc"]) - utc(a["end_utc"])
            if abs(dt) > 0.001:
                fails["VID04"].append({"run_id": a["run_id"], "seq": a["seq"], "contiguity_s": dt})
    allidx = [pc["index"] for pc in pics if pc["index"] is not None]
    dups = sorted({i for i in allidx if allidx.count(i) > 1})
    if dups:
        fails["VID05"].append({"duplicated_indices": dups})

    # ---- accounting
    stored = set(allidx)
    sent_any = {f for (f, _c) in sends}
    acc: dict = {"sent_to_recorder": len(sent_any), "stored": len(allidx), "stored_unique": len(stored),
                 "stored_not_sent": sorted(stored - sent_any)}
    per_run = []
    for r in runs:
        rid = r["run_id"]
        idxs = by_run.get(rid, [])
        c = run_client[rid]
        sent = sorted(sent_by_client.get(c, [])) if c is not None else []
        row = {"run_id": rid, "end_reason": r["end_reason"], "client": c, "sent": len(sent), "stored": len(idxs)}
        if idxs:
            row.update(first=min(idxs), last=max(idxs),
                       lost_before_first=[f for f in sent if f < min(idxs)],
                       lost_inside=[f for f in sent if min(idxs) < f < max(idxs) and f not in stored],
                       lost_after_last=[f for f in sent if f > max(idxs)])
        else:
            row.update(first=None, last=None, lost_before_first=sent, lost_inside=[], lost_after_last=[])
        per_run.append(row)
    acc["per_run"] = per_run
    acc["lost_at_startup"] = len(per_run[0]["lost_before_first"]) if per_run else 0
    acc["lost_at_stop"] = len(per_run[-1]["lost_after_last"]) if per_run else 0
    lo, hi = (min(stored), max(stored)) if stored else (0, -1)
    missing = [f for f in range(lo, hi + 1) if f not in stored]
    acc["missing_between_first_and_last"] = len(missing)
    acc["missing_not_sent_by_camera"] = [f for f in missing if f not in sent_any]
    acc["missing_sent_not_stored"] = [f for f in missing if f in sent_any]
    acc["camera_not_sent_status"] = {}
    for f in missing:
        if f not in sent_any:
            stt = due.get(f, (None, "unknown"))[1]
            acc["camera_not_sent_status"][stt] = acc["camera_not_sent_status"].get(stt, 0) + 1
    if any(r["lost_inside"] for r in per_run):
        fails["VID05"].append({"lost_inside_runs": [r["lost_inside"] for r in per_run]})

    # ---- gaps (VID-06)
    gi = [(utc(g["start_utc"]), utc(g["end_utc"]) if g["end_utc"] else float("inf"), g) for g in gaps]
    unplanned = [(a, b, g) for a, b, g in gi if g["reason"] not in PLANNED and a is not None]

    def due_time(f: int) -> float | None:
        cand = [sends[(i2, c2)] for (i2, c2) in sends if i2 == f]
        if cand:
            return min(cand)
        return due.get(f, (None, ""))[0]

    uncovered = []
    for f in missing + (per_run[-1]["lost_after_last"] if per_run else []):
        t = due_time(f)
        if t is None or not any(a - TOL <= t <= b + TOL for a, b, _g in unplanned):
            uncovered.append({"index": f, "due_utc": iso(t)})
    if uncovered:
        fails["VID06"].append({"missing_not_in_unplanned_gap": uncovered[:50], "count": len(uncovered)})
    # (b) overlaps
    ov_seg, ov_assigned, ov_send = [], [], []
    for a, b, g in gi:
        if a is None:
            continue
        for s in segs:
            if not s["start_utc"]:
                continue
            sa, sb = utc(s["start_utc"]), utc(s["end_utc"])
            o = min(sb, b) - max(sa, a)
            if o > 0:
                own = g["kind"] == "within_segment" and s["segment_id"] in (g["prev_segment_id"], g["next_segment_id"])
                ov_seg.append({"gap_id": g["gap_id"], "kind": g["kind"], "reason": g["reason"], "seq": s["seq"],
                               "run_id": s["run_id"], "overlap_s": o if not own else 0.0,
                               "within_own_file_s": o if own else None})
        for pc in pics:
            for key, lst in (("assigned_t", ov_assigned), ("send_t", ov_send)):
                t = pc.get(key)
                if t is not None and a < t < b:
                    lst.append({"gap_id": g["gap_id"], "kind": g["kind"], "reason": g["reason"],
                                "index": pc["index"], "depth_s": min(t - a, b - t)})
    worst = {k: max((x.get("overlap_s", x.get("depth_s", 0)) for x in v), default=0.0)
             for k, v in (("segment_span", ov_seg), ("assigned_picture", ov_assigned), ("send_time", ov_send))}
    for k, v in worst.items():
        if v > TOL:
            fails["VID06"].append({"overlap_kind": k, "max_overlap_s": v})
    # (c) coverage of [first seg start, last seg end]
    timed = [s for s in segs if s["start_utc"] and s["end_utc"]]
    holes = []
    if timed:
        lo_t = min(utc(s["start_utc"]) for s in timed)
        hi_t = max(utc(s["end_utc"]) for s in timed)
        iv = sorted([(utc(s["start_utc"]), utc(s["end_utc"])) for s in timed] + [(a, b) for a, b, _ in gi if a])
        cur = lo_t
        for a, b in iv:
            if a > cur + 1e-6 and a < hi_t:
                holes.append({"from": iso(cur), "to": iso(min(a, hi_t)), "s": min(a, hi_t) - cur})
            cur = max(cur, b)
            if cur >= hi_t:
                break
        if any(hh["s"] > TOL for hh in holes):
            fails["VID06"].append({"coverage_holes_over_0.5s": [hh for hh in holes if hh["s"] > TOL]})
    # (d) outage covered by a non-planned gap
    case = meta["case"]
    if case in ("outage", "freeze", "stall", "stall_defaults"):
        cmd_t = {m["cmd"]: m["t"] for m in meta["marks"] if m["what"] == "camera_cmd"}
        o0 = cmd_t.get("offline", cmd_t.get("freeze"))
        o1 = cmd_t.get("online", cmd_t.get("resume"))
        cover = [g for a, b, g in unplanned if a <= o0 + TOL and b >= o1 - TOL]
        acc["outage_wall"] = {"from": iso(o0), "to": iso(o1), "s": o1 - o0}
        acc["outage_gaps"] = [{"gap_id": g["gap_id"], "kind": g["kind"], "reason": g["reason"],
                               "start_utc": g["start_utc"], "end_utc": g["end_utc"], "duration_s": g["duration_s"]}
                              for a, b, g in unplanned if b > o0 - 5 and a < o1 + 30]
        if not cover:
            fails["VID06"].append({"outage_not_covered_by_one_unplanned_gap": True})

    # ---- time summary
    errs = [pc["error_s"] for pc in pics if pc.get("error_s") is not None]
    time_summary = stats(errs)
    time_summary["exceed_0.5"] = sum(1 for e in errs if abs(e) > TOL)
    time_summary["per_file"] = [{"run_id": f["run_id"][-8:], "seq": f["seq"], **{k: (round(v, 4) if isinstance(v, float) else v)
                                 for k, v in f["time_error"].items()}, "flagged": f["time_flagged"],
                                 "warnings": f["warnings"]} for f in files]

    res = {"run": name, "case": case, "rep": meta["rep"], "cpu_load_before": meta.get("cpu_load_before"),
           "cpu_load_during": meta.get("cpu_load_during"), "chain_ok_final": meta.get("chain_ok_final"),
           "chain_verified_after_stop": meta.get("chain_verified_after_stop"),
           "content_hash_completed_after_stop": len(meta.get("content_hash_completed_after_stop", [])),
           "send_write_duration_s": stats(send_unc),
           "verdicts": {k: ("FAIL" if v else "PASS") for k, v in fails.items()},
           "failures": fails, "accounting": acc, "time": time_summary,
           "overlaps": {"worst": worst, "segment_span": ov_seg, "assigned_picture": ov_assigned[:20],
                        "send_time": ov_send[:20]},
           "coverage_holes": holes, "files": files, "pts_offset_ref_minus_stored": offsets_report,
           "identity_sources": {src: sum(1 for pc in pics if pc["identity"] == src) for src in ("barcode", "pts", "unknown")},
           "sidecar_equals_check_decoder": [sum(1 for pc in pics if pc["sidecar_equals_check_decoder"]),
                                            sum(1 for pc in pics if pc["sidecar_equals_check_decoder"] is not None)],
           "ledger": {"runs": runs, "gaps": gaps, "segments": [{k: s[k] for k in (
               "run_id", "seq", "state", "stream_start_s", "stream_end_s", "start_utc", "end_utc", "duration_s",
               "observed_closed_utc", "packet_count", "decoded_frame_count", "warnings", "clock_anomaly",
               "time_correction_start_s", "time_correction_end_s", "content_hash_method", "sha256",
               "content_sha256", "framehash_sha256")} for s in segs],
                      "events": [e for e in events if e["severity"] != "info" or e["code"] in (
                          "camera_connected", "recording_started", "timeline_discontinuity", "gap_opened")]},
           "camera": {"events": cam["events"], "clients": clients},
           "meta": meta}
    if any(f["sidecar_lines"] is None for f in files if f.get("exists")):
        res["verdicts"]["VID03"] = "FAIL" if fails["VID03"] and any("k" in x for x in fails["VID03"]) else "PARTIAL"
    (outdir / "runs").mkdir(parents=True, exist_ok=True)
    (outdir / "pictures").mkdir(parents=True, exist_ok=True)
    (outdir / "runs" / f"{name}.json").write_text(json.dumps(scrub(res), indent=1, default=str), "utf-8")
    cols = ["run", "seq", "k", "index", "identity", "barcode_read", "index_by_coded_hash", "barcode_ok", "decoded_sha_ok", "coded_sha_ok", "sidecar_ok", "sidecar_equals_check_decoder", "pts",
            "ref_pts", "assigned_utc", "send_utc", "error_s", "shift_applied"]
    with (outdir / "pictures" / f"{name}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(pics)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    truth = json.loads((a.work / "ref" / "truth.json").read_text("utf-8"))
    summary = []
    for rdir in sorted((a.work / "runs").iterdir()):
        if a.only and rdir.name not in a.only.split(","):
            continue
        if not (rdir / "meta.json").exists():
            print(f"{rdir.name}: no meta.json (recording failed?)")
            continue
        r = analyze_run(rdir, truth, a.ffmpeg, a.outdir)
        acc, t = r["accounting"], r["time"]
        line = {"run": r["run"], "verdicts": r["verdicts"], "sent": acc["sent_to_recorder"], "stored": acc["stored"],
                "lost_startup": acc["lost_at_startup"], "lost_stop": acc["lost_at_stop"],
                "missing_between": acc["missing_between_first_and_last"],
                "missing_sent_not_stored": len(acc["missing_sent_not_stored"]),
                "runs": len(r["ledger"]["runs"]), "files": len(r["files"]),
                "time_min": t.get("min"), "time_max": t.get("max"), "time_mean": t.get("mean"),
                "exceed": t.get("exceed_0.5"), "worst_overlap": r["overlaps"]["worst"],
                "load": [r["cpu_load_before"], r["cpu_load_during"]]}
        summary.append(line)
        print(json.dumps(line))
    (a.outdir / "summary.json").write_text(json.dumps(summary, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
