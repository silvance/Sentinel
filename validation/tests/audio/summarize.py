"""Digest the raw TC-AUD results (validation/results/audio/raw/*.json) into CSV tables and summary.json.

    python validation/tests/audio/summarize.py validation/results/audio
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path


def mm(v: list) -> dict:
    v = [x for x in v if x is not None]
    return {"n": len(v), "min": min(v) if v else None, "max": max(v) if v else None,
            "mean": round(sum(v) / len(v), 3) if v else None}


def run_digest(d: dict) -> dict:
    rec, an = d["recording"], d.get("analysis") or {}
    out: dict = {"name": rec["name"], "transport": rec["transport"], "law": rec["law"],
                 "cpu_load_pct": [rec.get("cpu_load_before_pct"), rec.get("cpu_load_after_pct")],
                 "ledger_verify_after_stop": rec.get("ledger_verify_after_stop"),
                 "status_audio_texts": sorted({s["audio_text"] for s in rec.get("status_log", []) if s.get("audio_text")}),
                 "alerts_seen": sorted({a for s in rec.get("status_log", []) for a in s.get("alerts", [])}),
                 "audio_events": [(e["code"], e["message"][:160]) for e in rec.get("events", []) if e["code"].startswith("audio")],
                 "sealed_files": len([s for s in rec.get("segments", []) if s["state"] in ("FINALIZED", "INTERRUPTED", "CORRUPT")]),
                 "recording_runs": len(rec.get("runs", [])),
                 "command": (rec.get("runs") or [{}])[0].get("command_redacted"),
                 "sent": [{k: s.get(k) for k in ("k", "start_sample", "sound_samples_sent", "differing_bytes", "contiguous",
                                                 "source_av_offset_ms", "sent_range")} for s in an.get("sent", [])]}
    conns = []
    from datetime import datetime
    rate = 16000 if rec["transport"] == "rtsp_l16" else 8000
    t0 = rec.get("camera_log", {}).get("t0_unix") or rec.get("camera_t0_unix")
    cam_conns = {c["k"]: c for c in rec.get("camera_log", {}).get("connections", [])}
    for c in an.get("connections", []):
        segs = [s for s in rec["segments"] if s["run_id"] == c["run_id"]]
        cc = cam_conns.get(c.get("matched_connection"))
        label = None
        if segs and segs[0]["start_utc"] and cc and t0 is not None and cc.get("start_sample") is not None:
            st = datetime.fromisoformat(segs[0]["start_utc"].replace("Z", "+00:00")).timestamp()
            label = {"first_file_start_utc": segs[0]["start_utc"],
                     "camera_time_of_first_picture_unix": t0 + cc["start_sample"] / rate,
                     "label_minus_camera_s": round(st - (t0 + cc["start_sample"] / rate), 4),
                     "first_file_duration_s": segs[0]["duration_s"]}
        j = c["joined"]
        files = c["files"]
        b = c["boundaries"]
        f2 = [f.get("faad2", {}) for f in files]
        conns.append({
            "run_id": c["run_id"], "files": len(files), "time_label_of_first_file": label,
            "states": sorted({f["state"] for f in files}),
            "stored_streams": sorted({json.dumps(f["streams"]) for f in files}),
            "validation_audio": sorted({json.dumps(f["validation_audio"]) for f in files}),
            "file_sha256_matches_ledger": all(f["sha256_matches_ledger"] for f in files),
            "audio_bitrate_bps_per_file": mm([f.get("audio_bitrate_bps") for f in files[:-1]]),
            "per_file_aligned_by": sorted({str(f.get("aligned_by")) for f in files}),
            "joined_lag_changes": j.get("lag_changes"), "joined_track_low": len(j.get("track_low", [])),
            "drift": j.get("drift"), "snr_within_sent": j.get("snr_all_within_sent"),
            "snr_steady": j.get("snr_without_first_and_last_8_frames"),
            "edge_blocks_snr_db": [(b["seconds_from_start"], b["seconds_before_end"], b["snr_db"], b["samples"])
                                   for b in j.get("edge_blocks", [])],
            "av_ms": j.get("av_summary"), "first_audio_pts": j.get("first_frame_pts"), "first_video_pts": j.get("first_video_pts"),
            "sent_range": j.get("sent_range"),
            "sent_but_missing_at_start": j.get("sent_but_missing_at_start_samples"),
            "sent_but_missing_at_end": j.get("sent_but_missing_at_end_samples"),
            "decoded_before_sent_at_start": j.get("decoded_before_sent_at_start_samples"),
            "decoded_beyond_sent_at_end": j.get("decoded_beyond_sent_at_end_samples"),
            "joined_audio_pts_discontinuities": j.get("audio_pts_discontinuities"),
            "boundary_content_gap": mm([x.get("content_gap_samples") for x in b]),
            "boundary_content_gap_nonzero": [x for x in b if x.get("content_gap_samples") not in (0, None)],
            "boundary_unmeasured_by_content": sum(1 for x in b if x.get("content_gap_samples") is None),
            "boundary_pts_gap": mm([x.get("pts_gap_samples") for x in b]),
            "next_file_first_1024_snr_db": mm([x.get("next_file_first_1024_snr_db") for x in b]),
            "per_file_snr_db": mm([(f.get("snr_all") or {}).get("snr_db") for f in files]),
            "faad2_used": all(x.get("faad_used") for x in f2 if x),
            "faad2_lag_changes": sum(len(x.get("lag_changes") or []) for x in f2),
            "ffmpeg_vs_faad2_snr_db": mm([x.get("ffmpeg_vs_faad_snr_db") for x in f2]),
            "faad2_snr_db": mm([(x.get("snr_all") or {}).get("snr_db") for x in f2]),
            "tones": j.get("summary"),
        })
    out["connections"] = conns
    out["outages"] = []
    for o in an.get("outages", []):
        g = [x for x in o.get("ledger_gaps", []) if x.get("reason") not in ("graceful_stop",) and x.get("duration_s")]
        out["outages"].append({"missing_sound_s": o.get("missing_sound_s"), "not_sent_by_camera_s": o.get("not_sent_by_camera_s"),
                               "ledger_gaps": g,
                               "ledger_minus_missing_s": round(g[0]["duration_s"] - o["missing_sound_s"], 4)
                               if g and o.get("missing_sound_s") is not None else None})
    ex = an.get("export")
    if ex:
        out["export"] = {"state": ex.get("state"), "error": ex.get("error"), "derivatives": [{
            "path": x["path"], "sources": x["sources"], "manifest_audio": x["manifest_audio"],
            "manifest_made_by": x["manifest_made_by"], "streams": x["streams"],
            "lag_changes": x["analysis"].get("lag_changes"), "av_ms": x["av_summary"],
            "drift": x["analysis"].get("drift"),
            "audio_pts_gaps_ms": [g["gap_ms"] for g in x["analysis"].get("audio_pts_discontinuities", [])],
            "video_steps_ms": [g["step_ms"] for g in x["analysis"].get("video_pts_steps_not_1_15s", [])],
            "snr": (x["analysis"].get("snr_all") or {}).get("snr_db")} for x in ex.get("derivatives", [])],
            "sentences": ex.get("export_sentences_about_sound", [])}
    if an.get("tamper"):
        out["tamper"] = an["tamper"]
    return out


def main(results: Path) -> int:
    raw = results / "raw"
    runs = {}
    for p in sorted(raw.glob("run_*.json")):
        runs[p.stem] = run_digest(json.loads(p.read_text("utf-8")))
    summary = {"runs": runs}
    for extra in ("tc_aud_01.json", "l16_rtsp_copy_check.json", "environment.json"):
        if (raw / extra).exists():
            summary[extra[:-5]] = json.loads((raw / extra).read_text("utf-8"))
    (results / "summary.json").write_text(json.dumps(summary, indent=1), "utf-8")
    # CSV: tones per run and connection
    with (results / "tones.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["run", "connection", "tone", "n", "level_error_db_min", "level_error_db_max", "freq_error_hz_maxabs",
                    "sinad_stored_db_mean", "sinad_reference_db_mean"])
        for name, r in runs.items():
            for i, c in enumerate(r["connections"]):
                for k, v in (c["tones"] or {}).items():
                    if k in ("silence", "sweep_response_db"):
                        continue
                    w.writerow([name, i, k, v["n"], v["level_error_db_min"], v["level_error_db_max"],
                                v["freq_error_hz_maxabs"], v["sinad_rec_db_mean"], v["sinad_ref_g711_db_mean"]])
    with (results / "sweep_response.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["run", "connection", "frequency_hz", "stored_minus_reference_db"])
        for name, r in runs.items():
            for i, c in enumerate(r["connections"]):
                for fr, d in (c["tones"] or {}).get("sweep_response_db", []):
                    w.writerow([name, i, fr, d])
    with (results / "connections.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["run", "connection", "files", "lag_changes", "drift_ppm", "snr_db", "snr_steady_db", "av_min_ms", "av_max_ms",
                    "boundary_gap_min", "boundary_gap_max", "boundaries_unmeasured", "pts_gap_min", "pts_gap_max",
                    "missing_start", "missing_end", "bitrate_bps_mean", "ffmpeg_vs_faad2_snr_min_db"])
        for name, r in runs.items():
            for i, c in enumerate(r["connections"]):
                w.writerow([name, i, c["files"], len(c["joined_lag_changes"] or []),
                            (c["drift"] or {}).get("slope_minus_1_ppm"), (c["snr_within_sent"] or {}).get("snr_db"),
                            (c["snr_steady"] or {}).get("snr_db"),
                            c["av_ms"]["min_ms"], c["av_ms"]["max_ms"], c["boundary_content_gap"]["min"],
                            c["boundary_content_gap"]["max"], c["boundary_unmeasured_by_content"],
                            c["boundary_pts_gap"]["min"], c["boundary_pts_gap"]["max"], c["sent_but_missing_at_start"],
                            c["sent_but_missing_at_end"], c["audio_bitrate_bps_per_file"]["mean"],
                            c["ffmpeg_vs_faad2_snr_db"]["min"]])
    print(json.dumps({k: {"connections": len(v["connections"]), "outages": v["outages"]} for k, v in runs.items()}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
