"""Segment sealing and gap bookkeeping, serialised through one FIFO queue.

Work items are processed strictly in submission order. A run's segments are sealed *before*
the gap that follows the run is opened, and that gap is opened before any segment of the next
run can close it. Ordering is what prevents an outage from being merged with footage.

Per segment (fast, never waits for content hashing):
    ffprobe validation -> fsync -> file SHA-256 -> read-only seal -> ONE ledger transaction
    (state, metadata, internal gap rows, closing the preceding outage gap, events)
Content hashing (decoded frames) is handed to the low-priority IntegrityWorker afterwards.

Native sound files (2026-12-11; ``AudioJob``): read back -> fsync -> SHA-256 -> read-only seal -> ONE ledger
transaction (the ``audio_files`` row, its chain entry, its events). See recorder/native_audio.py.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..clock import add_seconds_iso, iso_utc, parse_iso_utc
from ..config import AppConfig
from ..db import EventSpec, InternalGap, Ledger
from ..hashing import sha256_file
from ..media.probe import (HOLE_STEPS, TIMELINE_BREAK_MARGIN_S, ProbeResult, first_video_pts, hole_before,
                           probe_segment, without_reference)
from ..models import TERMINAL_STATES, GapKind, RunEndReason, SegmentState
from ..platform.base import Platform
from ..storage.monitor import StorageMonitor
from . import native_audio
from .native_audio import AudioJob
from .timebase import RELABEL_MIN_S, interpolate_correction

log = logging.getLogger(__name__)

MAX_FINALIZE_ATTEMPTS = 5
# How far a file's own span may exceed its listed span, beyond a leap of the camera's time labels, and the leap
# still be recognised: the lead-in before the first key picture and the fraction of a second by which the
# recorder's measure of the leap (taken from when progress reports arrived) differs from the file's.
LEAP_TOL_S = 12.0


@dataclass(frozen=True)
class SegmentJob:
    segment_id: str
    kind: str            # "closed" (FFmpeg listed it) | "interrupted" (writer ended abnormally)


@dataclass(frozen=True)
class GapJob:
    run_id: str
    reason: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class GapSwitchJob:
    """The reason for not recording changed at ``at_utc`` (Ledger.switch_open_gap). Review 2026-12-10: done by the
    supervisor at once, it ran ahead of the files and gaps still queued here. The open gap it ended could then be
    an earlier run's, which ended only after footage that was still waiting to be sealed: that footage was
    logged as a planned gap, and the next gap ended before it began (a false clock change). In this queue it
    is done only after everything that happened before it."""
    camera_id: str
    at_utc: str
    new_reason: str | None
    basis: str
    from_reasons: frozenset[str] = frozenset()


_STOP = object()


class Finalizer:
    def __init__(self, cfg: AppConfig, ledger: Ledger, platform: Platform, storage: StorageMonitor,
                 ffmpeg_version: str | None, on_sealed: Callable[[str], None] | None = None) -> None:
        self.cfg = cfg
        self.ledger = ledger
        self.platform = platform
        self.storage = storage
        self.ffmpeg_version = ffmpeg_version
        self.on_sealed = on_sealed
        self._q: queue.Queue[Any] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._abort = threading.Event()
        self._queued: set[str] = set()
        self._qlock = threading.Lock()
        self.last_good_seal_mono: float | None = None   # FINALIZED or playable INTERRUPTED only
        self.last_corrupt_mono: float | None = None
        self.recent_errors: deque[tuple[float, str]] = deque(maxlen=20)
        self.sealed_count = 0

    # ------------------------------------------------------------------ queue
    @staticmethod
    def _key(job: SegmentJob | GapJob | AudioJob) -> str:
        if isinstance(job, AudioJob):
            return f"audio:{job.run_id}/{job.filename}"
        return job.segment_id if isinstance(job, SegmentJob) else f"gap:{job.run_id}"

    def submit(self, job: SegmentJob | GapJob | GapSwitchJob | AudioJob) -> None:
        if isinstance(job, GapSwitchJob):              # each one counts, in order: never merged
            self._q.put(job)
            return
        with self._qlock:
            if self._key(job) in self._queued:
                return
            self._queued.add(self._key(job))
        self._q.put(job)

    def gap_queued(self, run_id: str) -> bool:
        with self._qlock:
            return f"gap:{run_id}" in self._queued

    def is_queued(self, segment_id: str) -> bool:
        with self._qlock:
            return segment_id in self._queued

    def pending(self) -> int:
        return self._q.qsize()

    def start(self) -> None:
        self._abort.clear()
        self._thread = threading.Thread(target=self._loop, name="finalizer", daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, drain_timeout: float = 60.0, job_timeout: float = 330.0) -> bool:
        """Drain queued work, then stop. If draining takes too long, finish only the job in
        progress (never abandon a half-sealed segment) and leave the rest to startup recovery.
        Returns True if the queue was fully drained."""
        if self._thread is None:
            return True
        self._q.put(_STOP)
        self._thread.join(drain_timeout)
        if not self._thread.is_alive():
            return True
        self._abort.set()
        self._thread.join(job_timeout)
        return False

    def _loop(self) -> None:
        while not self._abort.is_set():
            job = self._q.get()
            if job is _STOP:
                return
            self._run_job(job)

    def _run_job(self, job: Any) -> None:
        try:
            if isinstance(job, SegmentJob):
                self.process_segment(job.segment_id, job.kind)
            elif isinstance(job, GapJob):
                self.process_gap(job)
            elif isinstance(job, GapSwitchJob):
                self.ledger.switch_open_gap(job.camera_id, job.at_utc, job.new_reason, job.basis, job.from_reasons)
            elif isinstance(job, AudioJob):
                self.process_audio(job)
        except Exception as exc:  # keep the worker alive; surface the failure loudly
            msg = f"{type(exc).__name__}: {exc}"
            log.exception("finalizer job failed: %r", job)
            self.recent_errors.append((time.monotonic(), msg))
            try:
                if isinstance(job, SegmentJob):
                    n = self.ledger.record_finalize_failure(job.segment_id, msg)
                    if n >= MAX_FINALIZE_ATTEMPTS:
                        log.critical("segment %s could not be sealed after %d attempts", job.segment_id, n)
                self.ledger.add_event("error", "recorder", "finalize_failed",
                                      f"Could not finalise recording item: {msg}", {"job": repr(job)})
            except Exception:
                log.exception("could not record finalize failure")
        finally:
            if isinstance(job, (SegmentJob, GapJob, AudioJob)):
                with self._qlock:
                    self._queued.discard(self._key(job))

    # ------------------------------------------------------------------ native sound files (2026-12-11)
    def process_audio(self, job: AudioJob) -> str | None:
        """Seal one native sound file: validate (own Matroska reader), fsync, SHA-256, read-only, then its row and
        chain entry in one transaction. Already recorded: nothing to do. Returns the audio_id."""
        run = self.ledger.get_run(job.run_id)
        if run is None:
            raise KeyError(job.run_id)
        m = native_audio.AUDIO_RE.match(job.filename)
        if m is None:
            raise ValueError(f"not a native sound file name: {job.filename!r}")
        rel = f"{run['directory']}/{job.filename}"
        done = self.ledger.audio_by_path(rel)
        if done is not None:
            return str(done["audio_id"])
        path = self.cfg.spool_path / rel
        if not path.exists():
            self.ledger.add_event("error", "recorder", "audio_file_missing",
                                  f"A native sound file listed by the recorder is missing: {rel}", {"rel_path": rel})
            return None
        ins = native_audio.inspect(path)
        self.platform.fsync_file(path)
        sha, size = sha256_file(path)
        self.platform.seal_read_only(path)
        self.platform.fsync_dir(path.parent)
        interrupted = job.kind == "interrupted"
        if not ins.readable:
            state = SegmentState.CORRUPT
        else:
            state = SegmentState.INTERRUPTED if interrupted else SegmentState.FINALIZED
        seq = int(m.group(1))
        start_s, end_s = job.stream_start_s, job.stream_end_s
        if start_s is None or end_s is None:
            # Not listed by FFmpeg: from where the run's previous sound file ended, else the file's own labels.
            prev = self.ledger.query("SELECT stream_end_s FROM audio_files WHERE run_id=? AND seq<? AND "
                                     "stream_end_s IS NOT NULL ORDER BY seq DESC LIMIT 1", (job.run_id, seq))
            start_s = prev[0][0] if prev else ins.first_ts_s
            end_s = (start_s + ins.duration_s) if start_s is not None and ins.duration_s is not None else None
        lead_s = None
        if (seq == 0 and job.stream_start_s is not None and job.stream_end_s is not None
                and ins.first_ts_s is not None and ins.duration_s is not None):
            # F-REF-3 (0.3.38): FFmpeg lists a run's first sound file from the run's time zero. A camera sends a new
            # viewer the pictures since the last key picture at once and the sound from now on, so the first sound
            # can be up to a key-picture interval later than that (0.09 to 0.53 s measured with the reference
            # camera). The file's own time stamps say when: they are used where they account for the listed span.
            lead = ins.first_ts_s - start_s
            if (lead * 1000.0 > native_audio.HOLE_TOLERANCE_MS
                    and abs((end_s - start_s) - (lead + ins.duration_s)) * 1000.0 <= native_audio.HOLE_TOLERANCE_MS + 1.0):
                start_s, lead_s = start_s + lead, lead
        start_utc = end_utc = time_source = None
        anchor = run["anchor_utc"]
        if anchor and start_s is not None:
            from ..clock import add_seconds_iso

            # The run's measured correction toward reception time (docs/03 §4.2), as for the video. These times
            # are for finding the file; sound and pictures of one run share FFmpeg's timeline exactly.
            corr = float(run["time_correction_s"] or 0.0) if run["time_method"] is not None else 0.0
            start_utc = add_seconds_iso(anchor, start_s + corr)
            end_utc = add_seconds_iso(anchor, end_s + corr) if end_s is not None else None
            time_source = "run_anchor"
        warnings = ins.warnings()
        detail = ins.detail()
        if lead_s is not None:
            detail["first_sound_after_run_start_s"] = round(lead_s, 3)
        events: list[EventSpec] = []
        # Sound missing between this file and the run's previous one (FFmpeg starts a new file at the first packet
        # after a cut time, so sound that did not arrive across a cut time shows only here).
        prev = self.ledger.query("SELECT seq, stream_end_s FROM audio_files WHERE run_id=? AND seq=?",
                                 (job.run_id, seq - 1)) if seq > 0 else []
        if prev and prev[0]["stream_end_s"] is not None and start_s is not None:
            step = start_s - float(prev[0]["stream_end_s"])
            detail["after_previous_file_s"] = round(step, 3)
            if ins.sample_rate:
                detail["after_previous_file_samples"] = round(step * ins.sample_rate)
            if step * 1000.0 > native_audio.HOLE_TOLERANCE_MS:
                warnings.append("audio_missing_before_start")
                events.append(EventSpec("warning", "recorder", "audio_missing_between_files",
                                        f"{step:.2f} s of the camera's sound is missing before {rel}: it did not "
                                        "arrive", {"rel_path": rel, "missing_s": round(step, 3)}))
        if ins.hole_count:
            events.append(EventSpec("warning", "recorder", "audio_missing_in_file",
                                    f"{ins.missing_s:.2f} s of the camera's sound is missing inside {rel} "
                                    f"({ins.hole_count} place(s)): it did not arrive", {"rel_path": rel,
                                                                                       "holes": ins.holes}))
        if state is SegmentState.CORRUPT:
            events.append(EventSpec("error", "recorder", "audio_file_unreadable",
                                    f"A native sound file cannot be read: {rel} ({ins.reason})", {"rel_path": rel}))
        cols = dict(camera_id=run["camera_id"], run_id=job.run_id, seq=seq, rel_path=rel,
                    segment_id=native_audio.associated_segment(self.ledger, job.run_id, seq), state=str(state),
                    codec=ins.codec, sample_rate=ins.sample_rate, channels=ins.channels,
                    stream_start_s=start_s, stream_end_s=end_s, start_utc=start_utc, end_utc=end_utc,
                    time_source=time_source, duration_s=ins.duration_s, block_count=ins.block_count,
                    payload_bytes=ins.payload_bytes, payload_sha256=ins.payload_sha256, size_bytes=size, sha256=sha,
                    interrupted=int(interrupted), warnings=json.dumps(sorted(set(warnings))),
                    validation_detail=json.dumps(detail, sort_keys=True), sealed_utc=iso_utc(time.time()))
        audio_id = self.ledger.seal_audio(cols, events)
        if self.storage is not None:
            self.storage.record_companion(size)          # the time left counts the native sound too
        log.info("sealed native sound %s state=%s %d blocks size=%d sha256=%s", rel, state, ins.block_count, size,
                 sha[:16])
        return audio_id

    def has_recent_errors(self, window_s: float = 300.0) -> bool:
        cutoff = time.monotonic() - window_s
        return any(t >= cutoff for t, _ in self.recent_errors)

    # ------------------------------------------------------------------ segments
    def _hole_before_start(self, seg, res, warnings: list[str]) -> None:  # noqa: ANN001
        """Pictures missing between the file before and this one (0.3.29). A burst of corrupted camera data that
        falls on a cut leaves no hole inside either file; the two files' own time labels show it, because one
        run's files share one timeline. A step long enough to be a gap is left to the gap rules."""
        try:
            seq = int(seg["seq"])
        except (TypeError, ValueError, KeyError, IndexError):
            return
        if seq <= 0 or res.first_pts_s is None or not res.frame_interval_s:
            return
        try:
            rows = self.ledger.query("SELECT validation_detail FROM segments WHERE run_id=? AND seq=?",
                                     (seg["run_id"], seq - 1))
            before = json.loads(rows[0][0] or "{}") if rows else {}
        except (ValueError, TypeError, IndexError):
            return
        last = before.get("last_pts_s") if isinstance(before, dict) else None
        if not isinstance(last, (int, float)):
            return
        n, length = hole_before(res.first_pts_s, float(last), res.frame_interval_s, self.cfg.recording.max_internal_gap_s)
        if n:
            res.missing_before_start, res.hole_before_start_s = n, length
            if "pictures_missing" not in warnings:
                warnings.append("pictures_missing")

    def _without_reference(self, seg, res: ProbeResult, start_utc: str | None, footage: dict[str, Any],  # noqa: ANN001
                           warnings: list[str]) -> EventSpec | None:
        """Pictures decoded without their reference pictures (F-VID-2, 0.3.34; docs/03 §3). The probe found the
        breaks from the packets alone. Here a break that is a leap of the camera's time labels is left out (no
        picture is missing there), a break the recorder measured but the file's labels do not show (absorbed) is
        added, and each run of such pictures gets its times. Returns the log entry, or None."""
        if not res.packets:
            return None
        labelled = [p[0] for p in res.packets if p[0] is not None]
        if not labelled:
            return None
        first_pts, step = min(labelled), res.frame_interval_s or 0.0
        tol = HOLE_STEPS * step + 0.01
        leaps = footage.get("leaps") or []

        def offset(i: int) -> float | None:
            pts, dts, _key = res.packets[i]
            t = dts if dts is not None else pts
            return None if t is None else t - first_pts

        starts: list[tuple[int, int, str]] = [(0, 0, "file_start")]
        for i in res.reference_breaks:
            at = res.packets[i][0]
            if at is not None and any(abs((at - first_pts) - after) <= tol for _b, after, _u in leaps):
                continue                                  # a leap of the labels: nothing is missing there
            starts.append((i, i, "break"))
        tb = footage.get("timeline_break")
        if tb is not None:
            # Measured to about a second, never later than where it was: from there, up to the first key picture
            # TIMELINE_BREAK_MARGIN_S after it. Pictures just before the real break may be named too (approximate).
            offs = [(i, offset(i)) for i in range(len(res.packets))]
            i0 = next((i for i, o in offs if o is not None and o >= tb[0]), None)
            if i0 is not None:
                j0 = next((i for i, o in offs if o is not None and o >= tb[0] + TIMELINE_BREAK_MARGIN_S), len(offs))
                starts.append((i0, j0, "timeline_break"))
        ranges = without_reference(res.packets, starts)
        res.without_reference = ranges
        if "pictures_without_reference" in warnings:
            warnings.remove("pictures_without_reference")
        if not ranges:
            return None
        warnings.append("pictures_without_reference")

        def at_utc(x: float) -> str | None:
            if start_utc is None:
                return None
            x2 = x - sum(u for _b, after, u in leaps if after <= x + 1e-6)
            if tb is not None and x >= tb[0]:
                x2 += tb[1]
            return add_seconds_iso(start_utc, x2)

        for r in ranges:
            r["from_utc"] = at_utc(r["from_s"]) if r["from_s"] is not None else None
            r["to_utc"] = at_utc(r["to_s"] + step) if r["to_s"] is not None else None   # end of the last picture
            if r["why"] == "timeline_break":
                r["approximate"] = True
        n = sum(r["pictures"] for r in ranges)
        return EventSpec("warning", "recorder", "pictures_without_reference",
                         f"{n} picture(s) in {seg['rel_path']} follow a break in the camera's data and come before the "
                         "next key picture. They are stored as received, but the pictures they are built on were "
                         "never received, so no player can show them as the camera made them; their per-picture "
                         "fingerprints are of what the decoder filled in",
                         {"segment_id": seg["segment_id"], "run_id": seg["run_id"], "pictures_without_reference": n,
                          "ranges": [{k: r.get(k) for k in ("why", "from_utc", "to_utc", "pictures", "positions",
                                                            "approximate") if r.get(k) is not None}
                                     for r in ranges[:20]]})

    def process_segment(self, segment_id: str, kind: str) -> SegmentState | None:
        seg = self.ledger.get_segment(segment_id)
        if seg is None:
            raise KeyError(segment_id)
        if SegmentState(seg["state"]) in TERMINAL_STATES:
            return SegmentState(seg["state"])
        run = self.ledger.get_run(seg["run_id"])
        path = self.cfg.spool_path / seg["rel_path"]
        rec = self.cfg.recording
        interrupted = kind == "interrupted"

        if not path.exists():
            self.ledger.seal(segment_id, SegmentState.CORRUPT,
                             {"warnings": json.dumps(["file_missing"]),
                              "validation_detail": json.dumps({"reason": "file_missing"}),
                              "interrupted": int(interrupted), "sealed_utc": iso_utc(time.time())},
                             [InternalGap(seg["start_utc"], seg["end_utc"], None, "segment_file_missing")], None,
                             [EventSpec("error", "recorder", "segment_file_missing",
                                        f"Recording file is missing: {seg['rel_path']}", {"segment_id": segment_id})])
            self.last_corrupt_mono = time.monotonic()
            return SegmentState.CORRUPT

        res = probe_segment(path, self.cfg.tools.ffprobe, self.cfg.tools.ffmpeg, rec.validation,
                            rec.max_internal_gap_s, audio=self.cfg.camera.include_audio)
        warnings: list[str] = list(res.warnings)
        self._hole_before_start(seg, res, warnings)

        # The writer has finished with this file (listed by FFmpeg, or FFmpeg has exited).
        self.platform.fsync_file(path)
        sha, size = sha256_file(path)
        self.platform.seal_read_only(path)
        self.platform.fsync_dir(path.parent)

        start_utc, end_utc, time_source, gaps, time_cols, footage = self._timestamps(seg, run, res, interrupted,
                                                                                     warnings)
        # The real length of what the file holds. It differs from the file's own span only where the camera's
        # time labels leapt ahead inside it (0.3.28); the file's span stays in validation_detail.
        duration_s = footage["duration_s"]
        if res.playable:
            new_state = SegmentState.INTERRUPTED if interrupted else SegmentState.FINALIZED
        else:
            new_state = SegmentState.CORRUPT

        events: list[EventSpec] = []
        unreferenced = self._without_reference(seg, res, start_utc, footage, warnings)
        if unreferenced is not None:
            events.append(unreferenced)
        lost = res.pictures_missing + res.missing_before_start
        if lost:
            # Not a gap (each hole is shorter than max_internal_gap_s), so said in the log by itself.
            events.append(EventSpec("warning", "recorder", "pictures_missing",
                                    f"{lost} picture(s) are missing from {seg['rel_path']}: the camera's data "
                                    "arrived damaged or incomplete",
                                    {"segment_id": segment_id, "run_id": seg["run_id"], "pictures_missing": lost,
                                     "holes": res.picture_holes[:20],
                                     "hole_before_start_s": res.hole_before_start_s,
                                     "frame_interval_s": res.frame_interval_s}))
        if footage["leaps"] and footage["rule"] == "launch":
            # The recorder itself logs a leap it sees (camera_time_jump). This one it did not see.
            events.append(EventSpec("warning", "recorder", "camera_time_jump_in_file",
                                    "The camera's time labels jump ahead inside a recording file; the part before "
                                    "the jump was timed from when its run started, and no footage is missing",
                                    {"segment_id": segment_id, "run_id": seg["run_id"],
                                     "labels_ahead_s": round(footage["leaps"][0][2], 3),
                                     "pts_offset_before_s": footage["leaps"][0][0]}))
        if new_state is SegmentState.CORRUPT:
            dur = None
            if start_utc and end_utc:
                from ..clock import parse_iso_utc
                dur = parse_iso_utc(end_utc) - parse_iso_utc(start_utc)
            gaps = [InternalGap(start_utc, end_utc, dur, "corrupt_segment", {"probe_reason": res.reason})]
            events.append(EventSpec("error", "recorder", "segment_corrupt",
                                    f"Recording segment is unreadable: {seg['rel_path']} ({res.reason})",
                                    {"segment_id": segment_id}))
        elif new_state is SegmentState.INTERRUPTED:
            events.append(EventSpec("warning", "recorder", "segment_interrupted",
                                    f"Recording segment ended abnormally: {seg['rel_path']}",
                                    {"segment_id": segment_id}))

        if time_source == "file_mtime":
            # Validation F-VID-1 (2026-12-12): times estimated from the file date, not measured from the
            # stream, carry the same flag as times a clock change made unreliable, so that the export warns
            # about them and an examiner's time statement (docs/03 §4.5 step 3) lists them.
            time_cols = dict(time_cols, clock_anomaly=1)
        closed = self.ledger.seal(
            segment_id, new_state,
            dict(sha256=sha, size_bytes=size, duration_s=duration_s,
                 pix_fmt=res.pix_fmt, video_codec=res.codec, width=res.width, height=res.height,
                 packet_count=res.packet_count, keyframe_count=res.keyframe_count, max_pts_gap_s=res.max_pts_gap_s,
                 start_utc=start_utc, end_utc=end_utc, time_source=time_source, interrupted=int(interrupted),
                 warnings=json.dumps(sorted(set(warnings))), validation_detail=json.dumps(res.detail()),
                 sealed_utc=iso_utc(time.time()), last_finalize_error=None, **time_cols),
            gaps, start_utc, events)
        if closed is not None:
            log.warning("recording gap closed: %s -> %s (%.1f s, reason %s)", closed["start_utc"],
                        closed["end_utc"], closed["duration_s"] or -1, closed["reason"])

        if new_state is SegmentState.CORRUPT:
            self.last_corrupt_mono = time.monotonic()
        else:
            self.last_good_seal_mono = time.monotonic()
            self.storage.record_segment(size, duration_s)
        self.sealed_count += 1
        log.info("sealed %s state=%s dur=%.2fs size=%d sha256=%s", seg["rel_path"], new_state,
                 duration_s or 0, size, sha[:16])
        if self.on_sealed is not None and res.playable:
            self.on_sealed(segment_id)
        return new_state

    def _measured_lead_in(self, seg: Any, res: ProbeResult) -> float | None:
        """Stream time between segment 0's listed start and its first footage, from the PTS
        offset calibrated on segment 1 of the same run (``-reset_timestamps 0``: one constant
        offset per run). None if segment 1 or either PTS is unavailable (e.g. the run ended)."""
        if res.first_pts_s is None or seg["stream_start_s"] is None:
            return None
        rows = self.ledger.query("SELECT rel_path, stream_start_s FROM segments WHERE run_id=? AND seq=1",
                                 (seg["run_id"],))
        if not rows:
            return None
        path1 = self.cfg.spool_path / rows[0]["rel_path"]
        start1 = rows[0]["stream_start_s"] if rows[0]["stream_start_s"] is not None else seg["stream_end_s"]
        if not path1.exists() or path1.stat().st_size == 0 or start1 is None:
            return None
        pts1 = first_video_pts(path1, self.cfg.tools.ffprobe)
        if pts1 is None:
            return None
        offset = pts1 - start1
        return res.first_pts_s - offset - seg["stream_start_s"]

    def _corrections(self, seg: Any, run: Any) -> tuple[float | None, float, float | None, float, bool]:
        """Drift-correction knots for this segment: (k0 stream s, c0, k1 stream s, c1, held).

        Runs recorded before reception tracking (``time_method`` NULL) get no correction (the
        legacy single-anchor times). In a tracked run, a segment whose boundary was never
        measured (closed during startup recovery after a crash, or after an internal error)
        holds the last correction measured for that run; ``held`` flags this."""
        k0, k1 = seg["stream_start_s"], seg["time_correction_stream_s"]
        c0, c1 = seg["time_correction_start_s"], seg["time_correction_end_s"]
        if run is None or run["time_method"] is None:
            return k0, 0.0, k1, 0.0, False
        held = False
        if c0 is None:
            held = True
            prev = self.ledger.query(
                "SELECT time_correction_end_s FROM segments WHERE run_id=? AND seq<? "
                "AND time_correction_end_s IS NOT NULL ORDER BY seq DESC LIMIT 1", (seg["run_id"], seg["seq"]))
            c0 = prev[0][0] if prev else (run["time_correction_s"] or 0.0)
        if c1 is None:
            held, c1, k1 = True, c0, None
        return k0, float(c0), k1, float(c1), held

    @staticmethod
    def _frame_step(res: ProbeResult) -> float:
        """The ordinary time between two pictures in the file, the breaks left out."""
        n = res.packet_count - 1 - len(res.pts_gaps)
        if n <= 0 or res.first_pts_s is None or res.last_pts_s is None:
            return 0.0
        return max(0.0, ((res.last_pts_s - res.first_pts_s) - sum(a - b for b, a in res.pts_gaps)) / n)

    def _label_leaps(self, res: ProbeResult, surplus_s: float, tol_s: float, single: bool = False
                     ) -> list[tuple[float, float, float]]:
        """Breaks in the file's timestamps that are leaps of the camera's time labels, not time that passed
        (recorder.timebase.StreamRelabel). ``surplus_s``: how much longer the file's own timestamps make the
        footage than the real time there was for it. Returns [(before, after, labels ahead s)] in file order;
        the pictures either side of such a break are one ordinary step apart.

        ``single``: at most one, the break that fits the surplus best (within ``tol_s``); used where the
        surplus is only known roughly. Otherwise the largest breaks the surplus accounts for."""
        step = self._frame_step(res)
        cands = sorted(((after - before - step, before, after) for before, after in res.pts_gaps), reverse=True)
        cands = [c for c in cands if c[0] >= RELABEL_MIN_S - 1.0]
        out: list[tuple[float, float, float]] = []
        if single:
            fit = [(abs(u - surplus_s), before, after, u) for u, before, after in cands if abs(u - surplus_s) <= tol_s]
            if fit:
                _, before, after, u = min(fit)
                out.append((before, after, u))
        else:
            left = surplus_s
            for u, before, after in cands:
                if u <= left + tol_s:
                    out.append((before, after, u))
                    left -= u
        return sorted(out)

    def _timestamps(self, seg: Any, run: Any, res: ProbeResult, interrupted: bool, warnings: list[str]
                    ) -> tuple[str | None, str | None, str | None, list[InternalGap], dict[str, Any], dict[str, Any]]:
        """Derive (start_utc, end_utc, time_source, internal gaps, time-correction columns, footage).
        ``footage``: ``duration_s`` (real length of what the file holds), ``leaps`` (leaps of the camera's time
        labels found in it) and ``rule`` (how they were recognised). See docs/03 §4."""
        rec = self.cfg.recording
        dur_file = res.duration_s or 0.0             # by the file's own timestamps
        dur = dur_file
        leaps: list[tuple[float, float, float]] = []
        rule: str | None = None
        anchor = run["anchor_utc"] if run is not None else None
        launched = parse_iso_utc(run["launched_utc"]) if run is not None and run["launched_utc"] else None
        gaps: list[InternalGap] = []
        s0 = s1 = None
        source = "run_anchor"
        boundary: tuple[float, float] | None = None
        # A break the recorder measured (absorbed, no step in the file's time labels) in this file: (seconds into
        # the file, shift to add to the time of what follows it). For pictures without reference (F-VID-2).
        in_file_break: tuple[float, float] | None = None

        def footage() -> dict[str, Any]:
            return {"duration_s": dur if leaps else res.duration_s, "leaps": leaps, "rule": rule,
                    "timeline_break": in_file_break}

        if not interrupted and seg["stream_end_s"] is not None:
            s0, s1 = seg["stream_start_s"], seg["stream_end_s"]
            listed = s1 - s0
            if res.pts_gaps and dur_file - listed >= RELABEL_MIN_S - LEAP_TOL_S:
                # 0.3.28: the listed times are on the run's one timeline (the recorder took a leap of the
                # camera's time labels out of them by reception time); the file still carries the labels as
                # sent. A break in the file that the listed span has no room for is such a leap: no time
                # passed there, so it is no gap, and the footage is that much shorter than the file says.
                leaps = self._label_leaps(res, dur_file - listed, LEAP_TOL_S)
                if leaps:
                    rule = "listed"
                    dur = dur_file - sum(u for _b, _a, u in leaps)
            shortfall = listed - dur                 # stream time the list claims but no video covers
            gop = (dur / res.keyframe_count) if res.keyframe_count else None
            lead_in_limit = (1.5 * gop + 0.5) if gop else 10.0
            assumed_lead_in = False
            if seg["seq"] == 0 and 0 < shortfall <= lead_in_limit:
                # FFmpeg discards packets before a run's first keyframe, but the segment list still
                # starts segment 0 at stream time 0, so footage may begin later (a lead-in that is
                # part of the preceding gap). A timestamp jump at segment 0's end looks the same,
                # so the lead-in is measured, not assumed: segment 1's first PTS calibrates the
                # constant PTS offset of this run's files.
                lead = self._measured_lead_in(seg, res)
                if lead is None:
                    s0, assumed_lead_in = s1 - dur, True
                    warnings.append("lead_in_unverified")
                else:
                    s0 = seg["stream_start_s"] + max(0.0, min(lead, shortfall))
                    shortfall = (s1 - s0) - dur          # what the measured lead-in does not explain
            if assumed_lead_in:
                pass
            elif shortfall > rec.max_internal_gap_s:
                # A timestamp jump fell on the segment boundary: the list's end is the next
                # segment's start. Footage ends earlier; the hole is recorded explicitly.
                boundary = (s0 + dur, s1)
                s1 = s0 + dur
                warnings.append("timestamp_gap_at_segment_end")
            elif abs(shortfall) > max(1.0, 0.05 * listed):
                warnings.append("duration_mismatch")
        elif interrupted:
            ended_by_crash = run is not None and run["end_reason"] == str(RunEndReason.SERVICE_INTERRUPTED)
            if seg["seq"] > 0 and seg["stream_start_s"] is not None:
                s0 = seg["stream_start_s"]           # previous segment's listed end in this run: exact
                s1 = s0 + dur
            elif run is not None and run["last_stream_time_s"] and not ended_by_crash:
                s1 = run["last_stream_time_s"]       # final progress report of the run (<= ~1 s stale)
                s0 = s1 - dur
                source = "run_anchor_end"

        def before_launch(start_epoch: float) -> float:
            """A leap of the labels that explains footage starting before its run was launched, which cannot
            be (the safety net where the recorder did not see the leap itself: it was killed before it could,
            or the run is older than 0.3.28). 0.0 when there is none."""
            nonlocal leaps, rule, dur
            if leaps or launched is None or not res.pts_gaps or launched - start_epoch < RELABEL_MIN_S:
                return 0.0
            found = self._label_leaps(res, launched - start_epoch, rec.connect_timeout_s + RELABEL_MIN_S, single=True)
            if not found:
                return 0.0
            leaps, rule = found, "launch"
            dur = dur_file - found[0][2]
            return found[0][2]

        if anchor is None or s0 is None or s1 is None:
            # No usable stream timing (no anchor, or the service died and progress was not
            # persisted recently). The file's last write time is the best remaining evidence.
            mtime = (self.cfg.spool_path / seg["rel_path"]).stat().st_mtime
            warnings.append("time_from_file_mtime")
            if before_launch(mtime - dur_file):
                warnings.append("camera_time_jump")
            return iso_utc(mtime - dur), iso_utc(mtime), "file_mtime", gaps, {}, footage()

        from ..clock import add_seconds_iso

        # Drift correction toward measured reception time, fixed at the segment's boundaries
        # (docs/03 §4.2); the start boundary equals the previous segment's end boundary.
        k0, c0, k1, c1, held = self._corrections(seg, run)
        time_cols: dict[str, Any] = {}
        if run is not None and run["time_method"] is not None:
            time_cols = {"time_correction_start_s": c0, "time_correction_end_s": c1}
            if held:
                warnings.append("time_correction_held")
        if seg["time_correction_limited"]:
            warnings.append("time_correction_limited")

        def to_utc(stream_s: float) -> str:
            return add_seconds_iso(anchor, stream_s + interpolate_correction(stream_s, k0, c0, k1, c1))

        # Real time the source lost but FFmpeg removed from the stream timeline (supervisor
        # measured it as stream time falling behind monotonic time): footage after the break
        # point really happened `shift` seconds later than the stream timeline says.
        brk, shift = (run["timeline_break_stream_s"], run["timeline_shift_s"]) if run is not None else (None, None)
        start_shift = end_shift = 0.0
        if brk is not None and shift:
            if s0 >= brk:
                start_shift = end_shift = shift
                if s0 - brk < TIMELINE_BREAK_MARGIN_S:
                    # The break is measured to about a second, at or before where it really was: it may be in
                    # this file's first moments (start_utc already carries the shift).
                    in_file_break = (brk - s0, 0.0)
            elif s1 > brk:
                end_shift = shift
                in_file_break = (brk - s0, shift)
                gaps.append(InternalGap(to_utc(brk), add_seconds_iso(to_utc(brk), shift), shift,
                                        "source_discontinuity_absorbed",
                                        {"stream_time_s": brk, "note": "measured as stream time falling "
                                                                       "behind real time"}))
                warnings.append("timeline_discontinuity")
        start_utc = add_seconds_iso(to_utc(s0), start_shift)
        end_utc = add_seconds_iso(to_utc(s1), end_shift)
        # Footage cannot have been received before its run was launched. Where it seems to have been, a leap
        # of the labels in the file puts what came before it too early by the size of the leap.
        ahead = before_launch(parse_iso_utc(start_utc))
        if ahead:
            start_utc = add_seconds_iso(start_utc, ahead)
        if leaps:
            warnings.append("camera_time_jump")

        taken_out = 0.0                             # leaps of the labels before this point in the file
        for before, after in res.pts_gaps:
            leap = next((u for b, _a, u in leaps if b == before), None)
            if leap is not None:
                taken_out += leap                   # no time passed: not a gap
                continue
            gaps.append(InternalGap(add_seconds_iso(start_utc, before - taken_out),
                                    add_seconds_iso(start_utc, after - taken_out),
                                    after - before, "timestamp_discontinuity",
                                    {"pts_offset_before_s": before, "pts_offset_after_s": after}))
        if boundary is not None:
            gaps.append(InternalGap(add_seconds_iso(to_utc(boundary[0]), end_shift),
                                    add_seconds_iso(to_utc(boundary[1]), end_shift),
                                    boundary[1] - boundary[0], "timestamp_discontinuity_at_boundary"))
        # F-REF-2 (0.3.38): pictures that stopped across a cut time and came back with a key picture. FFmpeg then
        # ends one file before the hole and begins the next after it: neither file has a break inside it and
        # neither is listed longer than it is, so the hole shows only as this file being listed to start later
        # than the file before it was listed to end. (Listed times are on the run's one timeline: a leap of the
        # camera's time labels has been taken out of them, so what is left is time in which no picture came.)
        prev_end = self._listed_end_before(seg) if not interrupted else None
        if prev_end is not None and seg["stream_start_s"] - prev_end[0] > rec.max_internal_gap_s:
            before_s, before_rel = prev_end
            shift_before = shift if brk is not None and shift and before_s >= brk else 0.0
            gaps.append(InternalGap(add_seconds_iso(to_utc(before_s), shift_before), start_utc,
                                    seg["stream_start_s"] - before_s + (start_shift - shift_before),
                                    "timestamp_discontinuity_at_boundary",
                                    {"between_files": True, "file_before": before_rel,
                                     "listed_end_before_s": before_s, "listed_start_s": seg["stream_start_s"]}))
            warnings.append("timestamp_gap_before_segment_start")
            log.warning("%s is listed to start %.2f s after the file before it ended: recorded as a gap",
                        seg["rel_path"], seg["stream_start_s"] - before_s)
        return start_utc, end_utc, source, gaps, time_cols, footage()

    def _listed_end_before(self, seg: Any) -> tuple[float, str] | None:
        """(listed end on the run's timeline, path) of the file before ``seg`` in its run; None for a run's
        first file and where either time is not known."""
        if not seg["seq"] or seg["stream_start_s"] is None:
            return None
        rows = self.ledger.query("SELECT stream_end_s, rel_path FROM segments WHERE run_id=? AND seq=?",
                                 (seg["run_id"], seg["seq"] - 1))
        if not rows or rows[0]["stream_end_s"] is None:
            return None
        return float(rows[0]["stream_end_s"]), rows[0]["rel_path"]

    # ------------------------------------------------------------------ gaps
    def process_gap(self, job: GapJob) -> None:
        run = self.ledger.get_run(job.run_id)
        if run is None or run["gap_recorded"]:
            return
        cam = run["camera_id"]
        segs = [s for s in self.ledger.run_segments(job.run_id) if s["end_utc"]]
        if segs:
            last = segs[-1]                          # highest seq: the run's final footage
            start, basis, prev = last["end_utc"], "segment_end", last["segment_id"]
        else:
            latest = self.ledger.latest_recorded_segment(cam)
            if latest is not None:
                start, basis, prev = latest["end_utc"], "segment_end", latest["segment_id"]
            else:
                start, basis, prev = run["launched_utc"], "run_launch", None
            # A gap closed after that footage (a planned pause that ended) already covers the time
            # up to its end: this failure's gap starts there (review 2026-11-10).
            gap_end = self.ledger.latest_gap_end(cam)
            if gap_end is not None and start is not None and parse_iso_utc(gap_end) > parse_iso_utc(start):
                start, basis = gap_end, "previous_gap_end"
        if self._record_gap_before_later_run(cam, job, start, basis, prev):
            return
        gap_id = self.ledger.begin_gap(cam, start, job.reason, prev, job.run_id, basis, job.detail)
        log.warning("recording gap open (gap %d) from %s, reason %s", gap_id, start, job.reason)
        # Recorded late (a retry after a failed attempt, or startup recovery): footage from a later
        # run may already exist; the gap ends there, it must not span that footage (review 2026-11-10).
        later = self.ledger.first_footage_after_run(cam, job.run_id, start) if start else None
        if later is not None:
            closed = self.ledger.close_gap(cam, later["start_utc"], later["segment_id"], later["run_id"])
            if closed is not None:
                log.warning("recording gap %d closed at existing later footage %s", gap_id, later["start_utc"])

    def _record_gap_before_later_run(self, cam: str, job: GapJob, start: str | None, basis: str,
                                     prev: str | None) -> bool:
        """A gap recorded late (janitor retry or startup recovery) while a LATER run's gap is open.

        begin_gap would take over that open gap (review 2026-11-12: it was then closed at the later
        run's first footage, before its own start: a negative duration, a false clock anomaly, and the
        ongoing outage and this one both missing). Instead this run's gap is written as a closed gap
        that ends where the later run's footage starts (or where the open gap starts, if earlier); the
        open gap is left alone. Returns False when no later run's gap is open (the normal path)."""
        with self.ledger.tx() as c:
            row = c.execute("SELECT * FROM recording_gaps WHERE camera_id=? AND kind=? AND end_utc IS NULL "
                            "ORDER BY gap_id DESC LIMIT 1", (cam, str(GapKind.BETWEEN_RUNS))).fetchone()
            if row is None or not row["ended_run_id"] or row["ended_run_id"] == job.run_id:
                return False
            order = {r["run_id"]: r["rowid"] for r in c.execute(
                "SELECT run_id, rowid FROM recording_runs WHERE run_id IN (?, ?)", (row["ended_run_id"], job.run_id))}
            if job.run_id not in order or order.get(row["ended_run_id"], -1) <= order[job.run_id]:
                return False
            later = self.ledger.first_footage_after_run(cam, job.run_id, start) if start else None
            end, next_seg = (later["start_utc"], later["segment_id"]) if later is not None else (None, None)
            if row["start_utc"] and (end is None or parse_iso_utc(row["start_utc"]) < parse_iso_utc(end)):
                end, next_seg = row["start_utc"], None      # the open gap already covers the time after it
            if start and end and parse_iso_utc(end) > parse_iso_utc(start):
                now = iso_utc(time.time())
                detail = dict(job.detail or {})
                detail["recorded_late"] = True
                cur = c.execute(
                    "INSERT INTO recording_gaps(camera_id, kind, start_utc, end_utc, duration_s, reason, "
                    "prev_segment_id, next_segment_id, ended_run_id, start_basis, detail, opened_utc, closed_utc) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (cam, str(GapKind.BETWEEN_RUNS), start, end, parse_iso_utc(end) - parse_iso_utc(start),
                     job.reason, prev, next_seg, job.run_id, basis, json.dumps(detail, sort_keys=True), now, now))
                self.ledger.chain_insert(c, "recording_gaps", cur.lastrowid)
                log.warning("recording gap after run %s recorded late: %s -> %s (a later run's gap is open)",
                            job.run_id, start, end)
            else:
                log.warning("recording gap after run %s: already covered by the open gap of a later run", job.run_id)
            c.execute("UPDATE recording_runs SET gap_recorded=1 WHERE run_id=?", (job.run_id,))
        return True
