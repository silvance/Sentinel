"""Review-drive batch planning (docs/04 §6).

Interval: ``[start, end]`` where *start* is the end of the latest COMPLETE review batch for the
camera (on any drive), or the first recording if there is none, and *end* is the latest sealed
footage — capped at the first footage that is not yet sealed, so a segment still being written
or awaiting validation can never be skipped. Successive exports therefore leave no holes.

Eligible: ``FINALIZED`` / ``INTERRUPTED`` segments wholly inside the interval and not already
verified on this drive by a COMPLETE batch, plus *late* segments (sealed after an earlier
export had already passed their time, e.g. recovered after a crash) that no COMPLETE batch on
any drive contains. ``CORRUPT`` segments go to ``Quarantine/``.

Reviewer MP4s (pure function :func:`group_segments`): consecutive segments are joined only if
they are from the same recording run, consecutive in sequence, touch in time, have the same
codec / resolution / pixel format, start in the same local hour (and UTC offset), and no gap row
lies between them. A segment containing an internal gap gets a file of its own, so a gap always
starts a new file and is named in the manifest.

Space: units (one MP4 group with its originals, or one quarantined segment) are taken oldest
first while the estimate fits the free space; if the drive is too small the interval ends at the
first unit left out, and the next export continues from there.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..clock import parse_iso_utc
from ..db import Ledger
from ..recorder import audio as audio_mod
from . import layout
from .ledger import B_COMPLETE, I_VERIFIED, NewItem
from .media import audio_codec_of

CONTIGUITY_TOL_S = 0.5
DOC_RESERVE_BYTES = 8 * 1024 * 1024
MARGIN_FRACTION = 0.02
MAX_ATTEMPTS_LISTED = 20        # connection attempts inside one gap that the manifest lists one by one
MIN_MARGIN_BYTES = 64 * 1024 * 1024
PLAYABLE = ("FINALIZED", "INTERRUPTED")
TERMINAL = ("FINALIZED", "INTERRUPTED", "CORRUPT")


class PlanError(RuntimeError):
    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail or {}


@dataclass
class Group:
    segments: list[dict[str, Any]]
    internal_gap: bool = False

    @property
    def start(self) -> float:
        return parse_iso_utc(self.segments[0]["start_utc"])

    @property
    def end(self) -> float:
        return parse_iso_utc(self.segments[-1]["end_utc"])


@dataclass
class Plan:
    camera_id: str
    interval_start_utc: str
    interval_end_utc: str
    items: list[NewItem]
    groups: list[dict[str, Any]]
    gaps: list[dict[str, Any]]
    coverage: dict[str, Any]
    warnings: list[dict[str, Any]] = field(default_factory=list)
    planned_bytes: int = 0
    segments: dict[str, dict[str, Any]] = field(default_factory=dict)
    motion: list[dict[str, Any]] = field(default_factory=list)   # motion periods within the exported videos

    def to_json(self) -> dict[str, Any]:
        return {"groups": self.groups, "gaps": self.gaps, "coverage": self.coverage, "warnings": self.warnings,
                "planned_bytes": self.planned_bytes, "segments": self.segments, "motion": self.motion}


# Segment metadata frozen into the batch at planning time, so a resumed batch (and its
# regenerated manifest) never depends on ledger rows that the recorder fills in later.
SNAPSHOT_FIELDS = ("segment_id", "camera_id", "run_id", "seq", "rel_path", "state", "start_utc", "end_utc",
                   "duration_s", "time_source", "sha256", "size_bytes", "sealed_utc", "video_codec", "width",
                   "height", "pix_fmt", "content_sha256", "content_hash_method", "decoded_frame_count",
                   "framehash_rel_path", "framehash_sha256", "packet_count", "keyframe_count", "interrupted",
                   "clock_anomaly", "warnings")


def snapshot(s: dict[str, Any]) -> dict[str, Any]:
    d = {k: s.get(k) for k in SNAPSHOT_FIELDS}
    d["audio_codec"] = audio_codec_of(s)        # sound recorded with the video (2026-11-18), or None
    return d


# ------------------------------------------------------------------------------ pure helpers
def _params(s: dict[str, Any]) -> tuple[Any, ...]:
    # Sound is part of it: a review video is joined only from recordings that all have the same sound (or none),
    # so each video either has sound throughout or not at all.
    return (s.get("video_codec"), s.get("width"), s.get("height"), s.get("pix_fmt"), audio_codec_of(s))


def _overlaps(a0: float, a1: float, b0: float | None, b1: float | None) -> bool:
    lo = b0 if b0 is not None else float("-inf")
    hi = b1 if b1 is not None else float("inf")
    return lo < a1 and hi > a0


def _t(v: str | None) -> float | None:
    return parse_iso_utc(v) if v else None


def group_segments(segments: list[dict[str, Any]], gaps: list[dict[str, Any]], tz: ZoneInfo,
                   tol: float = CONTIGUITY_TOL_S) -> list[Group]:
    """Split playable segments (sorted by start) into reviewer-file groups. See module doc."""
    internal = {g["prev_segment_id"] for g in gaps if g.get("kind") == "within_segment" and g.get("prev_segment_id")}
    groups: list[Group] = []
    cur: Group | None = None
    for s in segments:
        sid = s["segment_id"]
        if sid in internal:
            groups.append(Group([s], internal_gap=True))
            cur = None
            continue
        if cur is not None and _joinable(cur, s, gaps, tz, tol):
            cur.segments.append(s)
            continue
        cur = Group([s])
        groups.append(cur)
    return groups


def _joinable(g: Group, s: dict[str, Any], gaps: list[dict[str, Any]], tz: ZoneInfo, tol: float) -> bool:
    p = g.segments[-1]
    if p["run_id"] != s["run_id"] or int(s["seq"]) != int(p["seq"]) + 1:
        return False
    if _params(p) != _params(s):
        return False
    p_end, s_start = parse_iso_utc(p["end_utc"]), parse_iso_utc(s["start_utc"])
    if abs(s_start - p_end) > tol:
        return False
    if layout.hour_key(s_start, tz) != layout.hour_key(g.start, tz):
        return False
    # The joint between the two segments, never reaching past the start of p or the end of s
    # (a very short s followed by a gap must not look as if the gap were before it).
    lo = max(parse_iso_utc(p["start_utc"]), min(p_end, s_start) - tol / 2)
    hi = min(parse_iso_utc(s["end_utc"]), max(p_end, s_start) + tol / 2)
    for gap in gaps:
        if gap.get("kind") == "between_runs" and (gap.get("prev_segment_id") == p["segment_id"]
                                                  or gap.get("next_segment_id") == s["segment_id"]):
            return False
        if gap.get("prev_segment_id") == s["segment_id"] or gap.get("next_segment_id") == p["segment_id"]:
            continue   # a gap after s or before p is not between them
        g0, g1 = _t(gap.get("start_utc")), _t(gap.get("end_utc"))
        if g0 is None and g1 is None:
            continue
        positive = g0 is None or g1 is None or g1 > g0
        if positive and _overlaps(lo, hi, g0, g1):   # any recorded gap reaching into the joint
            return False
    return True


def _union_length(spans: list[tuple[float, float]]) -> float:
    """Total length covered by ``spans``, each moment counted once."""
    total, end = 0.0, float("-inf")
    for a, b in sorted(spans):
        if b > end:
            total += b - max(a, end)
            end = b
    return total


def unaccounted(start: float, end: float, spans: list[tuple[float, float]], min_hole_s: float = 1.0) -> list[tuple[float, float]]:
    """Parts of [start, end] covered by neither footage nor a recorded gap (should be none)."""
    holes = []
    t = start
    for a, b in sorted(spans):
        if b <= t:
            continue
        if a > t:
            holes.append((t, min(a, end)))
        t = max(t, b)
        if t >= end:
            break
    if t < end:
        holes.append((t, end))
    return [(a, b) for a, b in holes if b - a >= min_hole_s]


def _stuck(seg: dict[str, Any]) -> bool:
    """A recording the finalizer has given up on (sealed again only by a restart's recovery)."""
    from ..recorder.finalizer import MAX_FINALIZE_ATTEMPTS

    return int(seg.get("finalize_attempts") or 0) >= MAX_FINALIZE_ATTEMPTS


# ------------------------------------------------------------------------------ planner
class Planner:
    def __init__(self, ledger: Ledger, spool: Path, camera_id: str, tz: ZoneInfo) -> None:
        self.ledger = ledger
        self.spool = spool
        self.camera_id = camera_id
        self.tz = tz

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.ledger.query(sql, params)]

    def interval(self, prev_end: str | None) -> tuple[str | None, str | None]:
        cam = self.camera_id
        marks = ",".join("?" for _ in TERMINAL)
        start = prev_end
        if start is None:
            r = self._rows(f"SELECT MIN(start_utc) v FROM segments WHERE camera_id=? AND state IN ({marks}) "
                           "AND start_utc IS NOT NULL", (cam, *TERMINAL))
            start = r[0]["v"] if r else None
        r = self._rows(f"SELECT MAX(end_utc) v FROM segments WHERE camera_id=? AND state IN ({marks}) "
                       "AND end_utc IS NOT NULL", (cam, *TERMINAL))
        end = r[0]["v"] if r else None
        if end is None:
            return start, None
        caps = []
        for s in self._rows(f"SELECT * FROM segments WHERE camera_id=? AND state NOT IN ({marks})", (cam, *TERMINAL)):
            if _stuck(s):
                # Review 2026-11-12: a recording the finalizer gave up on stayed un-sealed until the next restart
                # and stopped every later export at its start ("no new recordings"). Export past it; the plan
                # names it (footage_not_sealed) and it follows as a late recording once it is sealed.
                continue
            if s["start_utc"]:
                caps.append(s["start_utc"])
                continue
            prev = self._rows("SELECT MAX(end_utc) v FROM segments WHERE run_id=? AND seq<? AND end_utc IS NOT NULL",
                              (s["run_id"], s["seq"]))
            if prev and prev[0]["v"]:
                caps.append(prev[0]["v"])
                continue
            run = self._rows("SELECT anchor_utc, launched_utc FROM recording_runs WHERE run_id=?", (s["run_id"],))
            if run:
                caps.append(run[0]["anchor_utc"] or run[0]["launched_utc"])
        if caps:
            end = min(end, min(caps))
        return start, end

    def plan(self, drive_id: str, prev_end: str | None, free_bytes: int) -> Plan | None:
        start, end = self.interval(prev_end)
        cam = self.camera_id
        marks = ",".join("?" for _ in TERMINAL)
        not_on_drive = ("NOT EXISTS (SELECT 1 FROM export_items i JOIN export_batches b ON b.batch_id=i.batch_id "
                        "WHERE i.segment_id=s.segment_id AND i.kind IN ('original','quarantine') AND i.state=? "
                        "AND b.state=? AND b.drive_id=?)")
        not_anywhere = ("NOT EXISTS (SELECT 1 FROM export_items i JOIN export_batches b ON b.batch_id=i.batch_id "
                        "WHERE i.segment_id=s.segment_id AND i.kind IN ('original','quarantine') AND i.state=? "
                        "AND b.state=?)")
        main: list[dict[str, Any]] = []
        if start is not None and end is not None and start < end:
            main = self._rows(f"SELECT s.*, s.rowid AS rid FROM segments s WHERE s.camera_id=? AND s.state IN ({marks}) "
                              f"AND s.start_utc >= ? AND s.end_utc <= ? AND s.local_deleted_utc IS NULL AND {not_on_drive} "
                              f"ORDER BY s.start_utc, s.rowid",
                              (cam, *TERMINAL, start, end, I_VERIFIED, B_COMPLETE, drive_id))
        late: list[dict[str, Any]] = []
        if prev_end is not None:
            late = self._rows(f"SELECT s.*, s.rowid AS rid FROM segments s WHERE s.camera_id=? AND s.state IN ({marks}) "
                              f"AND (s.start_utc IS NULL OR s.start_utc < ?) AND s.local_deleted_utc IS NULL AND {not_anywhere} "
                              f"ORDER BY s.start_utc, s.rowid", (cam, *TERMINAL, prev_end, I_VERIFIED, B_COMPLETE))
        for s in late:
            s["late"] = True
        if not main and not late:
            return None
        if start is None or end is None or start > end:
            start = end = prev_end or (main or late)[0]["start_utc"] or ""

        warnings: list[dict[str, Any]] = []
        if start and end:
            # Originals removed locally by the retention rule (verified on archive drives) cannot be exported
            # from this computer; they are named in the manifest instead of failing the export.
            gone = self._rows(f"SELECT segment_id, start_utc, end_utc FROM segments s WHERE s.camera_id=? AND "
                              f"s.state IN ({marks}) AND s.local_deleted_utc IS NOT NULL AND s.start_utc >= ? AND "
                              f"s.end_utc <= ? ORDER BY s.rowid", (cam, *TERMINAL, start, end))
            gone, by_hand = self._split_removed(gone)
            if by_hand:
                warnings.append(self._by_hand_warning("footage_removed_by_hand", by_hand))
            if gone:
                warnings.append({"code": "footage_only_on_archive_drive", "segment_ids": [g["segment_id"] for g in gone],
                                 "message": "Some recordings in this period are kept only on archive drives and are "
                                            "not on this review drive.", "seconds": None})
        if prev_end is not None:
            # (review 2026-11-10) Late segments (completed after an earlier export had passed their time)
            # that the retention rule removed before any export took them: lie before this interval, so
            # the warning above misses them. Named once, in the first export after their removal.
            late_gone = self._rows(f"SELECT segment_id, start_utc, end_utc FROM segments s WHERE s.camera_id=? AND "
                                   f"s.state IN ({marks}) AND (s.start_utc IS NULL OR s.start_utc < ?) AND "
                                   f"s.local_deleted_utc IS NOT NULL AND {not_anywhere} ORDER BY s.rowid",
                                   (cam, *TERMINAL, prev_end, I_VERIFIED, B_COMPLETE))
            named = self._named_as_archive_only()
            late_gone, late_by_hand = self._split_removed([g for g in late_gone if g["segment_id"] not in named])
            if late_by_hand:
                warnings.append(self._by_hand_warning("late_footage_removed_by_hand", late_by_hand))
            if late_gone:
                warnings.append({"code": "late_footage_only_on_archive_drive",
                                 "segment_ids": [g["segment_id"] for g in late_gone],
                                 "periods": [{"start_utc": g["start_utc"], "end_utc": g["end_utc"]} for g in late_gone],
                                 "message": "Some recordings that were completed after an earlier export (for example "
                                            "after a restart) were removed from this computer before they could be "
                                            "exported. They are kept only on archive drives and are not on this "
                                            "review drive.", "seconds": None})
        stuck = [x for x in self._rows(f"SELECT segment_id, start_utc, end_utc, finalize_attempts FROM segments "
                                       f"WHERE camera_id=? AND state NOT IN ({marks}) AND start_utc IS NOT NULL",
                                       (cam, *TERMINAL)) if _stuck(x)]
        stuck = [x for x in stuck
                 if start and end and x["start_utc"] < end and (x["end_utc"] or x["start_utc"]) > start]
        if stuck:
            warnings.append({"code": "footage_not_sealed", "segment_ids": [x["segment_id"] for x in stuck],
                             "periods": [{"start_utc": x["start_utc"], "end_utc": x["end_utc"]} for x in stuck],
                             "message": "Some recordings in this period could not be sealed (alert V-001), so they are "
                                        "not on this review drive. They stay on this computer and are exported to a "
                                        "later review drive once they are sealed.", "seconds": None})
        all_gaps = self._rows("SELECT * FROM recording_gaps WHERE camera_id=? ORDER BY gap_id", (cam,))
        late_ids = {s["segment_id"] for s in late}

        units: list[tuple[float, int, list[NewItem], dict[str, Any] | None, str]] = []
        playable = [s for s in late + main if s["state"] in PLAYABLE and s["start_utc"] and s["end_utc"]]
        playable.sort(key=lambda s: (s["start_utc"], s["rid"]))
        groups = group_segments(playable, all_gaps, self.tz)
        used_names: set[str] = set()
        for g in groups:
            for s in g.segments:
                self._check_source(s)
            items: list[NewItem] = []
            for s in g.segments:
                items.extend(self._original_items(s, "original", "framehash", layout.original_rel_path))
            name = layout.mp4_rel_path(g.start, g.end, self.tz)
            n = 2
            while name.lower() in used_names:
                name = layout.mp4_rel_path(g.start, g.end, self.tz, suffix=f"_{n}")
                n += 1
            used_names.add(name.lower())
            src_bytes = sum(int(s["size_bytes"] or 0) for s in g.segments)
            flags = sorted({w for s in g.segments for w in _segment_flags(s)} | ({"internal_gap"} if g.internal_gap else set()))
            meta = {"dest_rel_path": name, "start_utc": g.segments[0]["start_utc"], "end_utc": g.segments[-1]["end_utc"],
                    "segments": [s["segment_id"] for s in g.segments], "flags": flags,
                    "late": any(s["segment_id"] in late_ids for s in g.segments)}
            items.append(NewItem("mp4", name, sources=meta["segments"], planned_bytes=src_bytes,
                                 detail={"flags": flags, "start_utc": meta["start_utc"], "end_utc": meta["end_utc"]}))
            units.append((g.start, len(units), items, meta, g.segments[0]["start_utc"]))
        for s in late + main:
            if s["state"] != "CORRUPT":
                continue
            if not s["sha256"] or not (self.spool / s["rel_path"]).exists():
                warnings.append({"code": "corrupt_segment_file_missing", "segment_id": s["segment_id"],
                                 "message": "A damaged recording file was missing and could not be exported."})
                continue
            items = self._original_items(s, "quarantine", "quarantine_framehash", layout.quarantine_rel_path)
            t0 = parse_iso_utc(s["start_utc"]) if s["start_utc"] else float("-inf")
            units.append((t0, len(units), items, None, s["start_utc"] or start))
        units.sort(key=lambda u: (u[0], u[1]))

        budget = free_bytes - DOC_RESERVE_BYTES
        chosen: list[tuple[float, int, list[NewItem], dict[str, Any] | None, str]] = []
        need = 0
        for u in units:
            cost = sum(i.planned_bytes for i in u[2])
            total = need + cost
            if total + max(MIN_MARGIN_BYTES, int(total * MARGIN_FRACTION)) > budget:
                if not chosen:
                    raise PlanError("E-001", "the review drive is too small for the first recording",
                                    {"free_bytes": free_bytes, "needed_bytes": total})
                end = max(start, min(end, u[4]))
                warnings.append({"code": "drive_too_small", "message":
                                 "This drive was too small for all recordings. The export ends early; "
                                 "export the rest to another drive.", "export_ends_utc": end})
                break
            need = total
            chosen.append(u)
        items_out = [i for u in chosen for i in u[2]]
        group_meta = [u[3] for u in chosen if u[3] is not None]

        s_t, e_t = parse_iso_utc(start), parse_iso_utc(end)
        late_spans = [(parse_iso_utc(s["start_utc"]), parse_iso_utc(s["end_utc"])) for s in late
                      if s["start_utc"] and s["end_utc"]]
        gaps = []
        for g in all_gaps:
            g0, g1 = g["start_utc"], g["end_utc"]
            in_interval = (g0 is None or g0 <= end) and (g1 is None or g1 >= start)
            near_late = g["prev_segment_id"] in late_ids or g["next_segment_id"] in late_ids or any(
                _overlaps(a, b, _t(g0), _t(g1)) for a, b in late_spans)
            if in_interval or near_late:
                gaps.append({k: g[k] for k in ("gap_id", "kind", "start_utc", "end_utc", "duration_s", "reason",
                                               "prev_segment_id", "next_segment_id", "attempts", "clock_anomaly")}
                            | {"open": g1 is None} | self._attempts_in(cam, g))

        # Coverage of the interval by footage (all sealed segments, exported now or before) and gaps.
        spans: list[tuple[float, float]] = []
        playable_spans: list[tuple[float, float]] = []
        for s in self._rows(f"SELECT start_utc, end_utc, state FROM segments WHERE camera_id=? AND state IN ({marks}) "
                            "AND start_utc IS NOT NULL AND end_utc IS NOT NULL AND start_utc <= ? AND end_utc >= ?",
                            (cam, *TERMINAL, end, start)):
            spans.append((parse_iso_utc(s["start_utc"]), parse_iso_utc(s["end_utc"])))
            if s["state"] in PLAYABLE:
                playable_spans.append(spans[-1])
        # (hardening 2026-12-11; review 2026-12-10 finding 8) Recorded time counts each moment once, and only
        # recordings that can be played: a damaged one is listed as a corrupt_segment gap instead. Recordings
        # whose times overlap (back-to-back clips) are a clock or timing problem; the overlap is stated apart.
        clipped = [(max(a, s_t), min(b, e_t)) for a, b in playable_spans if min(b, e_t) > max(a, s_t)]
        recorded = _union_length(clipped)
        overlap = sum(b - a for a, b in clipped) - recorded
        for x in stuck:              # named above (footage_not_sealed), not "neither recordings nor a gap"
            if x["end_utc"]:
                spans.append((parse_iso_utc(x["start_utc"]), parse_iso_utc(x["end_utc"])))
        for g in gaps:
            g0 = _t(g["start_utc"]) if g["start_utc"] else s_t
            g1 = _t(g["end_utc"]) if g["end_utc"] else e_t
            spans.append((g0, g1))
        holes = unaccounted(s_t, e_t, spans)
        coverage = {"interval_s": round(e_t - s_t, 3), "recorded_s": round(recorded, 3),
                    "overlap_s": round(overlap, 3),
                    "unaccounted": [{"start_epoch": a, "end_epoch": b, "duration_s": round(b - a, 3)} for a, b in holes]}
        if overlap >= 1.0:          # below a second: the known back-to-back clip case, shown in the gap list
            warnings.append({"code": "recordings_overlap", "message":
                             f"Some recordings overlap in time ({round(overlap, 1)} s in all): their recorded times "
                             "disagree, which is a clock or timing problem. Times near those points may be off by "
                             "up to that much.", "seconds": round(overlap, 3)})
        if holes:
            warnings.append({"code": "unaccounted_time", "message":
                             "Part of the export period has neither recordings nor a recorded gap. "
                             "Treat it as missing.", "seconds": round(sum(b - a for a, b in holes), 3)})
        if any(i.segment_id in late_ids for i in items_out):
            warnings.append({"code": "late_segments", "message":
                             "Some recordings were completed after an earlier export had already covered their "
                             "time. They are included in this export."})
        exported_ids = {i.segment_id for i in items_out if i.segment_id}
        for s in late + main:
            if s.get("clock_anomaly") and s["segment_id"] in exported_ids:
                # F-VID-1 (2026-12-12): the flag also marks times estimated from the file date.
                estimated = "time_from_file_mtime" in (s.get("warnings") or "")
                warnings.append({"code": "clock_anomaly", "segment_id": s["segment_id"], "message":
                                 "This recording's times were estimated from the file date, not measured from the "
                                 "video; they may be inaccurate." if estimated else
                                 "The system clock was changed while this recording was made; its times may be "
                                 "inaccurate."})
        for s in late + main:
            if s["segment_id"] in exported_ids:
                w = unreferenced_warning(s, self.tz)
                if w is not None:
                    warnings.append(w)
        used = exported_ids | {sid for i in items_out for sid in (i.sources or [])}
        snap = {s["segment_id"]: snapshot(s) for s in late + main if s["segment_id"] in used}
        # What the stored sound was made from (validation 2026-12-12, F-AUD-4), frozen with the snapshot so a
        # regenerated manifest says the same.
        sources = self._audio_sources({d["run_id"] for d in snap.values() if d.get("audio_codec")})
        rows = {s["segment_id"]: s for s in late + main}
        for d in snap.values():
            if d.get("audio_codec"):
                d["audio_source"] = sources.get(d["run_id"])
                elsewhere = self._sound_elsewhere(rows[d["segment_id"]])
                if elsewhere is not None:
                    d["native_sound_elsewhere"] = elsewhere
        return Plan(cam, start, end, items_out, group_meta, gaps, coverage, warnings,
                    planned_bytes=sum(i.planned_bytes for i in items_out), segments=snap,
                    motion=self._motion(cam, group_meta))

    def _split_removed(self, gone: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """(kept on archive drives, stated to have been removed by hand and with no checked archive copy) of the
        recordings that were removed from this computer (sentinel.removed, 0.3.38)."""
        from ..removed import is_by_hand

        kept, lost = [], []
        for g in gone:
            why = self._rows("SELECT reason FROM retention_deletions WHERE segment_id=? ORDER BY deletion_id DESC LIMIT 1",
                             (g["segment_id"],))
            if why and is_by_hand(why[0]["reason"]) and not self._rows(
                    "SELECT 1 FROM archive_copies WHERE segment_id=? AND kind IN ('original','quarantine') AND "
                    "state IN ('VERIFIED','TRANSFERRED') LIMIT 1", (g["segment_id"],)):
                lost.append({**g, "reason": why[0]["reason"]})
            else:
                kept.append(g)
        return kept, lost

    @staticmethod
    def _by_hand_warning(code: str, gone: list[dict[str, Any]]) -> dict[str, Any]:
        reasons = list(dict.fromkeys(g["reason"] for g in gone))
        return {"code": code, "segment_ids": [g["segment_id"] for g in gone],
                "periods": [{"start_utc": g["start_utc"], "end_utc": g["end_utc"]} for g in gone], "reasons": reasons,
                "seconds": None,
                "message": f"{len(gone)} recording(s) were made but are not on this review drive: they were removed "
                           "from the recording computer by hand, and the recording log lists no copy of them on an "
                           f"archive drive. The recording log says: {'; '.join(reasons)}."}

    def _named_as_archive_only(self) -> set[str]:
        """Segment ids already named as not on this computer any more (kept only on archive drives, or removed by
        hand) by a COMPLETE export."""
        out: set[str] = set()
        for r in self._rows("SELECT plan FROM export_batches WHERE camera_id=? AND purpose='review' AND state=?",
                            (self.camera_id, B_COMPLETE)):
            try:
                plan = json.loads(r["plan"] or "{}")
            except ValueError:
                continue
            for w in plan.get("warnings") or []:
                if isinstance(w, dict) and w.get("code") in ("footage_only_on_archive_drive",
                                                             "late_footage_only_on_archive_drive",
                                                             "footage_removed_by_hand", "late_footage_removed_by_hand"):
                    out.update(str(x) for x in w.get("segment_ids") or [])
        return out

    def _sound_elsewhere(self, s: dict[str, Any]) -> dict[str, Any] | None:
        """For a recording with sound that has no native sound file of its own, in a run that has native sound
        files (0.3.38, validation O-2): the run's sealed sound files that cover its time on the run's timeline.
        None: it has its own, or the run kept no native sound. A sound file goes with the video file of the same
        number and the two kinds are cut at different moments, so a run that ends just after a video file began
        can leave that video file without one; the export must not then say the camera's own sound was not kept.
        Frozen with the snapshot, like ``audio_source``."""
        if self._rows("SELECT 1 FROM audio_files WHERE segment_id=? LIMIT 1", (s["segment_id"],)):
            return None
        sound = self._rows("SELECT audio_id, rel_path, sha256, segment_id, stream_start_s, stream_end_s FROM "
                           "audio_files WHERE run_id=? AND sha256 IS NOT NULL ORDER BY seq", (s["run_id"],))
        if not sound:
            return None
        a, b = s.get("stream_start_s"), s.get("stream_end_s")
        files = [{"audio_id": r["audio_id"], "file": str(r["rel_path"]).rsplit("/", 1)[-1], "sha256": r["sha256"],
                  "goes_with_segment_id": r["segment_id"]}
                 for r in sound
                 if None not in (a, b, r["stream_start_s"], r["stream_end_s"])
                 and float(r["stream_start_s"]) < float(b) and float(r["stream_end_s"]) > float(a)]
        return {"files": files}

    def _audio_sources(self, run_ids: set[str]) -> dict[str, dict[str, Any]]:
        """Per recording run with sound: whether the recorder converted it and what the camera sent, from the
        run's ``audio_source`` event (0.3.34 on). For older runs only the setting may be known, from the run's
        ``audio_recorded`` event; the camera's format then is not."""
        if not run_ids:
            return {}
        marks = ",".join("?" for _ in run_ids)
        rows = self._rows(f"SELECT code, detail FROM events WHERE code IN ('audio_source','audio_recorded') AND "
                          f"json_extract(detail, '$.run_id') IN ({marks}) ORDER BY event_id", tuple(sorted(run_ids)))
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            try:
                d = json.loads(r["detail"] or "{}")
            except ValueError:
                continue
            rid = d.get("run_id")
            if r["code"] == "audio_source":
                cam = d.get("camera_sound") or None
                out[rid] = {"converted_by_recorder": d.get("converted_by_recorder"),
                            "audio_format": d.get("audio_format"),
                            "camera_sound": cam, "camera_words": audio_mod.camera_words(cam),
                            "recorded_in_log": True}
            elif rid not in out:
                fmt = d.get("audio_format")        # "aac" always re-encodes; "copy" keeps the camera's stream
                out[rid] = {"converted_by_recorder": {"aac": True, "copy": False}.get(fmt), "audio_format": fmt,
                            "camera_sound": None,
                            "camera_words": "", "recorded_in_log": False}
        return out

    def _motion(self, cam: str, groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Motion periods (recording-log events ``motion_period``) overlapping the exported videos,
        frozen into the plan like the segment snapshot."""
        spans = [(g["start_utc"], g["end_utc"]) for g in groups if g.get("start_utc") and g.get("end_utc")]
        if not spans:
            return []
        lo, hi = min(a for a, _ in spans), max(b for _, b in spans)
        rows = self._rows("SELECT event_id, detail FROM events WHERE code='motion_period' "
                          "AND json_extract(detail, '$.end_utc') >= ? AND json_extract(detail, '$.start_utc') <= ? "
                          "ORDER BY json_extract(detail, '$.start_utc'), event_id", (lo, hi))
        out = []
        for r in rows:
            try:
                d = json.loads(r["detail"] or "{}")
            except ValueError:
                continue
            if d.get("camera_id", cam) != cam or not d.get("start_utc") or not d.get("end_utc"):
                continue
            if any(d["start_utc"] <= b and d["end_utc"] >= a for a, b in spans):
                out.append({"event_id": r["event_id"], "start_utc": d["start_utc"], "end_utc": d["end_utc"],
                            "peak_changed_percent": d.get("peak_changed_percent")})
        return out

    def _check_source(self, s: dict[str, Any]) -> None:
        p = self.spool / s["rel_path"]
        if not s["sha256"] or not p.exists():
            raise PlanError("E-006", "a sealed recording is missing from local storage",
                            {"segment_id": s["segment_id"], "rel_path": s["rel_path"]})

    def _attempts_in(self, cam: str, g: dict[str, Any]) -> dict[str, Any]:
        """The connection attempts that began and ended inside a gap between runs, from the recording log's own
        rows for them (validation F-VID-3, 0.3.38). A gap keeps the reason of the interruption that opened it,
        and that often names the camera. Attempts to record again that the recorder ended itself are part of
        the same gap, and whatever the camera sent to them is not stored: the export says so. Empty when there
        were none (and for a gap inside a file)."""
        if g.get("kind") != "between_runs" or not g.get("start_utc"):
            return {}
        rows = self._rows("SELECT launched_utc, ended_utc, end_reason FROM recording_runs WHERE camera_id=? "
                          "AND launched_utc >= ? AND ended_utc IS NOT NULL" + (" AND ended_utc <= ?" if g["end_utc"]
                                                                               else "") + " ORDER BY launched_utc",
                          (cam, g["start_utc"], *([g["end_utc"]] if g["end_utc"] else [])))
        if not rows:
            return {}
        by: dict[str, int] = {}
        for r in rows:
            by[r["end_reason"] or "unknown"] = by.get(r["end_reason"] or "unknown", 0) + 1
        return {"connection_attempts": {"count": len(rows), "by_end_reason": dict(sorted(by.items())),
                                        "first": [dict(r) for r in rows[:MAX_ATTEMPTS_LISTED]]}}

    def _original_items(self, s: dict[str, Any], kind: str, fh_kind: str, dest_fn: Any) -> list[NewItem]:
        detail = {"start_utc": s["start_utc"], "end_utc": s["end_utc"], "state": s["state"],
                  "late": bool(s.get("late"))}
        out = [NewItem(kind, dest_fn(s["rel_path"]), segment_id=s["segment_id"], source_rel_path=s["rel_path"],
                       expected_sha256=s["sha256"], planned_bytes=int(s["size_bytes"] or 0), detail=detail)]
        fh = s.get("framehash_rel_path")
        if fh and s.get("framehash_sha256"):
            p = self.spool / fh
            size = p.stat().st_size if p.exists() else 0
            out.append(NewItem(fh_kind, dest_fn(fh), segment_id=s["segment_id"], source_rel_path=fh,
                               expected_sha256=s["framehash_sha256"], planned_bytes=size))
        # native sound (2026-12-11): the camera's own sound kept with this recording, copied unchanged beside it (its own name,
        # aud_NNNNNN.mka, in the same folder). The MP4's sound stays the recorder's AAC copy.
        for a in self._rows("SELECT audio_id, rel_path, sha256, size_bytes, start_utc, end_utc, state, codec, "
                            "sample_rate, channels, payload_sha256, seq FROM audio_files WHERE segment_id=? AND "
                            "sha256 IS NOT NULL AND local_deleted_utc IS NULL ORDER BY seq", (s["segment_id"],)):
            if not (self.spool / a["rel_path"]).exists():
                # Review 2026-12-12: a sealed sound file is evidence like the video file. Missing from this
                # computer without the retention rule having removed it, it must stop the export as a missing
                # video file does (_check_source); left out silently, the export said the camera's own sound
                # "was not kept".
                raise PlanError("E-006", "a sealed sound file of a recording is missing from local storage",
                                {"segment_id": s["segment_id"], "rel_path": a["rel_path"],
                                 "audio_id": a["audio_id"]})
            out.append(NewItem("audio", dest_fn(a["rel_path"]), segment_id=s["segment_id"],
                               source_rel_path=a["rel_path"], expected_sha256=a["sha256"],
                               planned_bytes=int(a["size_bytes"] or 0),
                               detail={k: a[k] for k in ("audio_id", "start_utc", "end_utc", "state", "codec",
                                                         "sample_rate", "channels", "payload_sha256")}))
        return out


def unreferenced_warning(s: dict[str, Any], tz: ZoneInfo) -> dict[str, Any] | None:
    """The export's note on pictures decoded without their reference pictures (F-VID-2, 0.3.34; docs/03 §3): which
    pictures of which original, and when, from the recording log. None when the recording has none."""
    try:
        if "pictures_without_reference" not in json.loads(s.get("warnings") or "[]"):
            return None
        detail = json.loads(s.get("validation_detail") or "{}")
    except (TypeError, ValueError):
        return None
    ranges = detail.get("without_reference") or []
    n = detail.get("pictures_without_reference") or sum(int(r.get("pictures") or 0) for r in ranges)

    def local(iso: str | None) -> str:
        if not iso:
            return "time unknown"
        # As layout.local_text, to the millisecond: the pictures are a fraction of a second apart.
        dt = layout.to_local(parse_iso_utc(iso), tz)
        o = layout.offset_text(dt)
        return f"{dt.strftime('%Y-%m-%d %H:%M:%S')}.{dt.microsecond // 1000:03d} {dt.tzname()} (UTC{o[:3]}:{o[3:]})"

    when = "; ".join(f"{local(r.get('from_utc'))} to {local(r.get('to_utc'))}, {r.get('pictures')} picture(s)"
                     + (", approximate" if r.get("approximate") else "") for r in ranges[:10])
    if len(ranges) > 10:
        when += f"; and {len(ranges) - 10} more (see the manifest)"
    where = layout.quarantine_rel_path if s.get("state") == "CORRUPT" else layout.original_rel_path
    original = where(s["rel_path"]) if s.get("rel_path") else None
    return {"code": "pictures_without_reference", "segment_id": s["segment_id"], "original": original,
            "pictures": n,
            # positions: the pictures' lines in the original's per-picture list (.framehash.txt), counted from 0
            "periods": [{k: r.get(k) for k in ("from_utc", "to_utc", "pictures", "positions", "approximate", "why")
                         if r.get(k) is not None} for r in ranges],
            "message": f"{n} picture(s) in {(original or 'a recording').replace('/', chr(92))} ({when}) follow a "
                       "break in the camera's data and come before the next key picture. They are stored exactly "
                       "as received, but the pictures they are built on were never received, so they cannot be "
                       "shown as the camera made them: what a player shows there, and the per-picture fingerprints "
                       "of those pictures, are what the decoder filled in."}


def _segment_flags(s: dict[str, Any]) -> list[str]:
    flags = []
    if s["state"] == "INTERRUPTED":
        flags.append("interrupted")
    if s.get("clock_anomaly"):
        flags.append("clock_anomaly")
    try:
        flags.extend(json.loads(s.get("warnings") or "[]"))
    except ValueError:
        pass
    return flags
