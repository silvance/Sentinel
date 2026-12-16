#!/usr/bin/env python3
"""Examiner checks for a Sentinel recording log (sentinel.db) made by an OLD version.

Read-only. Python 3.8+ standard library only; nothing is imported from Sentinel. Run it on a COPY of the log
(copy sentinel.db together with sentinel.db-wal if there is one):

    python examiner_checks.py <copy of sentinel.db> [--json out.json] [--tolerance 0.5]

It looks for the traces that known defects of Sentinel 0.3.0-0.3.32 leave in a recording log (see
validation/results/history/REPORT.md). A hit is a lead for the examiner, not a verdict: each check says what it
can and cannot show. The script never writes to the log (it is opened with SQLite's read-only URI mode; if the log
has a -wal file beside it, open a copy in a folder you can write to, because SQLite needs the -shm file).

Exit status: 0 = no check flagged anything; 1 = at least one check flagged something; 3 = the file could not be read.

Checks (IDs are used in REPORT.md):
  X01 software versions that wrote the log, and the known defects of each version
  X02 a gap between recordings that overlaps recorded footage (gap-reason race, fixed in 0.3.32; also the
      2026-11-10/12 late-gap defects)
  X03 a gap that ends before it starts, or a gap flagged clock_anomaly
  X04 camera time-label leap before 0.3.28: footage timed before its run was launched; a gap inside a file that
      is longer than the run itself
  X05 pictures possibly missing without a mark (before 0.3.29): a file whose largest time step is 4 or more of
      its run's usual steps, with no warning; fewer pictures decoded than packets
  X06 recordings that overlap each other (export summaries up to 0.3.32 counted them twice)
  X07 time basis: clock observations (synchronised or not, reference offset), clock steps, time corrections
      held back, files not timed from the run anchor
  X08 sound: runs whose FFmpeg command converted or copied sound, and sound events
  X09 retention: local originals deleted, and on which archive copies the deletion relied
  X10 the chain's start: records adopted at genesis (a chain started over existing rows), gaps in row numbers;
      'discrepancy' / 'protection_gap' entries the recorder itself chained (up to 0.3.32 a row left pending by
      one process could be chained as "changed outside the recorder" by another: a false alteration record)
  X11 a planned gap (schedule pause / motion standby) during which the recorder was restarted, or that ends
      only when a later failure is known (planned label over a stop or outage)
  X12 archive drives: copies not described by the drive's last index (the drive's index lags its files),
      copies LOST or TRANSFERRED, drive presence records
  X13 the "new recording log" step and what it removed
  X14 review exports made, with the versions that made them
  X15 (with --spool <copy of the recordings folder>) recording files that the log does not list (a file created
      just before an internal error was never registered, sealed or archived: 2026-11-12 low finding L47, not
      fixed in 0.3.33), and listed files that are not there although the log does not record their removal
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sqlite3
import statistics
import sys
from pathlib import Path

# Known defects by version range (inclusive). Sources: docs/REVIEW-2026-12-10.md, docs/HARDENING-2026-12-11.md,
# docs/03 sections 3 and 4.2.1, docs/branches/motion-recording.md, docs/11; validation/results/history/REPORT.md.
KNOWN = [
    ("H-GAPRACE", "0.3.0", "0.3.31", "a change of gap reason could be written ahead of files still being sealed: "
     "a planned gap over footage and a negative 'clock change' gap (needs pauses, motion or a storage-full stop)"),
    ("H-REBUILT", "0.3.0", "0.3.31", "'ledger verify --anchors-from' reported a log rebuilt from its first entry as "
     "INTACT; a log verification made with this version is not reliable when its notes say fingerprints were set "
     "aside as 'another recording log' / 'earlier installation'"),
    ("H-LEAP", "0.3.0", "0.3.27", "a camera whose time labels leap ahead: first seconds of a run timed hours early, "
     "a gap of hours logged inside the file that never happened"),
    ("H-PICTURES", "0.3.0", "0.3.28", "pictures lost to damaged camera data shorter than max_internal_gap_s left "
     "no mark (no pictures_missing / pictures_not_decodable entries before 0.3.29, released in 0.3.30)"),
    ("H-UNSIGNED", "0.3.18", "0.3.28", "installed from a full program folder without a signature check (docs/11 G5)"),
    ("H-NEWLOG", "0.3.27", "0.3.31", "'Start a new recording log' emptied every plugged-in archive drive, "
     "including other cameras' folders on a shared drive"),
    ("H-SUMMARY", "0.3.0", "0.3.32", "review-export summary: negative gaps printed as '-1 h 59 min'; overlapping "
     "recordings counted twice in the recorded-time total"),
    ("H-VERIFY-LENIENT", "0.3.0", "0.3.32", "log verification accepted entries the recorder never writes (kind "
     "not fitting its table, row data not exactly the protected columns, true/false for numbers)"),
    ("H-INDEX", "0.3.0", "0.3.32", "an archive drive's index (SHA256SUMS, archive_index.csv) could lag its files: "
     "not rewritten when copying stopped, at Safely remove, or for the full drive at a two-drive Swap"),
    ("H-RETENTION-DOCK", "0.3.0", "0.3.32", "with retention on, local originals could be deleted although their "
     "only archive copy was on a drive still in the dock (one missed scan counted it as gone)"),
    ("H-MOTION-0331", "0.3.0", "0.3.30", "motion detection defects fixed in 0.3.31: a restart dropped the running "
     "keep-recording timer; fail-safe recording stopped at the detector's first picture; a dropping or frozen "
     "detection stream looked healthy; decoder-thread delay; a detector without pictures was not reported "
     "outside motion periods"),
    ("H-AUDIO", "0.3.20", "0.3.33", "sound, when switched on, is converted to AAC by the recorder; the camera's "
     "own sound is not kept (docs/11 G2)"),
]


def vtuple(v: str | None) -> tuple:
    try:
        return tuple(int(x) for x in str(v).strip().split(".")[:3])
    except (TypeError, ValueError):
        return ()


def ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return _dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class Log:
    def __init__(self, path: Path) -> None:
        uri = path.resolve().as_uri() + "?mode=ro"
        self.c = sqlite3.connect(uri, uri=True)
        self.c.row_factory = sqlite3.Row
        self.tables = {r[0] for r in self.c.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def cols(self, table: str) -> set[str]:
        if table not in self.tables:
            return set()
        return {r[1] for r in self.c.execute(f"PRAGMA table_info({table})")}

    def q(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.c.execute(sql, params)]


def check_versions(log: Log) -> dict:
    if "recording_runs" not in log.tables:
        return {"id": "X01", "flag": False, "note": "no recording_runs table"}
    rows = log.q("SELECT app_version, ffmpeg_version, MIN(launched_utc) first, MAX(launched_utc) last, COUNT(*) n "
                 "FROM recording_runs GROUP BY app_version, ffmpeg_version ORDER BY first")
    versions = []
    for r in rows:
        v = vtuple(r["app_version"])
        defects = [k for k, lo, hi, _ in KNOWN if v and vtuple(lo) <= v <= vtuple(hi)]
        versions.append(dict(r, known_defects=defects))
    return {"id": "X01", "flag": any(v["known_defects"] for v in versions), "versions": versions,
            "legend": {k: d for k, _, _, d in KNOWN},
            "note": "app_version is the version string written by the program itself; tie it to a build only "
                    "through releases/<version>/release.json (no build hash is in logs before 0.3.33)"}


def _segments(log: Log) -> list[dict]:
    if "segments" not in log.tables:
        return []
    return [s for s in log.q("SELECT * FROM segments") if s.get("start_utc") and s.get("end_utc")]


def check_gap_over_footage(log: Log, tol: float) -> dict:
    gaps = log.q("SELECT * FROM recording_gaps WHERE end_utc IS NOT NULL AND start_utc IS NOT NULL "
                 "AND (kind IS NULL OR kind != 'within_segment')") if "recording_gaps" in log.tables else []
    segs = _segments(log)
    hits = []
    for g in gaps:
        gs, ge = ts(g["start_utc"]), ts(g["end_utc"])
        if gs is None or ge is None or ge <= gs:
            continue
        for s in segs:
            ss, se = ts(s["start_utc"]), ts(s["end_utc"])
            if ss is None or se is None:
                continue
            ov = min(ge, se) - max(gs, ss)
            if ov > tol:
                hits.append({"gap_id": g["gap_id"], "reason": g["reason"], "gap": [g["start_utc"], g["end_utc"]],
                             "segment_id": s["segment_id"], "run_id": s["run_id"],
                             "segment": [s["start_utc"], s["end_utc"]], "overlap_s": round(ov, 3)})
    return {"id": "X02", "flag": bool(hits), "hits": hits,
            "note": "a gap is a statement that nothing was recorded; footage inside it means the gap's reason "
                    "and/or extent is wrong (the footage itself is not affected)"}


def check_negative_gaps(log: Log) -> dict:
    if "recording_gaps" not in log.tables:
        return {"id": "X03", "flag": False}
    rows = log.q("SELECT * FROM recording_gaps WHERE clock_anomaly != 0 OR (end_utc IS NOT NULL AND "
                 "start_utc IS NOT NULL AND end_utc < start_utc) OR duration_s < 0")
    hits = [{"gap_id": r["gap_id"], "reason": r["reason"], "start_utc": r["start_utc"], "end_utc": r["end_utc"],
             "duration_s": r["duration_s"], "clock_anomaly": r["clock_anomaly"], "start_basis": r.get("start_basis"),
             "detail": r.get("detail")} for r in rows]
    return {"id": "X03", "flag": bool(hits), "hits": hits,
            "note": "a negative gap or clock_anomaly is either a real clock step (see X07) or a bookkeeping "
                    "defect (gap race up to 0.3.31; janitor retry up to 0.3.12); look at X02 for footage inside "
                    "the gap before it"}


def check_leap(log: Log) -> dict:
    if "recording_runs" not in log.tables:
        return {"id": "X04", "flag": False}
    runs = {r["run_id"]: r for r in log.q("SELECT * FROM recording_runs")}
    hits = []
    for s in _segments(log):
        r = runs.get(s["run_id"])
        if not r:
            continue
        lt, st = ts(r["launched_utc"]), ts(s["start_utc"])
        if lt is not None and st is not None and st < lt - 60:
            hits.append({"what": "footage timed before its run was launched", "segment_id": s["segment_id"],
                         "seq": s["seq"], "start_utc": s["start_utc"], "launched_utc": r["launched_utc"],
                         "seconds_before_launch": round(lt - st, 1), "app_version": r.get("app_version")})
    if "recording_gaps" in log.tables:
        for g in log.q("SELECT * FROM recording_gaps WHERE kind='within_segment'"):
            seg = log.q("SELECT run_id FROM segments WHERE segment_id IN (?, ?)",
                        (g.get("prev_segment_id"), g.get("next_segment_id")))
            r = runs.get(seg[0]["run_id"]) if seg else None
            if r and g["duration_s"] is not None:
                span = (ts(r["ended_utc"]) or ts(r["launched_utc"]) or 0) - (ts(r["launched_utc"]) or 0)
                if span >= 0 and g["duration_s"] > span + 60:
                    hits.append({"what": "gap inside a file longer than the whole run", "gap_id": g["gap_id"],
                                 "duration_s": g["duration_s"], "run_id": r["run_id"],
                                 "run_span_s": round(span, 1), "app_version": r.get("app_version")})
    jumps = log.q("SELECT ts_utc, detail FROM events WHERE code='camera_time_jump'") if "events" in log.tables else []
    return {"id": "X04", "flag": bool(hits), "hits": hits, "camera_time_jump_events": len(jumps),
            "note": "0.3.27 and earlier: the leap's file keeps its sealed hash, but its start time, its file name and "
                    "a gap inside it are wrong; the true start is about the run's launch time"}


def check_pictures(log: Log) -> dict:
    cols = log.cols("segments")
    if not {"max_pts_gap_s", "packet_count"} <= cols:
        return {"id": "X05", "flag": False, "note": "columns not present"}
    segs = log.q("SELECT segment_id, run_id, seq, warnings, max_pts_gap_s, packet_count, decoded_frame_count, "
                 "duration_s FROM segments WHERE max_pts_gap_s IS NOT NULL")
    by_run: dict[str, list[float]] = {}
    for s in segs:
        by_run.setdefault(s["run_id"], []).append(s["max_pts_gap_s"])
    marked = set()
    if "events" in log.tables:
        for e in log.q("SELECT detail FROM events WHERE code IN ('pictures_missing','pictures_not_decodable')"):
            try:
                marked.add(json.loads(e["detail"] or "{}").get("segment_id"))
            except ValueError:
                pass
    hits, fewer = [], []
    for s in segs:
        usual = statistics.median(by_run[s["run_id"]])
        warn = json.loads(s["warnings"] or "[]") if s["warnings"] else []
        if usual > 0 and s["max_pts_gap_s"] >= 4 * usual and s["max_pts_gap_s"] >= 0.1 \
                and "pictures_missing" not in warn and s["segment_id"] not in marked:
            hits.append({"segment_id": s["segment_id"], "seq": s["seq"], "max_pts_gap_s": s["max_pts_gap_s"],
                         "run_usual_step_s": usual, "warnings": warn, "packet_count": s["packet_count"],
                         "decoded_frame_count": s["decoded_frame_count"]})
        if s["decoded_frame_count"] is not None and s["packet_count"] and s["decoded_frame_count"] < s["packet_count"] \
                and s["segment_id"] not in marked:
            fewer.append({"segment_id": s["segment_id"], "packet_count": s["packet_count"],
                          "decoded_frame_count": s["decoded_frame_count"], "warnings": warn})
    return {"id": "X05", "flag": bool(hits or fewer), "large_step_unmarked": hits,
            "fewer_pictures_decoded_than_packets": fewer,
            "note": "max_pts_gap_s is the largest time step between packets of the file; a step of 4 or more of the "
                    "run's usual steps means about 3 or more pictures in a row are not in the file. It cannot show "
                    "WHY (camera, network); it says the file is not complete there. A run whose files all have "
                    "large steps (a camera that varies its rate) makes this check blind; re-check such files with "
                    "ffprobe."}


def check_overlaps(log: Log, tol: float) -> dict:
    segs = sorted(_segments(log), key=lambda s: ts(s["start_utc"]) or 0)
    hits = []
    for i, a in enumerate(segs):
        ae = ts(a["end_utc"])
        for b in segs[i + 1:]:
            bs = ts(b["start_utc"])
            if bs is None or ae is None or bs >= ae - tol:
                break
            hits.append({"a": a["segment_id"], "b": b["segment_id"], "overlap_s": round(ae - bs, 3),
                         "a_span": [a["start_utc"], a["end_utc"]], "b_span": [b["start_utc"], b["end_utc"]]})
    return {"id": "X06", "flag": bool(hits), "hits": hits[:200], "count": len(hits),
            "note": "overlapping recordings are a time problem in themselves; export summaries up to 0.3.32 "
                    "added their lengths twice"}


def check_time_basis(log: Log) -> dict:
    out: dict = {"id": "X07"}
    if "clock_observations" in log.tables:
        cols = log.cols("clock_observations")
        sync = "synchronized" if "synchronized" in cols else None
        if sync:
            out["observations_by_sync_state"] = log.q(
                f"SELECT {sync} AS synchronized, COUNT(*) n, MIN(observed_utc) first, MAX(observed_utc) last "
                f"FROM clock_observations GROUP BY {sync}")
        ref = [c for c in cols if "reference" in c or c.endswith("offset_s")]
        out["observation_columns_with_offsets"] = ref
        for c in ref:
            out[f"non_null_{c}"] = log.q(f"SELECT COUNT(*) n FROM clock_observations WHERE {c} IS NOT NULL")[0]["n"]
    if "events" in log.tables:
        out["clock_events"] = log.q("SELECT code, COUNT(*) n, MIN(ts_utc) first, MAX(ts_utc) last FROM events "
                                    "WHERE code IN ('clock_step','clock_step_service','clock_slew',"
                                    "'time_correction_limited','timeline_discontinuity','camera_time_jump') "
                                    "GROUP BY code")
    if "segments" in log.tables:
        out["segments_by_time_source"] = log.q("SELECT time_source, COUNT(*) n FROM segments GROUP BY time_source")
        out["segments_clock_anomaly"] = log.q("SELECT COUNT(*) n FROM segments WHERE clock_anomaly != 0")[0]["n"]
    if "recording_runs" in log.tables:
        out["runs_clock_anomaly"] = log.q("SELECT COUNT(*) n FROM recording_runs WHERE clock_anomaly != 0")[0]["n"]
    unsynced = sum(r["n"] for r in out.get("observations_by_sync_state", []) if r["synchronized"] in (0, None))
    out["flag"] = bool(unsynced or any(e["n"] for e in out.get("clock_events", []))
                       or out.get("segments_clock_anomaly") or out.get("runs_clock_anomaly"))
    out["note"] = ("times are the recording computer's clock; with no synchronisation and no reference offset, "
                   "they can only be stated as 'PC time, offset unknown' (docs/11 G1)")
    return out


def check_audio(log: Log) -> dict:
    runs = log.q("SELECT run_id, app_version, launched_utc, command_redacted FROM recording_runs") \
        if "command_redacted" in log.cols("recording_runs") else []
    conv, copy = [], []
    for r in runs:
        cmd = r["command_redacted"] or ""
        try:
            argv = json.loads(cmd) if cmd.startswith("[") else cmd.split()
        except ValueError:
            argv = cmd.split()
        s = " ".join(map(str, argv))
        if "-c:a aac" in s:
            conv.append(r["run_id"])
        elif "-c:a copy" in s:
            copy.append(r["run_id"])
    ev = log.q("SELECT code, COUNT(*) n, MIN(ts_utc) first, MAX(ts_utc) last FROM events WHERE code LIKE 'audio%' "
               "GROUP BY code") if "events" in log.tables else []
    return {"id": "X08", "flag": bool(conv or copy), "runs_converting_sound_to_aac": len(conv),
            "runs_copying_sound": len(copy), "audio_events": ev,
            "note": "converted sound is a derived product made by the recorder; the camera's original sound was not "
                    "kept. The file SHA-256 covers it from sealing on; the picture hashes do not"}


def check_retention(log: Log) -> dict:
    out: dict = {"id": "X09"}
    if "retention_deletions" in log.tables:
        out["deletions_by_state"] = log.q("SELECT state, COUNT(*) n, MIN(decided_utc) first, MAX(decided_utc) last "
                                          "FROM retention_deletions GROUP BY state")
        # 0.3.38: rows a person added for files already gone (sentinel.removed), not the retention rule
        out["stated_removed_by_hand"] = log.q("SELECT COUNT(*) n FROM retention_deletions WHERE reason LIKE "
                                              "'removed by hand%'")[0]["n"]
    if "local_deleted_utc" in log.cols("segments"):
        out["segments_deleted_locally"] = log.q("SELECT COUNT(*) n FROM segments WHERE local_deleted_utc IS NOT NULL")[0]["n"]
    out["flag"] = bool(out.get("segments_deleted_locally"))
    out["note"] = ("each deletion row names the archive copies it relied on (archive_copies JSON); up to 0.3.32 a "
                   "drive still in the dock could be counted as gone. Check that each relied-on copy is on a drive "
                   "that really left (archive_drive_sessions) and is still readable. Rows counted under "
                   "stated_removed_by_hand were added by a person for files already gone: they may have no copy")
    return out


def check_chain_start(log: Log) -> dict:
    out: dict = {"id": "X10"}
    if "ledger_chain" in log.tables:
        g = log.q("SELECT seq, record FROM ledger_chain WHERE kind='genesis' ORDER BY seq")
        gens = []
        for r in g:
            try:
                data = json.loads(r["record"]).get("data", {})
            except ValueError:
                data = {}
            gens.append({"seq": r["seq"], "adopted_rows": data.get("adopted_rows"),
                         "last_anchor_before_restart": data.get("last_anchor_before_restart")})
        out["genesis"] = gens
        out["entries_by_kind"] = log.q("SELECT kind, COUNT(*) n FROM ledger_chain GROUP BY kind")
        out["discrepancy_entries"] = [{"seq": r["seq"], "record": r["record"][:600]} for r in log.q(
            "SELECT seq, record FROM ledger_chain WHERE kind IN ('discrepancy','protection_gap') ORDER BY seq")]
    if "schema_meta" in log.tables:
        out["chain_genesis_utc"] = [r["value"] for r in log.q("SELECT value FROM schema_meta WHERE key='chain_genesis_utc'")]
    holes = {}
    for table, key in (("events", "event_id"), ("recording_gaps", "gap_id"), ("archive_copies", "copy_id")):
        if table in log.tables:
            ids = [r[key] for r in log.q(f"SELECT {key} FROM {table} ORDER BY {key}")]
            missing = sorted(set(range(ids[0], ids[-1] + 1)) - set(ids)) if ids else []
            if missing:
                holes[table] = {"missing_ids": missing[:50], "count": len(missing)}
    out["row_number_holes"] = holes
    adopted = any((x.get("adopted_rows") or 0) > 0 for x in out.get("genesis", []))
    out["flag"] = bool(adopted or holes or out.get("discrepancy_entries"))
    out["note"] = ("records adopted at the chain's genesis were not protected before then: a chain that starts over "
                   "existing rows is what a rebuilt log looks like (and what a log of a version before the chain "
                   "existed looks like). Missing row numbers mean rows were deleted or an insert was undone; "
                   "verify with tools/sentinel_verify.py and Sentinel 0.3.33 'ledger verify --anchors-from' against "
                   "every drive that left the computer")
    return out


def check_planned_over_restart(log: Log) -> dict:
    if "recording_gaps" not in log.tables or "events" not in log.tables:
        return {"id": "X11", "flag": False}
    starts = [ts(r["ts_utc"]) for r in log.q("SELECT ts_utc FROM events WHERE code='service_start'")]
    hits = []
    for g in log.q("SELECT * FROM recording_gaps WHERE reason IN ('scheduled_pause','motion_idle')"):
        gs, ge = ts(g["start_utc"]), ts(g["end_utc"])
        if gs is None:
            continue
        inside = [t for t in starts if t is not None and gs < t < (ge if ge is not None else float("inf"))]
        if inside:
            hits.append({"gap_id": g["gap_id"], "reason": g["reason"], "gap": [g["start_utc"], g["end_utc"]],
                         "recorder_starts_inside": len(inside)})
    return {"id": "X11", "flag": bool(hits), "hits": hits,
            "note": "a planned gap that contains a recorder start means the recorder was not running for part of "
                    "it; the label 'planned' then covers a stop (or an outage before it)"}


def check_archive(log: Log) -> dict:
    out: dict = {"id": "X12"}
    if "archive_copies" not in log.tables:
        out["flag"] = False
        return out
    out["copies_by_drive_state"] = log.q("SELECT drive_id, kind, state, COUNT(*) n, MAX(verified_utc) last_verified "
                                         "FROM archive_copies GROUP BY drive_id, kind, state")
    lag = []
    if "archive_indexes" in log.tables:
        for d in log.q("SELECT drive_id, MAX(generated_utc) last_index, MAX(generation) gen FROM archive_indexes "
                       "GROUP BY drive_id"):
            n = log.q("SELECT COUNT(*) n FROM archive_copies WHERE drive_id=? AND state='VERIFIED' AND verified_utc > ?",
                      (d["drive_id"], d["last_index"]))[0]["n"]
            if n:
                lag.append({"drive_id": d["drive_id"], "last_index_utc": d["last_index"], "generation": d["gen"],
                            "verified_copies_after_last_index": n})
        indexed = {r["drive_id"] for r in log.q("SELECT DISTINCT drive_id FROM archive_indexes")}
        for d in log.q("SELECT drive_id, COUNT(*) n FROM archive_copies WHERE state='VERIFIED' GROUP BY drive_id"):
            if d["drive_id"] not in indexed:
                lag.append({"drive_id": d["drive_id"], "last_index_utc": None, "verified_copies_after_last_index": d["n"]})
    out["index_lag"] = lag
    if "archive_drive_sessions" in log.tables:
        out["sessions"] = log.q("SELECT drive_id, gone_how, COUNT(*) n, MAX(seen_utc) last_seen "
                                "FROM archive_drive_sessions GROUP BY drive_id, gone_how")
    out["flag"] = bool(lag) or any(r["state"] != "VERIFIED" for r in out["copies_by_drive_state"])
    out["note"] = ("copies verified after the drive's last index generation are on the drive but not in its "
                   "SHA256SUMS.txt / archive_index.csv (the journal may list them). A manual office check that "
                   "reads only SHA256SUMS.txt will call them unlisted; use tools/sentinel_verify.py drive")
    return out


def check_newlog(log: Log) -> dict:
    if "events" not in log.tables:
        return {"id": "X13", "flag": False}
    ev = log.q("SELECT event_id, ts_utc, detail FROM events WHERE code='recording_log_started' ORDER BY event_id")
    rows = []
    for e in ev:
        try:
            d = json.loads(e["detail"] or "{}")
        except ValueError:
            d = {}
        rows.append({"event_id": e["event_id"], "ts_utc": e["ts_utc"], "who": d.get("who"),
                     "previous_log": d.get("previous_log"), "keys": sorted(d)})
    return {"id": "X13", "flag": bool(rows), "events": rows,
            "note": "the first entry of a new log says what was set aside and what was removed from the computer "
                    "and from plugged-in archive drives; up to 0.3.31 a plugged-in drive was emptied whole"}


def check_exports(log: Log) -> dict:
    if "export_batches" not in log.tables:
        return {"id": "X14", "flag": False}
    cols = log.cols("export_batches")
    pick = [c for c in ("batch_id", "state", "created_utc", "interval_start_utc", "interval_end_utc", "drive_id",
                        "operator", "app_version") if c in cols]
    rows = log.q(f"SELECT {', '.join(pick)} FROM export_batches") if pick else []
    return {"id": "X14", "flag": bool(rows), "batches": rows,
            "note": "summaries of exports made up to 0.3.32 may misstate negative gaps and double-count overlaps "
                    "(X03, X06 inside the export interval)"}


def check_spool(log: Log, spool: Path) -> dict:
    cols = log.cols("segments")
    rows = log.q("SELECT segment_id, rel_path, state" + (", local_deleted_utc" if "local_deleted_utc" in cols else "")
                 + " FROM segments")
    listed = {str(r["rel_path"]).replace("\\", "/"): r for r in rows if r["rel_path"]}
    media = {".ts", ".mp4", ".mkv", ".m2ts"}
    present = {p.relative_to(spool).as_posix() for p in spool.rglob("*") if p.is_file() and p.suffix.lower() in media}
    unlisted = sorted(present - set(listed))
    missing = sorted(k for k, r in listed.items() if k not in present and not r.get("local_deleted_utc"))
    return {"id": "X15", "flag": bool(unlisted or missing), "files_not_in_log": unlisted[:200],
            "listed_but_absent": missing[:200], "counts": [len(unlisted), len(missing)],
            "note": "a recording file the log does not list was never sealed (no hash), never archived and is in no "
                    "export; hash it now and document it as unsealed. A listed file that is absent without a "
                    "retention record is missing evidence (or the copy given to you is incomplete)"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("db")
    ap.add_argument("--json")
    ap.add_argument("--tolerance", type=float, default=0.5)
    ap.add_argument("--spool", help="a copy of the recordings (spool) folder, for X15")
    a = ap.parse_args(argv)
    try:
        log = Log(Path(a.db))
        log.q("SELECT 1")
    except sqlite3.Error as exc:
        print(f"cannot read {a.db}: {exc}", file=sys.stderr)
        return 3
    results = [check_versions(log), check_gap_over_footage(log, a.tolerance), check_negative_gaps(log),
               check_leap(log), check_pictures(log), check_overlaps(log, a.tolerance), check_time_basis(log),
               check_audio(log), check_retention(log), check_chain_start(log), check_planned_over_restart(log),
               check_archive(log), check_newlog(log), check_exports(log)]
    if a.spool:
        results.append(check_spool(log, Path(a.spool)))
    for r in results:
        print(f"{r['id']}: {'FLAGGED' if r.get('flag') else 'nothing found'}")
        for k, v in r.items():
            if k in ("id", "flag", "legend", "note"):
                continue
            if v in ([], {}, None, 0):
                continue
            txt = json.dumps(v, default=str)
            print(f"   {k}: {txt[:1500]}{' ...' if len(txt) > 1500 else ''}")
        if r.get("flag") and r.get("note"):
            print(f"   note: {r['note']}")
    if a.json:
        Path(a.json).write_text(json.dumps(results, indent=1, default=str), "utf-8")
    return 1 if any(r.get("flag") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
