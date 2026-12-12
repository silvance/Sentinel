"""Low-priority integrity work that must never delay recording or sealing.

1. **Content hashing** of sealed segments (decoded-frame SHA-256 + per-frame sidecar). Runs
   one segment at a time at reduced CPU priority. If it cannot keep up (5MP@30 fps on a slow
   machine), the backlog is reported to administrators; originals are already sealed with
   their file SHA-256, so evidence integrity does not depend on this worker.
2. **Rolling audit**: periodically re-reads sealed segments and checks file SHA-256, presence
   and read-only state, so silent changes to stored originals are detected during long
   unattended operation. Hardening 2026-12-11 (review 2026-12-10: 12 one-hour files every 10
   minutes, 35-70 MB/s of reading for ever): every ``audit_interval_s`` (10 min)
   * every stored original is checked for presence, read-only state and size (a ``stat`` each; a
     change is reported once, at once), and
   * the least recently hashed originals are re-hashed, as many as make up the share of all stored
     bytes that falls in the time since the last audit, so that every original is re-hashed at
     least once per ``[service] audit_period_hours`` (24 h) while the service runs. The sustained
     reading is stored bytes / period: 330 GB stored, about 3.8 MB/s.
3. **Recording-log chain verification** (``ledgerchain.verify_ledger``): periodically recomputes
   the ledger's hash chain on a separate read-only connection (one consistent snapshot; it never
   holds the recorder's ledger lock) and compares covered rows and saved chain heads. A failure
   raises operator alert V-003. Files are not re-hashed here: the rolling audit already compares
   files with their rows, and rows are compared with the chain, so files are covered transitively.
"""

from __future__ import annotations

import logging
import os
import queue
import stat
import threading
import time
from collections import deque
from pathlib import Path

from ..clock import iso_utc
from ..config import AppConfig
from ..db import Ledger, LedgerClosed
from ..hashing import sha256_file
from ..ledgerchain import VerifyReport, verify_ledger
from ..media.probe import ProbeError
from ..media.videohash import ContentHashTimeout, compute_content_hash, content_hash_timeout
from ..platform.base import Platform

log = logging.getLogger(__name__)

FRAMEHASH_SUFFIX = ".framehash.txt"
MAX_HASH_ATTEMPTS = 3


class IntegrityWorker:
    def __init__(self, cfg: AppConfig, ledger: Ledger, platform: Platform, ffmpeg_version: str | None,
                 audit_interval_s: float = 600.0, audit_period_s: float | None = None,
                 chain_verify_interval_s: float = 3600.0) -> None:
        self.cfg = cfg
        self.ledger = ledger
        self.platform = platform
        self.ffmpeg_version = ffmpeg_version
        self.audit_interval_s = audit_interval_s
        self.audit_period_s = audit_period_s or cfg.service.audit_period_hours * 3600.0
        self._last_audit_mono: float | None = None
        self.chain_verify_interval_s = chain_verify_interval_s
        self._q: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._next_audit = time.monotonic() + 60.0
        self._next_chain_verify = time.monotonic() + 90.0    # soon after start: re-raises V-003 after a restart
        self._last_chain_problem: str | None = None
        self.chain_report: VerifyReport | None = None
        self.recent_errors: deque[tuple[float, str]] = deque(maxlen=20)
        self.audit_failures: list[dict] = []
        self.hashed = 0
        self.timeouts = 0                 # content hashes that took too long (slow machine; not an alert)

    @property
    def enabled(self) -> bool:
        return self.cfg.recording.content_hash == "deferred"

    def submit(self, segment_id: str) -> None:
        if self.enabled:
            self._q.put(segment_id)

    def backlog(self) -> int:
        return self._q.qsize()

    def start(self) -> None:
        if self.enabled:  # resume work left from before a restart, oldest first
            for row in self.ledger.segments_needing_content_hash(MAX_HASH_ATTEMPTS):
                self._q.put(row["segment_id"])
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="integrity", daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout: float = 60.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if time.monotonic() >= self._next_audit:
                    self.audit_once()
                    self._next_audit = time.monotonic() + self.audit_interval_s
                if time.monotonic() >= self._next_chain_verify:
                    self._next_chain_verify = time.monotonic() + self.chain_verify_interval_s
                    self.verify_chain_once()
                try:
                    seg_id = self._q.get(timeout=1.0)
                except queue.Empty:
                    continue
                self.hash_segment(seg_id)
            except LedgerClosed:
                return                      # service stopped while this worker was busy
            except Exception as exc:
                log.exception("integrity worker error")
                self.recent_errors.append((time.monotonic(), f"{type(exc).__name__}: {exc}"))
                self._stop.wait(5.0)

    # ------------------------------------------------------------------ content hash
    def hash_segment(self, segment_id: str) -> bool:
        seg = self.ledger.get_segment(segment_id)
        if seg is None or seg["content_sha256"] is not None or seg["sha256"] is None:
            return False
        path = self.cfg.spool_path / seg["rel_path"]
        frames_path = path.with_name(path.stem + FRAMEHASH_SUFFIX) if self.cfg.recording.frame_hashes else None
        tmp = frames_path.with_name(frames_path.name + ".partial") if frames_path else None
        duration = seg["duration_s"] if "duration_s" in seg.keys() else None
        timeout = content_hash_timeout(duration, self.cfg.recording.segment_seconds)
        try:
            ch = compute_content_hash(path, self.cfg.tools.ffmpeg, self.ffmpeg_version, seg["pix_fmt"],
                                      frames_out=tmp, timeout=timeout,
                                      popen_kwargs=self.platform.low_priority_popen_kwargs())
        except ProbeError as exc:
            self.ledger.update_segment(segment_id, content_hash_attempts=seg["content_hash_attempts"] + 1)
            self.ledger.add_event("warning", "integrity", "content_hash_failed",
                                  f"Video content fingerprint could not be computed: {exc}",
                                  {"segment_id": segment_id})
            if isinstance(exc, ContentHashTimeout):
                # Too slow for this machine: a backlog for administrators (docs/05 row 29), not an
                # operator V-001 alert (review 2026-11-12). The recording is sealed with its file SHA-256.
                self.timeouts += 1
                log.warning("content hash of %s timed out after %.0f s", seg["rel_path"], timeout)
            else:
                self.recent_errors.append((time.monotonic(), str(exc)))
            return False
        if self._stop.is_set():
            # Shutting down: the result is discarded (the .partial sidecar is replaced next time)
            # and this segment is fingerprinted again after the next start.
            log.info("content hash of %s interrupted by shutdown; redone at next start", seg["rel_path"])
            return False
        fh_rel = fh_sha = None
        if frames_path is not None and tmp is not None:
            # A sidecar left by an interrupted earlier attempt was never recorded in the ledger
            # (the ledger write is last), so it may be replaced. Clear read-only first (Windows).
            if frames_path.exists():
                os.chmod(frames_path, stat.S_IREAD | stat.S_IWRITE)
            os.replace(tmp, frames_path)
            self.platform.fsync_file(frames_path)
            fh_sha, _ = sha256_file(frames_path)
            self.platform.seal_read_only(frames_path)
            self.platform.fsync_dir(frames_path.parent)
            fh_rel = str(frames_path.relative_to(self.cfg.spool_path)).replace("\\", "/")
        self.ledger.update_segment(segment_id, content_sha256=ch.sha256, content_hash_method=ch.method,
                                   decoded_frame_count=ch.frame_count, framehash_rel_path=fh_rel,
                                   framehash_sha256=fh_sha)
        self._note_undecodable(seg, ch)
        self.hashed += 1
        log.info("content hash %s frames=%d sha256=%s", seg["rel_path"], ch.frame_count, ch.sha256[:16])
        return True

    def _note_undecodable(self, seg, ch) -> None:  # noqa: ANN001
        """Say it in the log when a sealed recording does not decode in full (0.3.29): fewer pictures came out
        than the file has packets, or the decoder complained. The sealed row is not changed; the log entry is
        the trace. Found 2026-11-20: corrupted camera data could leave neither a gap nor a warning."""
        try:
            packets = seg["packet_count"]
        except (KeyError, IndexError):
            packets = None
        short = packets - ch.frame_count if isinstance(packets, int) and packets > ch.frame_count else 0
        if not short and not ch.messages:
            return
        what = (f"{short} of {packets} picture(s) in {seg['rel_path']} could not be decoded" if short else
                f"The decoder reported errors in {seg['rel_path']}")
        try:
            self.ledger.add_event("warning", "integrity", "pictures_not_decodable", what,
                                  {"segment_id": seg["segment_id"], "packet_count": packets,
                                   "decoded_frame_count": ch.frame_count, "decoder_said": list(ch.messages[:10])})
        except Exception:  # noqa: BLE001 - a note about the pictures must not undo the fingerprint just stored
            log.exception("could not record that %s does not decode in full", seg["rel_path"])
        log.warning("%s", what)

    # ------------------------------------------------------------------ audit
    def audit_once(self, elapsed_s: float | None = None) -> list[dict]:
        """Check every stored original (presence, read-only, size), then re-hash the least recently audited
        ones worth ``elapsed_s`` (default: the time since the last audit) of the audit period. Returns failures
        found (see the module docstring)."""
        now = time.monotonic()
        if elapsed_s is None:
            elapsed_s = self.audit_interval_s if self._last_audit_mono is None else now - self._last_audit_mono
        self._last_audit_mono = now
        elapsed_s = min(max(float(elapsed_s), 0.0), self.audit_period_s)
        rows = self.ledger.segments_for_audit(-1)          # every stored original, least recently audited first
        failures: list[dict] = []
        reported: set[str] = set()
        # 1. Quick look at every original: a change of presence, seal or size is reported once, at once.
        for seg in rows:
            status = self._quick_status(seg)
            if status is None or status == seg["audit_status"]:
                continue
            self.ledger.update_segment(seg["segment_id"], audit_status=status)
            failures.append(self._report(seg, status))
            reported.add(seg["segment_id"])
        # 2. Re-hash this audit's share of the stored bytes (at least one original).
        budget = sum(int(s["size_bytes"] or 0) for s in rows) * elapsed_s / self.audit_period_s
        spent = 0
        for seg in rows:
            if spent >= budget and spent > 0:
                break
            if seg["segment_id"] in reported:
                continue
            path = self.cfg.spool_path / seg["rel_path"]
            status = "ok"
            if not path.exists():
                now_row = self.ledger.get_segment(seg["segment_id"])
                if now_row is not None and now_row["local_deleted_utc"]:
                    continue       # removed by retention after this batch was read: not missing
                status = "missing"
            elif not self.platform.is_read_only(path):
                status = "not_read_only"
            else:
                sha, size = sha256_file(path)
                spent += max(int(size), 1)
                if sha != seg["sha256"] or size != seg["size_bytes"]:
                    status = "hash_mismatch"
            self.ledger.update_segment(seg["segment_id"], last_audit_utc=iso_utc(time.time()), audit_status=status)
            if status != "ok":
                failures.append(self._report(seg, status))
        if failures:
            self.audit_failures.extend(failures)
        return failures

    def _quick_status(self, seg) -> str | None:  # noqa: ANN001
        """Failure status found without reading the file, or None."""
        path = self.cfg.spool_path / seg["rel_path"]
        try:
            st = os.stat(path)
        except FileNotFoundError:
            now_row = self.ledger.get_segment(seg["segment_id"])
            if now_row is not None and now_row["local_deleted_utc"]:
                return None        # removed by retention meanwhile: not missing
            return "missing"
        except OSError:
            return None            # cannot look now: the hash audit reads it in its turn
        if not self.platform.is_read_only(path):
            return "not_read_only"
        if seg["size_bytes"] is not None and st.st_size != seg["size_bytes"]:
            return "hash_mismatch"   # a file of another size cannot have the sealed SHA-256
        return None

    def _report(self, seg, status: str) -> dict:  # noqa: ANN001
        f = {"segment_id": seg["segment_id"], "rel_path": seg["rel_path"], "status": status}
        log.critical("integrity audit failed: %s", f)
        self.ledger.add_event("error", "integrity", f"audit_{status}", "A stored recording failed its integrity check",
                              f)
        return f

    # ------------------------------------------------------------------ recording-log chain
    def verify_chain_once(self) -> VerifyReport:
        """Verify the ledger's hash chain (read-only snapshot). Records an event when the first
        problem found changes, so an hourly check does not flood the ledger."""
        # Many short read snapshots with a pause between them: never starves the recorder's WAL
        # checkpoint and keeps memory bounded (see verify_ledger).
        rep = verify_ledger(self.ledger.path, chunk=2000, pause_s=0.005, status_path=self.cfg.status_path)
        self.chain_report = rep
        if rep.faults:
            log.error("recording-log chain has %d protection gap(s) (entries that could not be written)",
                      len(rep.faults))
        first = rep.first
        problem = f"{first.code}@{first.position}" if first is not None else None
        if first is not None:
            log.critical("recording-log chain check FAILED at entry %s: %s (%d problems)",
                         first.position, first.message, len(rep.findings))
            if problem != self._last_chain_problem:
                self.ledger.add_event("error", "integrity", "ledger_chain_altered",
                                      "The recording log failed its tamper-evidence check",
                                      {"first_position": first.position, "first_code": first.code,
                                       "first_problem": first.message, "problems": len(rep.findings),
                                       "entries": rep.entries})
        else:
            log.info("recording-log chain verified: %d entries in %.2f s", rep.entries, rep.seconds)
        self._last_chain_problem = problem
        return rep

    @property
    def chain_altered(self) -> bool:
        return self.chain_report is not None and not self.chain_report.ok

    @property
    def chain_unprotected(self) -> bool:
        return self.chain_report is not None and bool(self.chain_report.faults)

    def outstanding_audit_failures(self) -> int:
        # Originals removed by retention are on archive drives: not an outstanding local failure
        # (review 2026-11-10: a removal during an audit otherwise left V-001 on for good).
        rows = self.ledger.query("SELECT COUNT(*) n FROM segments WHERE audit_status IS NOT NULL "
                                 "AND audit_status != 'ok' AND local_deleted_utc IS NULL")
        return int(rows[0]["n"])


def framehash_path_for(segment_path: Path) -> Path:
    return segment_path.with_name(segment_path.stem + FRAMEHASH_SUFFIX)
