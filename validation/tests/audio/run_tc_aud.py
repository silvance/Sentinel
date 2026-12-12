"""TC-AUD: measure what Sentinel's sound path (G.711 -> AAC in MPEG-TS) stores, against a known reference.

Run from the repository root (Windows, Git Bash shown; PowerShell: set the variables with $env:...):

    PYTHONPATH="src;tests;tests/unit;tests/integration;validation/tests/audio" \
    python validation/tests/audio/run_tc_aud.py --work <empty scratch folder> --out validation/results/audio \
        --recorder-ffmpeg-dir <Sentinel program folder>/ffmpeg [--vlc "C:/Program Files/VideoLAN/VLC/vlc.exe"]

* The recorder under test is the real RecorderService (tests/integration/harness.py) and uses the FFmpeg in
  --recorder-ffmpeg-dir (the bundled LGPL build Sentinel ships). The test camera and all analysis use the FFmpeg
  on PATH (needs libx264).
* Large media stay in --work; only measurements, the camera/ledger facts and SHA-256s go to --out.
* --quick: one short run only (development of this script; not used for the reported results).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SEG_SECONDS = 4


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--recorder-ffmpeg-dir", type=Path, required=True)
    ap.add_argument("--vlc", type=Path, default=Path("C:/Program Files/VideoLAN/VLC/vlc.exe"))
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", default="", help="comma list of parts: tc01,l16,mulaw,alaw,ts,ts2,tamper,control")
    return ap.parse_args()


ARGS = parse_args()
os.environ["SENTINEL_TEST_TOOLS_DIR"] = str(ARGS.recorder_ffmpeg_dir)
os.environ.setdefault("SENTINEL_TEXT_STATUS", "1")

import audlib as A  # noqa: E402
import g711  # noqa: E402
import refgen as R  # noqa: E402
from rtsp_l16_camera import RtspL16Camera  # noqa: E402
from testcam import TestCamera  # noqa: E402

SYS_FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
SYS_FFPROBE = shutil.which("ffprobe") or "ffprobe"
REC_FFMPEG = str(ARGS.recorder_ffmpeg_dir / "ffmpeg.exe") if sys.platform == "win32" else str(ARGS.recorder_ffmpeg_dir / "ffmpeg")
REC_FFPROBE = REC_FFMPEG.replace("ffmpeg.exe", "ffprobe.exe") if sys.platform == "win32" else str(ARGS.recorder_ffmpeg_dir / "ffprobe")
HOME = str(Path.home())


def clean(o):
    """No home folder or user name in anything written to --out (repository rule 7)."""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, str):
        for h in (HOME, HOME.replace("\\", "/"), HOME.replace("\\", "\\\\")):
            o = o.replace(h, "<home>")
        user = Path(HOME).name
        if user and len(user) > 2:
            o = re.sub(re.escape(user), "<user>", o, flags=re.I)
        return o
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    return o


def save(name: str, obj) -> None:
    ARGS.out.mkdir(parents=True, exist_ok=True)
    (ARGS.out / name).write_text(json.dumps(clean(obj), indent=1, default=str), "utf-8")


def rmtree(p: Path) -> None:
    """Remove a work folder; Sentinel seals recordings read-only."""
    import stat

    def onexc(func, path, _exc):
        os.chmod(path, stat.S_IWRITE)
        func(path)

    if p.exists():
        shutil.rmtree(p, onexc=onexc)


def sha256(p: Path) -> str | None:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def first_line(argv: list[str]) -> str:
    try:
        return A.run(argv, 60).stdout.decode("utf-8", "replace").splitlines()[0]
    except Exception:  # noqa: BLE001
        return "?"


def cpu_load() -> float | None:
    try:
        cp = A.run(["powershell", "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average"], 60)
        return float(cp.stdout.decode().strip())
    except Exception:  # noqa: BLE001
        return None


def environment() -> dict:
    vlc_dir = ARGS.vlc.parent
    return {
        "date_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "os": platform.platform(), "python": sys.version.split()[0], "cpus": os.cpu_count(),
        "sentinel_commit": A.run(["git", "-C", str(REPO), "rev-parse", "HEAD"]).stdout.decode().strip(),
        "recorder_ffmpeg": {"version": first_line([REC_FFMPEG, "-hide_banner", "-version"]),
                            "ffmpeg_sha256": sha256(Path(REC_FFMPEG)), "ffprobe_sha256": sha256(Path(REC_FFPROBE)),
                            "role": "Sentinel's bundled LGPL build: the recorder under test (encodes AAC)"},
        "analysis_ffmpeg": {"version": first_line([SYS_FFMPEG, "-hide_banner", "-version"]),
                            "ffmpeg_sha256": sha256(Path(SYS_FFMPEG)), "ffprobe_sha256": sha256(Path(SYS_FFPROBE)),
                            "role": "test camera (libx264, G.711 copy into NUT) and all decoding for analysis"},
        "vlc": {"exe_sha256": sha256(ARGS.vlc), "faad_plugin_sha256": sha256(vlc_dir / "plugins/codec/libfaad_plugin.dll"),
                "role": "independent AAC decoder (FAAD2) cross-check"} if ARGS.vlc.exists() else None,
    }


# ====================================================================================== TC-AUD-01
def tc01(refdir: Path) -> dict:
    out = {"g711_self_check": g711.self_check(), "ffmpeg_decode": []}
    for label, ff in (("analysis (system)", SYS_FFMPEG), ("recorder (bundled)", REC_FFMPEG)):
        for law in ("mulaw", "alaw"):
            cp = A.run([ff, "-hide_banner", "-v", "error", "-f", law, "-ar", "8000", "-ac", "1", "-i",
                        str(refdir / f"ref_{law}.raw"), "-c:a", "pcm_s16le", "-f", "s16le", "-"])
            mine = (refdir / f"ref_{law}_pcm_s16le.raw").read_bytes()
            got = cp.stdout
            n = min(len(got), len(mine)) // 2
            diff = sum(1 for i in range(n) if got[2 * i:2 * i + 2] != mine[2 * i:2 * i + 2])
            out["ffmpeg_decode"].append({"ffmpeg": label, "law": law, "samples_ref": len(mine) // 2,
                                         "samples_ffmpeg": len(got) // 2, "differing_samples": diff})
    out["verdict"] = "PASS" if out["g711_self_check"]["ok"] and all(
        d["differing_samples"] == 0 and d["samples_ref"] == d["samples_ffmpeg"] for d in out["ffmpeg_decode"]) else "FAIL"
    return out


# ====================================================================================== recording
def record(name: str, refdir: Path, law: str = "mulaw", fmt: str = "nut", total_s: float = 95.0,
           outage_at_s: float | None = 60.0, outage_s: float = 6.0, include_audio: bool = True) -> dict:
    from harness import Harness, wait_for

    run = ARGS.work / name
    rmtree(run)
    run.mkdir(parents=True)
    info: dict = {"name": name, "law": law, "transport": fmt, "segment_seconds": SEG_SECONDS,
                  "cpu_load_before_pct": cpu_load(), "status_log": []}
    if fmt == "rtsp_l16":
        cam = RtspL16Camera((refdir / "ref16_l16_be.raw").read_bytes(), SYS_FFMPEG).start()
        info["camera_t0_unix"] = cam.t0_unix
        camera = {"include_audio": include_audio}
        # An RTSP camera, as deployed: no input_format (the harness's test defaults set "mpegts" and
        # development_source; both are removed so the configuration is the production one for rtsp://).
        import conftest
        import harness as _hm
        from sentinel.config import load_config_dict

        def _mk(tmp, url, **sections):
            d = conftest.base_config_dict(tmp, url, **sections)
            d["camera"].pop("input_format", None)
            d["camera"].pop("development_source", None)
            return load_config_dict(d, base_dir=tmp)
        _orig_mk = _hm.make_config
        _hm.make_config = _mk
    else:
        cam = TestCamera(refdir / f"ref_{law}.raw", run / "camera", law, fmt, SYS_FFMPEG).start()
        info["camera_t0_unix"] = cam.t0
        camera = {"include_audio": include_audio, "input_format": fmt}
    try:
        h = Harness(run / "rec", cam.url, camera=camera, recording={"segment_seconds": SEG_SECONDS})
    finally:
        if fmt == "rtsp_l16":
            _hm.make_config = _orig_mk
    last = [None]

    def poll() -> None:
        st = h.status()
        a = st.get("recording", {}).get("audio", {})
        key = (a.get("text"), tuple(sorted(x.get("code") for x in st.get("alerts", []))), st.get("overall"))
        if key != last[0]:
            last[0] = key
            info["status_log"].append({"t_unix": time.time(), "audio_text": a.get("text"), "audio": a,
                                       "alerts": list(key[1]), "overall": st.get("overall")})

    def sleep_polling(until: float) -> None:
        while time.time() < until:
            poll()
            time.sleep(0.5)

    t_start = time.time()
    info["harness_start_unix"] = t_start
    h.start()
    try:
        try:
            if fmt in ("nut", "rtsp_l16") and include_audio:
                wait_for(lambda: h.status().get("recording", {}).get("audio", {}).get("stored"), 60,
                         what="sound read back")
            poll()
        except AssertionError as exc:
            info["wait_error"] = str(exc)
        if outage_at_s is not None:
            sleep_polling(t_start + outage_at_s)
            info["outage"] = cam.outage(outage_s)
        sleep_polling(t_start + total_s)
        poll()
    finally:
        try:
            h.stop()
            info["ledger_verify_after_stop"] = "ok"
        except AssertionError as exc:
            info["ledger_verify_after_stop"] = f"FAILED: {exc}"
        cam.stop()
    info["cpu_load_after_pct"] = cpu_load()
    if fmt == "rtsp_l16":
        info["camera_log"] = cam.log()
        (run / "camera").mkdir(exist_ok=True)
        (run / "camera" / "camera_log.json").write_text(json.dumps(info["camera_log"], indent=1), "utf-8")
    else:
        info["camera_log"] = json.loads((run / "camera" / "camera_log.json").read_text("utf-8"))
    info["spool"] = str(h.cfg.spool_path)
    info["segments"] = h.segments()
    info["runs"] = h.runs()
    info["gaps"] = h.gaps()
    info["events"] = [e for e in h.events() if e["code"].startswith("audio") or e["category"] in ("recorder",)
                      or "gap" in e["code"]]
    info["final_status_audio"] = h.status().get("recording", {}).get("audio")
    info["_harness"] = h
    return info


# ====================================================================================== analysis
def stream_summary(path: Path) -> list:
    return [(s.get("codec_type"), s.get("codec_name"), s.get("sample_rate"), s.get("channels"))
            for s in A.streams(SYS_FFPROBE, path)]


def analyse_stream(path: Path, ref, ref_range, marks: bool = True, vlc: bool = False,
                   work: Path | None = None, lag_hint: int | None = None) -> dict:
    """Decode a file's sound (FFmpeg), align it, measure."""
    y = A.decode_audio(SYS_FFMPEG, path)
    fr = A.audio_frames(SYS_FFPROBE, path)
    tl = A.Timeline(fr)
    tr = A.track(y, ref, lag_hint=lag_hint)
    sp = A.lag_spans(tr, len(y))
    res: dict = {"file": path.name, "decoded_samples": len(y), "frames_samples": tl.total,
                 "first_frame_pts": fr[0][0] if fr else None, "spans": sp,
                 "lag_changes": [{"at_y": b["from"], "from_lag": a["lag"], "to_lag": b["lag"],
                                  "samples": b["lag"] - a["lag"]} for a, b in zip(sp, sp[1:])],
                 "track_low": [t for t in tr if t["how"] == "low"],
                 "aligned_by": tr[0]["how"] if tr else None,
                 "track_windows": len(tr)}
    if not sp:
        res["error"] = "no alignment"
        return res
    res["first_ref"] = sp[0]["lag"]
    res["last_ref"] = len(y) - 1 + sp[-1]["lag"]
    res["snr_all"] = A.snr(y, ref, sp, skip=[(0, 2048)], ref_range=ref_range)
    res["snr_first_1024"] = A.snr(y, ref, sp[:1], skip=[(1024, len(y))], ref_range=ref_range)
    secs = A.per_second(y, ref, sp, tl)
    res["seconds"] = secs
    res["drift"] = A.drift_fit(tr, tl)
    if marks:
        m = A.video_marks(SYS_FFMPEG, SYS_FFPROBE, path)
        res["video_frames"] = len(m)
        res["first_video_pts"] = m[0][0] if m else None
        res["av"] = A.av_offsets(m, secs)
        res["video_counter_errors"] = sum(1 for (p, f, n), (p2, f2, n2) in zip(m, m[1:]) if f2 and n2 != n + 1 and f)
    if vlc and ARGS.vlc.exists() and work is not None:
        yv, used = A.decode_audio_vlc_faad(ARGS.vlc, path, work / (path.stem + "_faad.wav"))
        v: dict = {"faad_used": used}
        if yv is not None:
            trv = A.track(yv, ref)
            spv = A.lag_spans(trv, len(yv))
            v.update(decoded_samples=len(yv), spans=spv,
                     lag_changes=[b["lag"] - a["lag"] for a, b in zip(spv, spv[1:])])
            if spv:
                v["snr_all"] = A.snr(yv, ref, spv, skip=[(0, 2048)], ref_range=ref_range)
                sv = A.per_second(yv, ref, spv)
                v["tones"] = [{k: e.get(k) for k in ("second", "f", "dbfs", "level_error_db", "freq_error_hz",
                                                     "sinad_rec_db")} for e in sv if e["kind"] == "tone"]
                # FFmpeg-decoded vs FAAD2-decoded, sample by sample, aligned through the reference
                d = spv[0]["lag"] - sp[0]["lag"]
                num = den = 0.0
                for i in range(2048, min(len(y), len(yv) + d) - 1024):
                    j = i - d
                    if 0 <= j < len(yv):
                        num += y[i] * y[i]
                        den += (y[i] - yv[j]) ** 2
                v["ffmpeg_vs_faad_snr_db"] = round(A.db(num / den), 2) if den else None
                v["ffmpeg_vs_faad_offset_samples"] = d
        res["faad2"] = v
    return res


def sent_check(run: Path, conn: dict, refdir: Path, law: str, ref) -> dict:
    """TC-AUD-02: what the camera really sent on this connection."""
    k = conn["k"]
    f = run / "camera" / f"sent_{k}.nut"
    out: dict = {"k": k, "start_sample": conn["start_sample"], "bytes_sent": conn.get("bytes_sent"),
                 "first_byte_sent_unix": conn.get("first_byte_sent_unix"), "encoder_start_unix": conn.get("encoder_start_unix")}
    if not f.exists() or f.stat().st_size == 0:
        out["error"] = "nothing captured"
        return out
    cp = A.run([SYS_FFMPEG, "-hide_banner", "-v", "error", "-f", "nut", "-i", str(f), "-map", "0:a:0", "-c:a", "copy",
                "-f", law, "-"])
    codes = cp.stdout
    refc = (refdir / f"ref_{law}.raw").read_bytes()[conn["start_sample"]:conn["start_sample"] + len(codes)]
    out["sound_samples_sent"] = len(codes)
    out["differing_bytes"] = sum(1 for a, b in zip(codes, refc) if a != b) + abs(len(codes) - len(refc))
    out["sent_range"] = [conn["start_sample"], conn["start_sample"] + len(codes)]
    # the source's own A/V alignment: decode its G.711 (exact) and its pictures
    y = A.decode_audio(SYS_FFMPEG, f, ["-f", "nut"])
    tl = A.Timeline(A.audio_frames(SYS_FFPROBE, f))
    tr = A.track(y, ref)
    sp = A.lag_spans(tr, len(y))
    secs = A.per_second(y, ref, sp, tl)
    av = A.av_offsets(A.video_marks(SYS_FFMPEG, SYS_FFPROBE, f), secs)
    out["source_av_offset_ms"] = {"n": len(av), "min": min((a["offset_ms"] for a in av), default=None),
                                  "max": max((a["offset_ms"] for a in av), default=None)}
    out["sha256"] = sha256(f)
    return out


def summarise_seconds(secs: list[dict]) -> dict:
    tones: dict[str, list] = {}
    for e in secs:
        if e["kind"] == "tone" and e.get("level_error_db") is not None:
            tones.setdefault(f"{e['f']:.0f} Hz {e['dbfs']:+.0f} dBFS", []).append(e)
    out = {}
    for k, v in tones.items():
        le = [e["level_error_db"] for e in v]
        fe = [e["freq_error_hz"] for e in v]
        sn = [e["sinad_rec_db"] for e in v if e["sinad_rec_db"] is not None]
        sr = [e["sinad_ref_db"] for e in v if e["sinad_ref_db"] is not None]
        out[k] = {"n": len(v), "level_error_db_min": min(le), "level_error_db_max": max(le),
                  "freq_error_hz_maxabs": max(abs(x) for x in fe),
                  "sinad_rec_db_mean": round(sum(sn) / len(sn), 2) if sn else None,
                  "sinad_ref_g711_db_mean": round(sum(sr) / len(sr), 2) if sr else None}
    sil = [e for e in secs if e["kind"] == "silence"]
    out["silence"] = {"n": len(sil), "rec_rms_max": max((e["rec_rms"] for e in sil), default=None),
                      "rec_peak_max": max((e["rec_peak"] for e in sil), default=None)}
    resp: dict[float, list] = {}
    for e in secs:
        for f, d in e.get("response", []):
            resp.setdefault(f, []).append(d)
    out["sweep_response_db"] = [(f, round(sum(v) / len(v), 2)) for f, v in sorted(resp.items())]
    return out


def analyse_recording(info: dict, refdir: Path, ref, do_export: bool) -> dict:
    run = ARGS.work / info["name"]
    an = run / "analysis"
    an.mkdir(exist_ok=True)
    spool = Path(info["spool"])
    law = info["law"]
    sealed = [s for s in info["segments"] if s["state"] in ("FINALIZED", "INTERRUPTED", "CORRUPT")]
    groups: list[list[dict]] = []
    for s in sealed:
        if groups and groups[-1][0]["run_id"] == s["run_id"]:
            groups[-1].append(s)
        else:
            groups.append([s])
    conns = info["camera_log"]["connections"]
    if info["transport"] == "rtsp_l16":   # the camera itself notes what it sent (sliced from the reference)
        sent = [dict(c, sound_samples_sent=c["samples_sent"]) for c in conns if c.get("sent_range")]
    else:
        sent = [sent_check(run, c, refdir, law, ref) for c in conns]
    out: dict = {"sent": sent, "connections": []}
    sent_ranges = [sc["sent_range"] for sc in sent if "sent_range" in sc]
    for gi, segs in enumerate(groups):
        files = [spool / s["rel_path"] for s in segs]
        per = []
        hint = None
        for s, f in zip(segs, files):
            r = analyse_stream(f, ref, sent_ranges or None, marks=False, vlc=True, work=an, lag_hint=hint)
            if r.get("last_ref") is not None:
                hint = r["last_ref"] + 1
            pk = A.audio_packets(SYS_FFPROBE, f)
            r.pop("track_low", None)
            r.update(state=s["state"], seq=s["seq"], streams=stream_summary(f),
                     validation_audio=(json.loads(s["validation_detail"] or "{}") or {}).get("audio"),
                     sha256_matches_ledger=sha256(f) == s["sha256"], start_utc=s["start_utc"], end_utc=s["end_utc"],
                     audio_packets=len(pk), audio_payload_bytes=sum(x[2] for x in pk),
                     audio_bitrate_bps=round(sum(x[2] for x in pk) * 8 / (len(pk) * 1024 / A.FS)) if pk else None,
                     first_packet_pts=pk[0][0] if pk else None,
                     last_packet_end=(pk[-1][0] + pk[-1][1]) if pk else None)
            r.pop("seconds", None)
            per.append(r)
        bounds = []
        for a, b in zip(per, per[1:]):
            e = {"from": a["file"], "to": b["file"]}
            if a.get("last_ref") is not None and b.get("first_ref") is not None:
                e["content_gap_samples"] = b["first_ref"] - (a["last_ref"] + 1)      # >0 lost, <0 repeated
            if a.get("last_packet_end") is not None and b.get("first_packet_pts") is not None:
                e["pts_gap_samples"] = round((b["first_packet_pts"] - a["last_packet_end"]) * 8000, 3)
            if a.get("snr_all") and b.get("snr_first_1024"):
                e["next_file_first_1024_snr_db"] = b["snr_first_1024"]["snr_db"]
            bounds.append(e)
        cat = an / f"conn{gi}_joined.ts"
        with cat.open("wb") as w:
            for f in files:
                w.write(f.read_bytes())
        # the connection this group came from: the one whose sent range holds the group's first content
        whole = analyse_stream(cat, ref, None, marks=True, vlc=False, work=an)
        whole["audio_pts_discontinuities"] = A.pts_discontinuities(A.audio_frames(SYS_FFPROBE, cat))
        first_ref = whole.get("first_ref")
        match = None
        for sc in sent:
            if "sent_range" in sc and first_ref is not None and sc["sent_range"][0] - 2048 <= first_ref < sc["sent_range"][1]:
                match = sc
        if match is not None:
            ycat = A.decode_audio(SYS_FFMPEG, cat)
            whole["snr_all_within_sent"] = A.snr(ycat, ref, whole["spans"], skip=[(0, 2048)],
                                                 ref_range=tuple(match["sent_range"]))
            # the first and last 8 AAC frames (1024 samples each) of the connection, and the rest without them
            n = len(ycat)
            blocks = [(i, min(n, i + 1024)) for i in range(0, min(n, 8 * 1024), 1024)]
            blocks += [(i, min(n, i + 1024)) for i in range(max(8 * 1024, (n // 1024 - 8) * 1024), n, 1024)]
            whole["edge_blocks"] = [{"y_from": a, "seconds_from_start": round(a / A.FS, 3),
                                     "seconds_before_end": round((n - a) / A.FS, 3),
                                     **A.snr(ycat, ref, whole["spans"], skip=[(0, a), (b, n)],
                                             ref_range=tuple(match["sent_range"]))} for a, b in blocks]
            whole["snr_without_first_and_last_8_frames"] = A.snr(ycat, ref, whole["spans"],
                                                                 skip=[(0, 8 * 1024), (n - 8 * 1024, n)],
                                                                 ref_range=tuple(match["sent_range"]))
            lo, hi = match["sent_range"]
            whole["sent_range"] = [lo, hi]
            whole["recorded_content_from"] = max(lo, whole["first_ref"])
            whole["recorded_content_to"] = min(hi, whole["last_ref"] + 1)
            whole["sent_but_missing_at_start_samples"] = max(0, whole["first_ref"] - lo)
            whole["sent_but_missing_at_end_samples"] = max(0, hi - (whole["last_ref"] + 1))
            whole["decoded_beyond_sent_at_end_samples"] = max(0, whole["last_ref"] + 1 - hi)
            whole["decoded_before_sent_at_start_samples"] = max(0, lo - whole["first_ref"])
        whole["summary"] = summarise_seconds(whole["seconds"])
        av = [a["offset_ms"] for a in whole.get("av", [])]
        whole["av_summary"] = {"n": len(av), "min_ms": min(av, default=None), "max_ms": max(av, default=None)}
        out["connections"].append({"run_id": segs[0]["run_id"], "files": per, "boundaries": bounds, "joined": whole,
                                   "matched_connection": match["k"] if match else None})
    # the outage: what is missing between connections, and what the log says
    outs = []
    for a, b in zip(out["connections"], out["connections"][1:]):
        ja, jb = a["joined"], b["joined"]
        e = {"from_run": a["run_id"], "to_run": b["run_id"]}
        if ja.get("last_ref") is not None and jb.get("first_ref") is not None:
            la = min(ja["last_ref"] + 1, ja.get("sent_range", [0, 1 << 60])[1])
            fb = max(jb["first_ref"], jb.get("sent_range", [0])[0])
            e["missing_sound_samples"] = fb - la
            e["missing_sound_s"] = round((fb - la) / A.FS, 4)
        sa = next((s for s in out["sent"] if s["k"] == a["matched_connection"]), None)
        sb = next((s for s in out["sent"] if s["k"] == b["matched_connection"]), None)
        if sa and sb and "sent_range" in sa and "sent_range" in sb:
            e["not_sent_by_camera_s"] = round((sb["sent_range"][0] - sa["sent_range"][1]) / A.FS, 4)
        e["ledger_gaps"] = [{k: g[k] for k in ("gap_id", "kind", "reason", "start_utc", "end_utc", "duration_s",
                                                 "start_basis")} for g in info["gaps"]]
        outs.append(e)
    out["outages"] = outs
    if do_export:
        try:
            out["export"] = export_and_analyse(info, ref, sent_ranges)
        except Exception as exc:  # noqa: BLE001
            out["export"] = {"error": repr(exc), "trace": traceback.format_exc()}
    return out


def export_and_analyse(info: dict, ref, sent_ranges: list) -> dict:
    from sentinel.db import Ledger
    from sentinel.export.engine import ReviewExporter
    from sentinel.export.target import ExportTarget
    from sentinel.media.probe import ffmpeg_version
    from sentinel.platform import get_platform
    from sentinel.recorder.integrity import IntegrityWorker

    h = info["_harness"]
    led = Ledger(h.cfg.data_path / "sentinel.db")
    root = ARGS.work / info["name"] / "drive"
    rmtree(root)
    root.mkdir(parents=True)
    try:
        w = IntegrityWorker(h.cfg, led, get_platform(), ffmpeg_version(h.cfg.tools.ffmpeg))
        for s in led.segments_needing_content_hash():
            w.hash_segment(s["segment_id"])
        res = ReviewExporter(h.cfg, ExportTarget(root, {"drive_uuid": "t-aud", "label": "REVIEW"}), ledger=led,
                             allow_same_volume=True, operator_id="op").run()
    finally:
        led.close()
    out: dict = {"state": str(getattr(res, "state", res))}
    man_p = next(root.glob("Manifests/*/Export_Manifest.json"), None)
    if man_p is None:
        out["error"] = "no manifest"
        return out
    man = json.loads(man_p.read_text("utf-8"))
    out["derivatives"] = []
    for d in man.get("derivatives", []):
        p = root / d["path"]
        r = analyse_stream(p, ref, sent_ranges or None, marks=True)
        r.pop("seconds", None)
        r["audio_pts_discontinuities"] = A.pts_discontinuities(A.audio_frames(SYS_FFPROBE, p))
        vp = A.video_pts(SYS_FFPROBE, p)
        r["video_pts_steps_not_1_15s"] = [{"at_pts": round(b, 6), "step_ms": round((b - a) * 1000, 3)}
                                          for a, b in zip(vp, vp[1:]) if abs((b - a) - 1 / 15) > 0.0015]
        out["derivatives"].append({"path": d["path"], "manifest_audio": d.get("audio"), "manifest_made_by": d.get("made_by"),
                                   "content_check_level": (d.get("content_check") or {}).get("level"),
                                   "sources": len(d.get("sources", [])), "streams": stream_summary(p),
                                   "analysis": r,
                                   "av_summary": {"n": len(r.get("av", [])),
                                                  "min_ms": min((a["offset_ms"] for a in r.get("av", [])), default=None),
                                                  "max_ms": max((a["offset_ms"] for a in r.get("av", [])), default=None)}})
    # every sentence in the export that mentions sound
    texts = []
    for f in root.rglob("*"):
        if f.is_file() and f.suffix.lower() in (".html", ".txt", ".json", ".csv", ".md"):
            t = f.read_text("utf-8", "replace")
            t2 = re.sub(r"<[^>]+>", " ", t)
            for m in re.finditer(r"[^.\n]*\b(sound|audio|aac|AAC|G\.711)\b[^.\n]*", t2):
                s = " ".join(m.group(0).split())
                if s and (f.name, s) not in texts:
                    texts.append((f.name, s[:300]))
    out["export_sentences_about_sound"] = [{"file": a, "text": b} for a, b in texts[:80]]
    return out


def l16_copy_check(refdir: Path, ref) -> dict:
    """TC-AUD-L16-02: FFmpeg's own RTSP reader, stream-copying (no conversion), against the reference: is
    what reaches Sentinel's FFmpeg the camera's sound, exactly, and in sync with the pictures?"""
    work = ARGS.work / "l16_copy"
    rmtree(work)
    work.mkdir(parents=True)
    cam = RtspL16Camera((refdir / "ref16_l16_be.raw").read_bytes(), SYS_FFMPEG).start()
    out: dict = {}
    try:
        time.sleep(1.5)
        for label, ff, probe in (("analysis FFmpeg (system)", SYS_FFMPEG, SYS_FFPROBE),
                                 ("recorder FFmpeg (bundled)", REC_FFMPEG, REC_FFPROBE)):
            f = work / f"copy_{'bundled' if 'bundled' in label else 'system'}.nut"
            cp = A.run([ff, "-hide_banner", "-loglevel", "warning", "-y", "-rtsp_transport", "tcp", "-i", cam.url,
                        "-t", "20", "-map", "0", "-c", "copy", "-f", "nut", str(f)], 120)
            y = A.decode_audio(SYS_FFMPEG, f)
            fr = A.audio_frames(SYS_FFPROBE, f)
            tl = A.Timeline(fr)
            tr = A.track(y, ref)
            sp = A.lag_spans(tr, len(y))
            secs = A.per_second(y, ref, sp, tl)
            av = A.av_offsets(A.video_marks(SYS_FFMPEG, SYS_FFPROBE, f), secs)
            out[label] = {"exit": cp.returncode, "stderr_tail": cp.stderr.decode("utf-8", "replace")[-400:],
                          "streams_seen_by_ffprobe": stream_summary(f), "decoded_samples": len(y), "spans": sp,
                          "snr": A.snr(y, ref, sp), "pts_discontinuities": A.pts_discontinuities(fr),
                          "av_offset_ms": {"n": len(av), "min": min((a["offset_ms"] for a in av), default=None),
                                           "max": max((a["offset_ms"] for a in av), default=None)}}
    finally:
        cam.stop()
    out["camera"] = cam.log()
    return out


# ====================================================================================== TC-AUD-11
def tamper(info: dict) -> dict:
    """Replace / remove the sound of a copy of a sealed recording; ask the independent verifier about it."""
    spool = Path(info["spool"])
    seg = next(s for s in info["segments"] if s["state"] == "FINALIZED" and s["framehash_rel_path"])
    src = spool / seg["rel_path"]
    side = spool / seg["framehash_rel_path"]
    work = ARGS.work / info["name"] / "tamper"
    work.mkdir(parents=True, exist_ok=True)
    variants = {
        "original_copy": None,
        "sound_replaced_440Hz": ["-f", "lavfi", "-i", "sine=f=440:r=8000", "-map", "0:v:0", "-map", "1:a:0",
                                 "-c:v", "copy", "-c:a", "aac", "-b:a", "48k", "-shortest"],
        "sound_removed": ["-map", "0:v:0", "-c:v", "copy", "-an"],
    }
    out = {"segment": seg["rel_path"], "ledger_sha256": seg["sha256"], "ledger_content_sha256": seg["content_sha256"],
           "variants": []}
    for name, extra in variants.items():
        dst = work / f"{name}.ts"
        if extra is None:
            shutil.copyfile(src, dst)
        else:
            A.run([SYS_FFMPEG, "-hide_banner", "-v", "error", "-y", "-i", str(src), *extra, "-f", "mpegts",
                   "-mpegts_copyts", "1", "-copyts", str(dst)])
        cp = A.run([sys.executable, str(REPO / "tools" / "sentinel_verify.py"), "frames", str(dst), str(side),
                    "--ffmpeg", SYS_FFMPEG, "--json"], 600)
        try:
            rep = json.loads(cp.stdout.decode("utf-8", "replace"))
        except ValueError:
            rep = {"raw": cp.stdout.decode("utf-8", "replace")[-500:]}
        out["variants"].append({"variant": name, "file_sha256": sha256(dst), "file_sha256_equals_ledger": sha256(dst) == seg["sha256"],
                                "streams": stream_summary(dst), "verifier_exit": cp.returncode,
                                "verifier_result": rep.get("result") if isinstance(rep, dict) else None,
                                "verifier_content_sha256_video": rep.get("content_sha256_video") if isinstance(rep, dict) else None,
                                "verifier_pictures": rep.get("pictures") if isinstance(rep, dict) else None})
    for v in out["variants"]:
        v["content_sha256_equals_ledger"] = v["verifier_content_sha256_video"] == seg["content_sha256"]
    return out


# ====================================================================================== main
def main() -> int:
    ARGS.work.mkdir(parents=True, exist_ok=True)
    only = set(filter(None, ARGS.only.split(",")))
    want = (lambda p: not only or p in only)
    t_all = time.time()
    save("environment.json", environment())
    refdir = ARGS.work / "ref"
    meta = R.build(refdir, 400)
    save("reference.json", meta)
    ref_mu = R.load_pcm(refdir, "mulaw")
    ref_a = R.load_pcm(refdir, "alaw")
    if want("tc01"):
        save("tc_aud_01.json", tc01(refdir))
        print("TC-AUD-01 done", flush=True)
    if want("l16"):
        meta16 = R.build_l16(refdir, 400)
        save("reference16.json", meta16)
        A.set_rate(16000)
        try:
            ref16 = R.load_l16(refdir)
            save("l16_rtsp_copy_check.json", l16_copy_check(refdir, ref16))
            print("L16 copy check done", flush=True)
            for k in range(1, ARGS.runs + 1):
                name = f"l16_run{k}"
                info = record(name, refdir, "l16", "rtsp_l16", 95.0, 60.0)
                res = analyse_recording(info, refdir, ref16, do_export=True)
                if k == 1 and want("tamper"):
                    try:
                        res["tamper"] = tamper(info)
                    except Exception as exc:  # noqa: BLE001
                        res["tamper"] = {"error": repr(exc), "trace": traceback.format_exc()}
                info.pop("_harness", None)
                save(f"run_{name}.json", {"recording": info, "analysis": res})
                print(f"{name} done ({time.time() - t_all:.0f} s)", flush=True)
        finally:
            A.set_rate(8000)
    if want("mulaw"):
        n = 1 if ARGS.quick else ARGS.runs
        for k in range(1, n + 1):
            name = f"mulaw_run{k}"
            info = record(name, refdir, "mulaw", "nut", 50.0 if ARGS.quick else 95.0, 30.0 if ARGS.quick else 60.0)
            res = analyse_recording(info, refdir, ref_mu, do_export=True)
            if k == 1 and want("tamper"):
                try:
                    res["tamper"] = tamper(info)
                except Exception as exc:  # noqa: BLE001
                    res["tamper"] = {"error": repr(exc), "trace": traceback.format_exc()}
            info.pop("_harness", None)
            save(f"run_{name}.json", {"recording": info, "analysis": res})
            print(f"{name} done ({time.time() - t_all:.0f} s)", flush=True)
    if want("alaw"):
        info = record("alaw_run1", refdir, "alaw", "nut", 50.0, None)
        res = analyse_recording(info, refdir, ref_a, do_export=False)
        info.pop("_harness", None)
        save("run_alaw_run1.json", {"recording": info, "analysis": res})
        print("alaw done", flush=True)
    if want("control"):
        # the same RTSP camera with sound recording switched off: the time labels without sound (TC-AUD-14)
        info = record("l16_control_noaudio", refdir, "l16", "rtsp_l16", 45.0, None, include_audio=False)
        info.pop("_harness", None)
        save("run_l16_control_noaudio.json", {"recording": info})
        print("control done", flush=True)
    if want("ts2"):
        # TC-AUD-10 follow-up: longer (does the guard bring the video back?) and the same camera with sound off
        for name, aud, dur in (("mpegts_g711_long", True, 90.0), ("mpegts_g711_control_noaudio", False, 30.0)):
            info = record(name, refdir, "mulaw", "mpegts", dur, None, include_audio=aud)
            spool = Path(info["spool"])
            info["stored_streams"] = [{"file": s["rel_path"], "state": s["state"],
                                       "streams": stream_summary(spool / s["rel_path"])}
                                      for s in info["segments"] if s["state"] in ("FINALIZED", "INTERRUPTED")][:5]
            info.pop("_harness", None)
            save(f"run_{name}.json", {"recording": info})
            print(f"{name} done", flush=True)
    if want("ts"):
        info = record("mpegts_g711", refdir, "mulaw", "mpegts", 30.0, None)
        spool = Path(info["spool"])
        info["stored_streams"] = [{"file": s["rel_path"], "state": s["state"],
                                   "streams": stream_summary(spool / s["rel_path"]),
                                   "validation_audio": (json.loads(s["validation_detail"] or "{}") or {}).get("audio")}
                                  for s in info["segments"] if s["state"] in ("FINALIZED", "INTERRUPTED")][:5]
        info["camera_sent_streams"] = stream_summary(ARGS.work / "mpegts_g711" / "camera" / "sent_0.ts")
        info.pop("_harness", None)
        save("run_mpegts_g711.json", {"recording": info})
        print("ts done", flush=True)
    print(f"all done in {time.time() - t_all:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
