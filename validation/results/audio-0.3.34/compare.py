"""Compare TC-AUD fidelity measures of the 0.3.33 results with the 0.3.34 re-run; print the TC-AUD-12 evidence.

usage: python compare.py <old results dir> <new results dir> <out json>
"""
import json
import sys
from pathlib import Path

old_dir, new_dir, out_p = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])


def load(d: Path, name: str):
    p = d / "raw" / f"run_{name}.json"
    return json.loads(p.read_text("utf-8")) if p.exists() else None


def digest(run: dict) -> dict:
    rec, an = run["recording"], run.get("analysis") or {}
    conns = an.get("connections", [])
    out = {"connections": len(conns), "sealed_files": len([s for s in rec["segments"]
                                                          if s["state"] in ("FINALIZED", "INTERRUPTED", "CORRUPT")])}
    lag_changes, snr_steady, snr_all, lvl, frq, av, gaps, pts, drift = [], [], [], [], [], [], [], [], []
    for c in conns:
        j = c["joined"]
        lag_changes.append(len(j.get("lag_changes") or []))
        if j.get("snr_without_first_and_last_8_frames") is not None:
            snr_steady.append(j["snr_without_first_and_last_8_frames"])
        if j.get("snr_all") is not None:
            snr_all.append(j["snr_all"])
        for t in (j.get("summary") or {}).values():
            if not isinstance(t, dict):
                continue
            for k in ("level_error_db_min", "level_error_db_max"):
                if t.get(k) is not None:
                    lvl.append(abs(t[k]))
            if t.get("freq_error_hz_maxabs") is not None:
                frq.append(t["freq_error_hz_maxabs"])
        a = j.get("av_summary") or {}
        for k in ("min_ms", "max_ms"):
            if a.get(k) is not None:
                av.append(a[k])
        if (j.get("drift") or {}).get("slope_minus_1_ppm") is not None:
            drift.append(j["drift"]["slope_minus_1_ppm"])
        for b in c.get("boundaries", []):
            if b.get("content_gap_samples") is not None:
                gaps.append(b["content_gap_samples"])
            if b.get("pts_gap_samples") is not None:
                pts.append(abs(b["pts_gap_samples"]))
    out.update(lag_changes_total=sum(lag_changes), snr_steady_db=snr_steady, snr_all_db=snr_all,
               max_abs_level_error_db=max(lvl) if lvl else None, max_abs_freq_error_hz=max(frq) if frq else None,
               av_offset_ms_range=[min(av), max(av)] if av else None, drift_ppm=drift,
               boundaries_measured=len(gaps), boundary_content_gap_samples=sorted(set(gaps)),
               boundary_pts_gap_samples_maxabs=max(pts) if pts else None)
    outs = an.get("outages", [])
    out["outages"] = [{k: o.get(k) for k in ("missing_sound_s", "not_sent_by_camera_s")} |
                      {"ledger_gap_s": [g["duration_s"] for g in o.get("ledger_gaps", [])]} for o in outs]
    out["status_audio_texts"] = sorted({s["audio_text"] for s in rec.get("status_log", []) if s.get("audio_text")})
    out["audio_events"] = [(e["code"], e["message"]) for e in rec.get("events", []) if e["code"].startswith("audio")]
    out["audio_source_details"] = [json.loads(e["detail"]) if isinstance(e.get("detail"), str) else e.get("detail")
                                   for e in rec.get("events", []) if e["code"] == "audio_source"]
    ex = an.get("export") or {}
    out["export_derivatives"] = [{"manifest_audio": d.get("manifest_audio"), "manifest_made_by": d.get("manifest_made_by")}
                                 for d in ex.get("derivatives", [])]
    out["export_sentences_about_sound"] = ex.get("export_sentences_about_sound")
    return out


res = {}
for name in ("l16_run1", "l16_run2", "l16_run3", "mulaw_run1"):
    o, n = load(old_dir, name), load(new_dir, name)
    res[name] = {"0.3.33": digest(o) if o else None, "0.3.34": digest(n) if n else None}
out_p.write_text(json.dumps(res, indent=1, ensure_ascii=False), "utf-8")
for name, v in res.items():
    print("==", name)
    for ver in ("0.3.33", "0.3.34"):
        d = v[ver]
        if not d:
            print(ver, "missing")
            continue
        print(ver, {k: d[k] for k in ("connections", "sealed_files", "lag_changes_total", "snr_steady_db",
                                     "snr_all_db", "max_abs_level_error_db", "max_abs_freq_error_hz",
                                     "av_offset_ms_range", "drift_ppm", "boundaries_measured",
                                     "boundary_content_gap_samples", "boundary_pts_gap_samples_maxabs", "outages",
                                     "status_audio_texts")})
