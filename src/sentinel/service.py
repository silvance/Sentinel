"""Recorder service entry point.

    python -m sentinel.service run          --config /etc/sentinel/sentinel.toml
    python -m sentinel.service check-config --config ...
    python -m sentinel.service status       --config ...
    python -m sentinel.service diagnostics  --config ... [--out DIR]

The service runs until SIGTERM/SIGINT (or CTRL_BREAK on Windows). It never depends on a GUI;
closing any GUI has no effect on it. It is designed to run unattended for days:
* the supervisor retries the camera forever (see recorder/supervisor.py);
* a janitor periodically retries stuck segments, restarts dead worker threads and
  checkpoints the ledger;
* under systemd, a watchdog ping is sent only from the recording loop itself, so a hung
  recorder is killed and restarted by systemd (WatchdogSec in the unit file);
* on every platform an internal watchdog thread (sentinel.watchdog) ends the process with
  EXIT_WATCHDOG if the recording loop has not run for ``[service] watchdog_timeout_s``, so the
  Windows Service Control Manager (which has no watchdog) restarts it too;
* when any alert first becomes critical a diagnostic report is written automatically.

Exit codes: 0 stopped on request, 2 configuration/startup problem, 3 another instance running,
4 supervisor failed repeatedly, 5 watchdog: recording loop hung.
"""

from __future__ import annotations

import argparse
import faulthandler
import hashlib
import json
import logging
import os
import signal
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import __version__
from .alerts import Severity, make_alert
from .clock import Clock, SystemClock, iso_utc, parse_iso_utc
from .config import AppConfig, ConfigError, check_tools, load_config
from .credentials import CredentialError, load_credentials, redact, register_secret, url_with_credentials
from .db import Ledger, LedgerClosed
from .diagnostics import build_report
from .ledgerchain import ANCHOR_LOG_NAME, ChainHead, append_anchor, current_chain_head
from .logging_setup import setup_logging
from .media.probe import ffmpeg_version
from .media.videohash import parse_version
from .models import RunEndReason, SegmentState, StorageLevel
from .platform import InstanceLockError, Platform, get_platform
from .power import KeepAwake, read_power_settings, sleep_risks
from .recorder.audio import status_text as audio_status_text
from .recorder.finalizer import MAX_FINALIZE_ATTEMPTS, Finalizer, GapJob, SegmentJob
from .recorder.integrity import IntegrityWorker
from .recorder.recovery import Recovery
from .ledger_timing import insert_clock_observation
from .recorder.supervisor import RecordingSupervisor
from .recorder.timebase import ClockStepDetector, read_clock_pair
from .status import Measurements, StatusDocument, apply_alerts, evaluate, fatal_status_document, write_status
from .motion import QUIET_STATE, MotionDetector, QuietWatch, counts_now, detection_url, quiet_duration
from .schedule import RecordingSchedule, pause_message, render_plan
from .storage.monitor import DiskUsage, StorageMonitor
from .timesync import query_os_time_sync, sntp_offset
from .watchdog import LoopWatchdog

log = logging.getLogger("sentinel.service")

# The motion detector is logged as working again only after this long without a stop (hardening 2026-12-11).
DETECTOR_UP_HOLD_S = 60.0

EXIT_OK, EXIT_CONFIG, EXIT_LOCKED, EXIT_RUNTIME, EXIT_WATCHDOG = 0, 2, 3, 4, 5
MIN_FFMPEG = (6, 0)          # tested on 9.0.1; RTSP -timeout semantics and -fps_mode need >= 5.1
WATCHDOG_STEP_TIMEOUT_S = 5.0  # each best-effort action before a watchdog exit is bounded
# Bounded stop when the operating system is shutting down. Worst case after the stop request:
# FFmpeg stop (stop_grace_s 8 + wait 30 + reader joins 10 ≈ 50 s) + drain 45 + current job 60 +
# integrity 10 ≈ 165 s, inside the 180 s Windows pre-shutdown window (winsvc.commands).
SHUTDOWN_DRAIN_S = 45.0
SHUTDOWN_JOB_S = 60.0
SHUTDOWN_INTEGRITY_S = 10.0
SHUTDOWN_BUDGET_S = 50.0 + SHUTDOWN_DRAIN_S + SHUTDOWN_JOB_S + SHUTDOWN_INTEGRITY_S
LEDGER_SNAPSHOT_INTERVAL_S = 300.0
POWER_CHECK_INTERVAL_S = 600.0   # power-plan check for H-001 (sentinel.power)


def _bounded(name: str, fn: Callable[[], object], timeout_s: float) -> bool:
    """Run ``fn`` in a daemon thread and wait at most ``timeout_s``: a hung lock elsewhere in the
    process must not stop the watchdog from ending the process."""
    done = threading.Event()

    def target() -> None:
        try:
            fn()
        except Exception:
            pass
        finally:
            done.set()
    threading.Thread(target=target, name=f"watchdog-{name}", daemon=True).start()
    return done.wait(timeout_s)



def seal_age(now_mono: float, last_good_seal_mono: float, media_since_mono: float | None) -> float:
    """Seconds the recorder has been owing a sealed file: since the last good seal, or since the
    current run's media started if that is later (a new run's first file is not due earlier)."""
    return now_mono - max(last_good_seal_mono, media_since_mono or last_good_seal_mono)


# Run ends that are planned, not a sign that recording keeps restarting (R-004).
PLANNED_RUN_ENDS = frozenset(str(r) for r in (RunEndReason.GRACEFUL_STOP, RunEndReason.SCHEDULED_PAUSE,
                                              RunEndReason.MOTION_IDLE))


def unstable_restarts(recent_run_ends: Iterable[tuple[float, float, str]], now_mono: float) -> int:
    """Runs that recorded video and then ended unexpectedly in the last 10 minutes (R-004). Planned
    ends are not instability (review 2026-11-12: every motion clip ending with motion_idle counted,
    so ordinary motion activity raised "Recording keeps restarting")."""
    return sum(1 for t, media, why in recent_run_ends
               if now_mono - t < 600 and media > 0 and why not in PLANNED_RUN_ENDS)


class RecorderService:
    def __init__(self, cfg: AppConfig, platform: Platform | None = None, clock: Clock | None = None,
                 disk_usage: Callable[[Path], DiskUsage] | None = None,
                 watchdog_exit: Callable[[int], None] | None = None) -> None:
        self.cfg = cfg
        self.platform = platform or get_platform()
        self.clock = clock or SystemClock()
        self.stop_event = threading.Event()
        self._disk_usage = disk_usage
        # os._exit, not sys.exit: the main loop is hung, so the process cannot unwind normally.
        # FFmpeg dies with the process (Windows job object / Linux PDEATHSIG).
        self._watchdog_exit = watchdog_exit or os._exit
        self.watchdog = LoopWatchdog(cfg.service.watchdog_timeout_s, self._on_watchdog_expired,
                                     mono=time.monotonic)
        self._last_status_mono = 0.0
        self._started_mono = self.clock.mono()
        self._fatal: list[str] = []                  # alert codes that prevent recording
        self.status_path = cfg.status_path
        self.ledger: Ledger | None = None
        self.supervisor: RecordingSupervisor | None = None
        self.finalizer: Finalizer | None = None
        self.integrity: IntegrityWorker | None = None
        self.retention: Any = None                   # sentinel.retention.manager.RetentionManager
        self.storage: StorageMonitor | None = None
        self._next_janitor = 0.0
        self._next_checkpoint = 0.0
        self._next_anchor = self.clock.mono() + cfg.service.chain_anchor_interval_s
        self._last_anchor: ChainHead | None = None
        self._next_ntp = 0.0
        self._ntp: bool | None = None
        self._ntp_thread: threading.Thread | None = None
        self._clock_offset: float | None = None      # wall - mono at last tick
        self._clock_anomaly_until: float = 0.0
        self._critical_codes: set[str] = set()
        self.last_report: str | None = None
        self._terminal = False            # status says "cannot record" and the process is ending
        self._system_shutdown = False     # stop because the OS is shutting down: bounded drain
        self._next_snapshot = 0.0
        # E1 clock observations (docs/03 §4.4): host wall-vs-monotonic drift since service start
        # (steps excluded) and periodic OS time-sync records.
        self._host_clock: ClockStepDetector | None = None
        self._next_clock_obs = 0.0
        self._clock_obs_thread: threading.Thread | None = None
        self.last_clock_observation: dict | None = None
        self._closing = threading.Event()
        self._archive_view: Any = None               # sentinel.archive.status.RecorderArchiveView when enabled
        # [schedule]: planned pauses (sentinel.schedule); None = record all the time.
        self.schedule = RecordingSchedule(cfg.schedule) if cfg.schedule.enabled else None
        # Schedule action "motion": Sentinel's own motion detector (sentinel.motion).
        self.motion: MotionDetector | None = None
        # [motion] no_motion_days: record all the time once the detector has seen nothing for too long.
        self.quiet: QuietWatch | None = None
        self._detector_down_epoch: float | None = None     # since when the detector is not working (logged)
        self._detector_ok_since: tuple[float, float] | None = None   # (mono, wall): working again, not logged yet
        self._detector_flaps = 0                            # times it stopped again before being logged as working
        self.preview: Any = None                 # sentinel.preview.PreviewWorker (live view on demand)
        # Unattended laptop: keep Windows from idle-sleeping, check the power plan (sentinel.power).
        self.keep_awake: KeepAwake | None = None
        self._power: dict[str, Any] = {}
        self._power_risks: list[str] = []
        self._next_power_check = 0.0

    # ------------------------------------------------------------------
    def run(self) -> int:
        cfg = self.cfg
        self.platform.restrict_new_files()
        try:
            lock = self.platform.acquire_instance_lock(cfg.data_path / "recorder.lock")
        except InstanceLockError as exc:
            log.error("%s", exc)
            return EXIT_LOCKED
        try:
            return self._run_locked()
        finally:
            lock.close()

    def _run_locked(self) -> int:
        cfg = self.cfg
        cfg.spool_path.mkdir(parents=True, exist_ok=True)
        self.ledger = Ledger(cfg.data_path / "sentinel.db")
        self.storage = StorageMonitor(cfg.spool_path, cfg.storage.warning_free_gb, cfg.storage.critical_free_gb,
                                      disk_usage=self._disk_usage)
        self._audit_start()

        problems = check_tools(cfg)
        version = ffmpeg_version(cfg.tools.ffmpeg) if not problems else None
        parsed = parse_version(version)
        if version and parsed is None:
            log.warning("could not parse FFmpeg version %r; minimum %s.%s not verified", version, *MIN_FFMPEG)
            self.ledger.add_event("warning", "config", "ffmpeg_version_unknown", f"Unrecognised FFmpeg: {version}")
        elif parsed is not None and parsed < MIN_FFMPEG:
            problems.append(f"FFmpeg {parsed[0]}.{parsed[1]} is older than the minimum {MIN_FFMPEG[0]}.{MIN_FFMPEG[1]}")
        creds = None
        if cfg.camera.credentials_file:
            try:
                creds = load_credentials(cfg.camera.credentials_file)
                register_secret(creds.password)
                register_secret(creds.username)
                perm = self.platform.secret_file_problems(Path(cfg.camera.credentials_file))
                for p in perm:
                    log.error("credentials file: %s", p)
                    self.ledger.add_event("warning", "config", "secret_permissions", p)
                if perm:  # POSIX mode bits / Windows DACL (both implemented and enforced)
                    problems.append("camera credentials file is accessible by other accounts")
                if self.platform.name == "windows" and creds.protection != "dpapi":
                    log.warning("camera credentials are stored as plain text; protect them by saving the "
                                "camera account again in the Sentinel window (Camera page), or with "
                                "'SentinelService.exe set-camera-credentials --config <file>'")
                    self.ledger.add_event("warning", "config", "secret_plaintext",
                                          "Camera credentials file is not DPAPI-protected")
            except CredentialError as exc:
                problems.append(str(exc))
        if not problems:
            # Hardening 2026-12-11: known-answer self-tests of the hashing the evidence depends on, and the
            # identity (SHA-256) of the FFmpeg / FFprobe that will make the recordings, written into the
            # recording log at every start. A failure stops the recorder before it records (C-001).
            from .selftest import startup_check

            st_problems, st_record = startup_check(cfg.tools.ffmpeg, cfg.tools.ffprobe, cfg.data_path)
            self.ledger.add_event("error" if st_problems else "audit", "recorder", "self_test",
                                  "Start-up self-test failed" if st_problems else "Start-up self-test passed",
                                  st_record)
            problems += st_problems
            # F-PROV-1: the event above names the build that is running. What is odd about it is said aloud too;
            # it does not stop the recorder.
            from .selftest import build_concerns

            for concern in build_concerns(st_record.get("build") or {}):
                log.warning("this program's build: %s", concern)
                self.ledger.add_event("warning", "recorder", "build_identity", f"This program's build: {concern}",
                                      {"build": st_record.get("build")})
        if problems:
            for p in problems:
                log.error("cannot start recording: %s", p)
            self._fatal = ["C-001"]
            self._terminal = True
            self._write_status(force=True)
            self.ledger.add_event("error", "recorder", "startup_failed", "; ".join(problems))
            self._anchor_chain("startup_failed")
            self._maybe_report()
            return EXIT_CONFIG

        self.integrity = IntegrityWorker(cfg, self.ledger, self.platform, version,
                                         audit_interval_s=cfg.service.audit_interval_s,
                                         chain_verify_interval_s=cfg.service.chain_verify_interval_s)
        self.finalizer = Finalizer(cfg, self.ledger, self.platform, self.storage, version,
                                   on_sealed=self.integrity.submit)
        report = Recovery(cfg, self.ledger, self.finalizer).run()
        log.info("startup recovery: %s", report)
        self._anchor_chain("service_start")
        self.finalizer.start()
        self.integrity.start()
        w0, m0, _ = read_clock_pair(self.clock)
        self._host_clock = ClockStepDetector(w0, m0, cfg.recording.clock_step_tolerance_s)
        self._next_clock_obs = self.clock.mono() + cfg.service.clock_observation_interval_s
        self._sample_clock("startup")
        from .retention.manager import RetentionManager

        self.retention = RetentionManager(cfg, self.ledger, disk_usage=self._disk_usage)
        if cfg.retention.enabled:          # admin decision; OFF by default
            self.retention.start()
        self.keep_awake = KeepAwake().start()
        if self.schedule is not None:
            log.info("recording schedule is on:\n%s", render_plan(self.schedule, self.clock.wall(), days=7))
        uses_motion = self.schedule is not None and self.schedule.uses_motion
        if (uses_motion or cfg.motion.markers) and not cfg.camera.pending:
            url = detection_url(url_with_credentials(cfg.camera.url, creds), cfg.motion.stream_path)
            self.motion = MotionDetector(cfg.tools.ffmpeg, url, cfg.motion, cfg.camera.transport,
                                         cfg.camera.input_format, self.platform.low_priority_popen_kwargs(),
                                         on_period=self._log_motion_period if cfg.motion.markers else None).start()
            log.info("motion detection on (%s; keep recording %.0f s after the last motion)",
                     f"second stream {cfg.motion.stream_path}" if cfg.motion.stream_path else "main stream key frames",
                     cfg.motion.keep_recording_s)
        quiet_path = cfg.data_path / QUIET_STATE
        if self.motion is not None and uses_motion and cfg.motion.no_motion_days > 0:
            self.quiet = QuietWatch(cfg.motion, quiet_path)
            self.motion.force_record = self.quiet.active
            log.info("no-motion fail safe on: records all the time after %g counted day(s) without motion "
                     "(counting %s; %s so far%s)", cfg.motion.no_motion_days,
                     ", ".join(self.quiet.snapshot()["count_days"]), quiet_duration(self.quiet.quiet_s),
                     "; ON now" if self.quiet.active else "")
        else:
            QuietWatch.forget(quiet_path)        # off: an old count is not used when it is switched on later
        if not cfg.camera.pending:
            # Live view for the window, on demand only (sentinel.preview); never affects recording.
            from .preview import PreviewWorker

            self.preview = PreviewWorker(cfg, url_with_credentials(cfg.camera.url, creds),
                                         self.platform.low_priority_popen_kwargs(), clock=self.clock.wall).start()
        self.supervisor = RecordingSupervisor(
            cfg, self.ledger, self.platform, self.storage, self.finalizer,
            url_with_credentials(cfg.camera.url, creds), self.stop_event, clock=self.clock,
            ffmpeg_version=version, tick=self._tick, schedule=self.schedule, motion=self.motion)
        self._write_status(force=True)
        self.platform.notify("READY=1")
        exit_code = EXIT_OK
        if self.cfg.service.watchdog_timeout_s < 60:
            log.warning("watchdog_timeout_s=%.0f is short; a normal camera reconnect may pause the recording "
                        "loop for up to ~50 s (120 s recommended)", self.cfg.service.watchdog_timeout_s)
        self.watchdog.start()
        try:
            self.supervisor.run_forever()
        except Exception:
            log.exception("recording supervisor failed repeatedly; exiting so the service manager restarts it")
            self.ledger.add_event("error", "recorder", "supervisor_crash",
                                  "Recording supervisor failed repeatedly; service restarting")
            self._fatal = ["R-006"]
            exit_code = EXIT_RUNTIME
        finally:
            self.watchdog.stop()
            self.platform.notify("STOPPING=1")
            if self._system_shutdown:
                # The OS gives a bounded window (Windows pre-shutdown, SHUTDOWN_DRAIN_BUDGET_S).
                # Whatever is not sealed in time stays unsealed on disk and is sealed by startup
                # recovery at the next boot (the same path as a crash; nothing is lost or altered).
                drained = self.finalizer.stop(drain_timeout=SHUTDOWN_DRAIN_S, job_timeout=SHUTDOWN_JOB_S)
                self.integrity.stop(timeout=SHUTDOWN_INTEGRITY_S)
            else:
                drained = self.finalizer.stop()
                self.integrity.stop()
            if self.retention is not None:
                self.retention.stop()
            if self.keep_awake is not None:
                self.keep_awake.stop()
            if self.motion is not None:
                self.motion.stop()
            if self.quiet is not None:
                self.quiet.save(self.clock.wall())
            if self.preview is not None:
                self.preview.stop()
            if not drained:
                log.error("finaliser did not drain before shutdown; recovery will complete it on next start")
            if self.integrity.alive:
                log.warning("video fingerprinting is still busy at shutdown; the unfinished segment is "
                            "fingerprinted again at the next start")
            self.ledger.add_event("audit", "recorder", "service_stop", "Recorder service stopped",
                                  {"drained": drained, "exit_code": exit_code})
            self._anchor_chain("service_stop")
            # A crash is reported as an error, never as a clean stop.
            self._write_status(force=True, stopping=exit_code == EXIT_OK)
            if exit_code != EXIT_OK:
                self._maybe_report()
            # An observation still querying the OS must not write after the ledger is closed: it
            # checks _closing before writing; the join covers its worst-case query time.
            self._closing.set()
            if self._clock_obs_thread is not None:
                self._clock_obs_thread.join(30)
            self.ledger.close()
        return exit_code

    def _log_motion_period(self, start: float, end: float, peak: float) -> None:
        """Reviewer marker: one stretch of motion, in the (tamper-evident) recording log."""
        try:
            self.ledger.add_event("info", "motion", "motion_period", "Motion seen by the camera",
                                  {"camera_id": self.cfg.camera.id, "start_utc": iso_utc(start),
                                   "end_utc": iso_utc(end), "peak_changed_percent": round(peak, 2),
                                   "source": "second stream" if self.cfg.motion.stream_path else "main stream key frames"})
        except LedgerClosed:
            log.info("motion period %s-%s not logged: service stopping", iso_utc(start), iso_utc(end))

    def _watch_quiet(self) -> None:
        """No-motion fail safe: count the watching time without motion and switch the fail safe on or off
        (sentinel.motion.QuietWatch). Never stops the recording loop."""
        q, m, s = self.quiet, self.motion, self.schedule
        if q is None or m is None or s is None:
            return
        try:
            wall = self.clock.wall()
            # Movement in part of the picture only: the light being switched (a change of the whole picture)
            # records, but does not show that the detector still notices movement (0.3.22).
            change = q.update(self.clock.mono(), wall, watching=m.healthy(), counts=counts_now(s, q.days, wall),
                              motion_count=m.scene_motion_count, last_motion_epoch=m.last_scene_motion_epoch)
            m.force_record = q.active
            if change is None or self.ledger is None:
                return
            snap = q.snapshot()
            detail = {"no_motion_days": self.cfg.motion.no_motion_days, "count_days": snap["count_days"],
                      "watched_without_motion_s": snap["quiet_s"], "last_motion_utc": snap["last_motion_utc"]}
            if change == "started":
                log.warning("no motion seen in %s of watching: recording all the time until motion is seen",
                            quiet_duration(q.quiet_s))
                self.ledger.add_event("warning", "motion", "motion_quiet_fail_safe",
                                      "No motion seen for the set number of days: recording all the time until "
                                      "motion is seen again (fail safe)", detail)
            else:
                log.info("motion seen again: recording only on motion again")
                self.ledger.add_event("audit", "motion", "motion_quiet_ended",
                                      "Motion seen again: the no-motion fail safe is off", detail)
        except Exception:
            log.exception("the no-motion fail safe could not be evaluated")

    def _motion_broken(self) -> bool:
        """W-001: the detector is in use and gets no usable pictures. In a motion period the recorder then
        records all the time; in any period motion is no longer marked for reviewers. Before 0.3.31 this was
        said only in a motion period: with markers and no schedule (what first-run setup writes), or in the
        recording hours, a detector without pictures showed no alert at all (review 2026-12-07)."""
        m = self.motion
        if m is None:
            return False
        try:
            return not m.healthy() and not m.warming_up()
        except Exception:
            return False

    def _mode_now(self) -> str:
        """What the schedule says now ("record" without a schedule)."""
        try:
            return self.schedule.mode_at(self.clock.wall()) if self.schedule is not None else "record"
        except Exception:
            return "record"

    def _watch_detector(self) -> None:
        """One recording-log entry when the detector stops working and one when it works again: the log then
        shows for which time motion could not be marked or acted on. Never stops the recording loop."""
        m = self.motion
        if m is None or self.ledger is None:
            return
        try:
            broken = self._motion_broken()
            down = self._detector_down_epoch is not None
            if down and broken:
                if self._detector_ok_since is not None:      # it stopped again before it was logged as working
                    self._detector_ok_since = None
                    self._detector_flaps += 1
                return
            if down and not broken:
                # Review 2026-12-10 (hardening 2026-12-11): a detector that flapped wrote an entry every few seconds.
                # "Working again" is written once it has worked for DETECTOR_UP_HOLD_S without a stop, with the
                # time it began to work and how often it stopped in between.
                if self._detector_ok_since is None:
                    self._detector_ok_since = (self.clock.mono(), self.clock.wall())
                if self.clock.mono() - self._detector_ok_since[0] < DETECTOR_UP_HOLD_S:
                    return
            if broken == down:
                return
            wall = self.clock.wall()
            source = "second stream" if self.cfg.motion.stream_path else "main stream key frames"
            if broken:
                self._detector_down_epoch = wall
                # FFmpeg's last line, for the person who puts it right. The detector has redacted it; once
                # more here, and cut short, because the recording log is kept and handed on.
                why = redact(str(m.last_error or ""))[:200] or None
                log.warning("motion detection is not working (%s; %s)", source, why or "no pictures")
                self.ledger.add_event(
                    "warning", "motion", "motion_detector_down",
                    "Motion detection is not working: motion is not marked, and where the schedule says record on "
                    "motion the recorder records all the time",
                    {"source": source, "schedule_now": self._mode_now(), "restarts": m.restarts,
                     "last_error": why})
            else:
                since, self._detector_down_epoch = self._detector_down_epoch, None
                ok_wall = self._detector_ok_since[1] if self._detector_ok_since else wall
                flaps, self._detector_ok_since, self._detector_flaps = self._detector_flaps, None, 0
                log.info("motion detection is working again")
                self.ledger.add_event(
                    "audit", "motion", "motion_detector_up", "Motion detection is working again",
                    {"source": source, "not_working_since_utc": iso_utc(since) if since else None,
                     "working_since_utc": iso_utc(ok_wall),
                     "not_working_s": round(max(0.0, ok_wall - since), 1) if since else None,
                     "stopped_again_meanwhile": flaps})
        except LedgerClosed:
            pass
        except Exception:
            log.exception("the state of motion detection could not be logged")

    def _audit_start(self) -> None:
        assert self.ledger is not None
        cfg_hash = None
        if self.cfg.source_path:
            cfg_hash = hashlib.sha256(Path(self.cfg.source_path).read_bytes()).hexdigest()
        prev = self.ledger.query("SELECT detail FROM events WHERE code='service_start' ORDER BY event_id DESC LIMIT 1")
        prev_hash = json.loads(prev[0]["detail"]).get("config_sha256") if prev and prev[0]["detail"] else None
        self.ledger.add_event("audit", "recorder", "service_start", f"Recorder service {__version__} started",
                              {"config_sha256": cfg_hash, "camera_id": self.cfg.camera.id,
                               "platform": self.platform.name})
        if prev and prev_hash != cfg_hash:
            self.ledger.add_event("audit", "config", "config_changed", "Configuration changed since last start",
                                  {"previous_sha256": prev_hash, "current_sha256": cfg_hash})
        if self.cfg.camera.include_audio:
            # Sound is a collection-scope decision (docs/00 R5): every start with it switched on says so.
            self.ledger.add_event("audit", "config", "audio_enabled",
                                  "Sound recording is switched on in the settings",
                                  {"audio_format": self.cfg.camera.audio_format,
                                   "native_audio": self.cfg.camera.native_audio})
            # Whether the camera's own sound is kept unchanged is part of that decision (native sound, 2026-12-12).
            native = self.cfg.camera.native_audio
            self.ledger.add_event("audit", "config", "audio_native_on" if native else "audio_native_off",
                                  "The camera's own sound is kept unchanged beside the video" if native else
                                  "The camera's own sound is not kept: the video files hold the recorder's AAC "
                                  "copy only", {"native_audio": native})

    # ------------------------------------------------------------------ periodic work (supervisor thread)
    def _tick(self) -> None:
        """Called from the recording loop. Watchdog ping proves the loop itself is alive."""
        self.watchdog.beat()
        self.platform.notify("WATCHDOG=1")
        now = self.clock.mono()
        self._check_clock(now)
        self._watch_quiet()
        self._watch_detector()
        if now >= self._next_power_check:
            self._next_power_check = now + POWER_CHECK_INTERVAL_S
            self._check_power()
        if now >= self._next_janitor:
            self._next_janitor = now + self.cfg.service.janitor_interval_s
            try:
                self._janitor(now)
            except Exception:
                log.exception("janitor failed")
        self._write_status()

    def _check_power(self) -> None:
        """H-001 when a power setting would still put this computer to sleep (sentinel.power)."""
        try:
            ps = read_power_settings()
            awake = self.keep_awake.active if self.keep_awake is not None else None
            risks = sleep_risks(ps, awake)
            if risks and risks != self._power_risks:
                log.warning("power settings would stop recording: %s", "; ".join(risks))
                if self.ledger is not None:
                    self.ledger.add_event("warning", "power", "sleep_risk",
                                          "This computer is set to go to sleep, which would stop recording",
                                          {"risks": risks})
            self._power_risks = risks
            self._power = {"keep_awake": awake, "keep_awake_error": getattr(self.keep_awake, "error", None),
                           "settings": ps.to_dict(), "risks": risks}
        except Exception:
            log.exception("power settings check failed")

    def _check_clock(self, now: float) -> None:
        offset = self.clock.wall() - now
        if self._clock_offset is not None and abs(offset - self._clock_offset) > self.cfg.recording.clock_step_tolerance_s:
            step = offset - self._clock_offset
            log.error("system clock stepped by %+.1f s", step)
            self._clock_anomaly_until = now + 24 * 3600
            assert self.ledger is not None
            try:
                self.ledger.add_event("warning", "clock", "clock_step_service",
                                      f"System clock changed by {step:+.1f} s", {"step_s": step})
                self.ledger.flag_open_gap_clock_anomaly(self.cfg.camera.id)
            except Exception:
                log.exception("could not record clock step")
            self._sample_clock("clock_step")
        self._clock_offset = offset
        if self._host_clock is not None:
            w_pair, m_pair, spread = read_clock_pair(self.clock)   # tight pair, not ``now``
            self._host_clock.update(w_pair, m_pair, spread)
        if now >= self._next_ntp:
            # In the background, and with [service] max_sync_age_s, the same rule as the clock
            # observations (review 2026-11-10: T-002 ignored the setting, and w32tm could hold
            # the recording loop for up to ~20 s).
            self._next_ntp = now + 300.0
            if self._ntp_thread is None or not self._ntp_thread.is_alive():
                self._ntp_thread = threading.Thread(target=self._check_time_sync, name="time-sync-check", daemon=True)
                self._ntp_thread.start()
        if now >= self._next_clock_obs:
            self._next_clock_obs = now + self.cfg.service.clock_observation_interval_s
            self._sample_clock("periodic")

    def time_sync_check(self) -> bool | None:
        """Is the OS clock synchronised? (Tests replace this: the host's state is not under test.)"""
        return query_os_time_sync(max_sync_age_s=self.cfg.service.max_sync_age_s or None).synchronized

    def _check_time_sync(self) -> None:
        try:
            self._ntp = self.time_sync_check()
        except Exception:
            log.exception("time synchronisation check failed")
            self._ntp = None

    # ------------------------------------------------------------------ clock observations (E1)
    def _sample_clock(self, reason: str) -> None:
        """Record a clock observation in the background (OS query commands can take seconds;
        the recording loop must not wait for them). Skipped if one is still running."""
        if self._clock_obs_thread is not None and self._clock_obs_thread.is_alive():
            return
        self._clock_obs_thread = threading.Thread(target=self._observe_clock, args=(reason,),
                                                  name="clock-observation", daemon=True)
        self._clock_obs_thread.start()

    def _observe_clock(self, reason: str) -> None:
        try:
            wall, mono, _ = read_clock_pair(self.clock)
            svc = self.cfg.service
            osync = query_os_time_sync(max_sync_age_s=svc.max_sync_age_s or None)
            ref = sntp_offset(svc.time_reference_server, clock=self.clock.wall) if svc.time_reference_server else None
            host = self._host_clock
            cols: dict = {
                "observed_utc": iso_utc(wall), "mono_s": mono, "reason": reason, "platform": self.platform.name,
                "sync_tool": osync.tool,
                "synchronized": None if osync.synchronized is None else int(osync.synchronized),
                "sync_source": osync.source, "last_sync_utc": osync.last_sync_utc, "os_offset_s": osync.offset_s,
                "os_detail": json.dumps(osync.detail, sort_keys=True, default=str),
                "wall_minus_mono_s": wall - mono,
                "host_clock_drift_s": round(host.drift_s, 6) if host else None,
                "host_clock_drift_ppm": (round(host.drift_ppm, 3) if host and host.drift_ppm is not None else None),
                "clock_steps_total_s": round(host.total_s, 6) if host else None,
            }
            if ref is not None:
                # Measured offset of this PC's clock from the configured reference (E1).
                cols.update(ref_server=svc.time_reference_server, ref_offset_s=ref.offset_s,
                            ref_delay_s=ref.delay_s, ref_detail=json.dumps(ref.detail, sort_keys=True))
            sup = self.supervisor
            if sup is not None:
                with sup.live.lock:
                    lv = sup.live
                    if lv.ffmpeg_running:
                        cols.update(run_id=lv.run_id, stream_time_s=lv.last_out_time_s,
                                    camera_drift_ppm=lv.camera_drift_ppm, time_correction_s=lv.time_correction_s)
            assert self.ledger is not None
            if self._closing.is_set():
                log.info("clock observation (%s) discarded: service is stopping", reason)
                return
            insert_clock_observation(self.ledger, cols)
            self.last_clock_observation = {k: cols.get(k) for k in (
                "observed_utc", "reason", "sync_tool", "synchronized", "sync_source", "last_sync_utc", "os_offset_s",
                "ref_server", "ref_offset_s", "host_clock_drift_ppm")}
            log.info("clock observation (%s): synchronized=%s source=%s os offset=%s reference offset=%s "
                     "host drift=%s ppm", reason, osync.synchronized, osync.source, osync.offset_s,
                     cols.get("ref_offset_s"), cols["host_clock_drift_ppm"])
        except Exception:
            log.exception("could not record clock observation")

    def _janitor(self, now: float) -> None:
        assert self.ledger is not None and self.finalizer is not None and self.integrity is not None
        if not self.finalizer.alive and not self.stop_event.is_set():
            log.critical("finaliser thread died; restarting it")
            self.ledger.add_event("error", "recorder", "finalizer_restarted", "Verification worker restarted")
            self.finalizer.start()
        if not self.integrity.alive and not self.stop_event.is_set():
            log.critical("integrity worker died; restarting it")
            self.ledger.add_event("error", "integrity", "integrity_worker_restarted", "Integrity worker restarted")
            self.integrity.start()
        if (self.retention is not None and self.cfg.retention.enabled and not self.retention.alive
                and not self.stop_event.is_set()):
            log.critical("retention worker died; restarting it")
            self.retention.start()
        current = self.supervisor.live.run_id if self.supervisor and self.supervisor.live.ffmpeg_running else None
        for seg in self.ledger.unsealed_segments(exclude_run_id=current):
            if seg["finalize_attempts"] >= MAX_FINALIZE_ATTEMPTS or self.finalizer.is_queued(seg["segment_id"]):
                continue
            path = self.cfg.spool_path / seg["rel_path"]
            if path.exists() and time.time() - path.stat().st_mtime < 10.0:
                continue  # still changing: never seal a file that may be written
            kind = "closed" if seg["state"] == str(SegmentState.CLOSED) else "interrupted"
            log.warning("janitor: retrying unsealed segment %s (%s)", seg["rel_path"], kind)
            self.finalizer.submit(SegmentJob(seg["segment_id"], kind))
        # A gap record that failed (e.g. the ledger was busy) is retried now, not only at the next
        # start (review 2026-11-10: the outage was otherwise missing until then).
        for run in self.ledger.runs_needing_gap():
            if run["run_id"] == current or self.finalizer.gap_queued(run["run_id"]):
                continue
            log.warning("janitor: retrying the gap record after run %s", run["run_id"])
            self.finalizer.submit(GapJob(run["run_id"], run["end_reason"] or "internal_error",
                                         {"retried_by": "janitor", "exit_code": run["exit_code"]}))
        if now >= self._next_checkpoint:
            self._next_checkpoint = now + 3600.0
            self.ledger.checkpoint()
        snap = self.cfg.ledger_snapshot_path
        if snap is not None and now >= self._next_snapshot:
            self._next_snapshot = now + LEDGER_SNAPSHOT_INTERVAL_S
            try:
                self.ledger.write_snapshot(snap)
            except Exception:
                log.exception("could not write the operator ledger snapshot")
        if now >= self._next_anchor:
            self._next_anchor = now + self.cfg.service.chain_anchor_interval_s
            self._anchor_chain("periodic")

    def _anchor_chain(self, reason: str) -> None:
        """Copy the recording-log chain head to the append-only anchor log (docs/07). Periodic
        anchors are skipped when nothing was logged since the last one."""
        try:
            assert self.ledger is not None
            head = current_chain_head(self.ledger)
            if head is None or (reason == "periodic" and head == self._last_anchor):
                return
            append_anchor(self.cfg.data_path / ANCHOR_LOG_NAME, head, reason, fsync_dir=self.platform.fsync_dir)
            self._last_anchor = head
        except Exception:
            log.exception("could not save the recording-log chain head")

    # ------------------------------------------------------------------ status
    def _write_status(self, force: bool = False, stopping: bool = False) -> None:
        now = self.clock.mono()
        if not force and now - self._last_status_mono < self.cfg.service.status_interval_s:
            return
        self._last_status_mono = now
        try:
            doc = self._build_status(now, stopping)
            write_status(self.status_path, doc)
            if doc.alert:
                self.platform.notify(f"STATUS={doc.alert['message']}")
            crit = {a["code"] for a in doc.alerts if a["severity"] >= Severity.CRITICAL}
            if crit - self._critical_codes:
                self._maybe_report(reason="critical alert: " + ", ".join(sorted(crit - self._critical_codes)))
            self._critical_codes = crit
        except Exception:
            log.exception("could not write status file")

    def _maybe_report(self, reason: str = "startup failure") -> None:
        def work() -> None:
            try:
                self.last_report = str(build_report(self.cfg, reason))
            except Exception:
                log.exception("could not build diagnostic report")
        threading.Thread(target=work, name="diagnostics", daemon=True).start()

    def _build_status(self, now: float, stopping: bool) -> StatusDocument:
        cfg, rec = self.cfg, self.cfg.recording
        sample = self.storage.sample() if self.storage else None
        sup, fin, integ = self.supervisor, self.finalizer, self.integrity
        errors = list(self._fatal)
        live_d: dict = {}
        ffmpeg_running = media_seen = in_backoff = False
        since_adv = last_media = None
        attempts, unstable, last_end = 0, 0, None
        clock_anomaly = now < self._clock_anomaly_until
        paused, resume_epoch, resumed_mono, pause_since = False, None, None, None
        motion_idle = False
        media_since = None
        motion_failures = 0
        audio_missing = audio_suspended = audio_native_missing = False
        if sup is not None:
            with sup.live.lock:
                lv = sup.live
                paused, resume_epoch, resumed_mono = lv.scheduled_pause, lv.resume_epoch, lv.resumed_mono
                motion_idle = lv.motion_idle
                media_since = lv.media_since_mono if lv.media_seen else None
                motion_failures = lv.motion_record_failures
                pause_since = lv.pause_since_epoch
                ffmpeg_running, media_seen, in_backoff = lv.ffmpeg_running, lv.media_seen, lv.in_backoff
                since_adv = (now - lv.last_advance_mono) if lv.last_advance_mono is not None else None
                last_media = lv.last_media_mono_any
                attempts, last_end = lv.attempts, lv.last_end_reason
                unstable = unstable_restarts(lv.recent_run_ends, now)
                if abs(lv.clock_step_s) > rec.clock_step_tolerance_s or lv.clock_slew_run:
                    clock_anomaly = True
                live_d = {"run_id": lv.run_id, "run_started_utc": lv.run_launched_utc,
                          "stream_time_s": lv.last_out_time_s, "fps": lv.fps, "attempts": lv.attempts,
                          "last_end_reason": lv.last_end_reason, "clock_step_s": round(lv.clock_step_s, 3),
                          "stream_lag_s": round(lv.lag_s, 3), "internal_errors": lv.internal_errors,
                          "camera_drift_ppm": lv.camera_drift_ppm, "host_clock_drift_ppm": lv.host_clock_drift_ppm,
                          "time_correction_s": (round(lv.time_correction_s, 3)
                                                if lv.time_correction_s is not None else None),
                          "retry_in_s": (round(lv.next_attempt_mono - now, 1) if lv.next_attempt_mono else None)}
                if cfg.camera.include_audio:
                    # Sound: what was asked for, what this run was started with, and what its file really
                    # holds (read back a few seconds into the run; None until then).
                    stored = dict(lv.audio_stored) if lv.audio_stored is not None else None
                    live_d["audio"] = {"wanted": cfg.camera.audio_format, "action": lv.audio_action,
                                       "stored": stored, "suspended": lv.audio_suspended,
                                       # native sound (2026-12-11): the camera's own sound is also kept unchanged
                                       # in this run. 0.3.36: Status says so, and N-003 when it is wanted and
                                       # the camera sends sound but this run does not keep it.
                                       "native": lv.audio_native,
                                       "native_wanted": cfg.camera.native_audio,
                                       "camera": dict(lv.audio_camera) if lv.audio_camera else None,
                                       "text": audio_status_text(
                                           lv.audio_action, stored, lv.audio_suspended,
                                           bool(lv.audio_native) if cfg.camera.native_audio else None)}
                    audio_suspended = lv.audio_suspended
                    audio_missing = (lv.audio_action != "off" and lv.ffmpeg_running and stored is not None
                                     and not stored.get("codec"))
                    audio_native_missing = bool(cfg.camera.native_audio and lv.audio_action != "off"
                                                and lv.ffmpeg_running and stored is not None
                                                and stored.get("codec") and not lv.audio_native)

        since_seal = None
        verify_problem = verify_critical = corrupt_recent = False
        integrity_d: dict = {}
        if fin is not None:
            if fin.has_recent_errors():
                verify_problem = True
            # Counted from this run's first media when that is later: after a long outage,
            # pause or motion standby the new run's first file is not due yet (review
            # 2026-11-10: false critical R-005 on every reconnect / resume / motion wake).
            # Nothing sealed yet in this process: counted from the service start (review
            # 2026-11-12: video first arriving > 1.5 segments after the start raised R-005).
            base = fin.last_good_seal_mono if fin.last_good_seal_mono is not None else self._started_mono
            since_seal = seal_age(now, base, media_since)
            corrupt_recent = fin.last_corrupt_mono is not None and now - fin.last_corrupt_mono < 3600
            integrity_d["verification_queue"] = fin.pending()
        if integ is not None:
            integrity_d["content_hash_backlog"] = integ.backlog()
            integrity_d["content_hashed_since_start"] = integ.hashed
            integrity_d["content_hash_timeouts"] = getattr(integ, "timeouts", 0)   # slow machine: administrators
            if any(now - t < 600 for t, _ in integ.recent_errors):
                verify_problem = True
        integrity_d["last_diagnostic_report"] = self.last_report

        last_seg = gap = None
        ledger_altered = ledger_unprotected = False
        ever_recorded = last_media is not None
        outage = None
        outage_since = None
        if self.ledger is not None:
            try:
                row = self.ledger.latest_sealed_segment(cfg.camera.id)
                if row is not None:
                    ever_recorded = True
                    last_seg = {"segment_id": row["segment_id"], "start_utc": row["start_utc"],
                                "end_utc": row["end_utc"], "state": row["state"]}
                g = self.ledger.open_gap(cfg.camera.id)
                if g is not None:
                    gap = {"since_utc": g["start_utc"], "reason": g["reason"], "attempts": g["attempts"]}
                    if g["start_utc"]:
                        gap["seconds"] = round(time.time() - parse_iso_utc(g["start_utc"]), 1)
                current = sup.live.run_id if sup is not None and ffmpeg_running else None
                stuck = self.ledger.unsealed_segments(exclude_run_id=current)
                overdue = [s for s in stuck if s["finalize_attempts"] >= MAX_FINALIZE_ATTEMPTS]
                old = [s for s in stuck if time.time() - parse_iso_utc(s["updated_utc"]) > rec.segment_seconds * 2 + 120]
                integrity_d["unsealed_segments"] = len(stuck)
                if overdue:
                    verify_critical = True
                elif old:
                    verify_problem = True
                if integ is not None and integ.outstanding_audit_failures():
                    verify_critical = True
                    integrity_d["audit_failures"] = integ.outstanding_audit_failures()
                # Chain head anchored in every status file (docs/07); verification result for support.
                head = self.ledger.chain_head()
                chain_d: dict = head.to_dict() if head is not None else {}
                rep = integ.chain_report if integ is not None else None
                chain_d["last_check_utc"] = rep.checked_utc if rep else None
                chain_d["last_check_ok"] = rep.ok if rep else None
                if rep is not None and rep.first is not None:
                    chain_d["first_problem_entry"] = rep.first.position
                    chain_d["problems"] = len(rep.findings)
                if rep is not None and rep.faults:
                    chain_d["protection_gaps"] = len(rep.faults)
                if self.ledger.chain_discrepancies or self.ledger.chain_failures:
                    chain_d["discrepancies_found_on_write"] = self.ledger.chain_discrepancies
                    chain_d["entries_not_written"] = self.ledger.chain_failures
                integrity_d["ledger_chain"] = chain_d
                # V-003: signs of alteration. V-004: entries could not be written (system fault).
                ledger_altered = bool((integ is not None and integ.chain_altered) or self.ledger.chain_discrepancies)
                ledger_unprotected = bool((integ is not None and integ.chain_unprotected)
                                          or self.ledger.chain_failures)
            except Exception as exc:  # ledger trouble is itself a system error
                log.exception("ledger query failed while building status")
                errors.append("D-001")
                integrity_d["ledger_error"] = str(exc)
        # Outage length: measured from when media last advanced; after a service restart the
        # ledger's open gap (wall clock) is the only memory of when the outage began.
        candidates = []
        if last_media is not None:
            candidates.append(now - last_media)
        gap_is_pause = bool(gap and gap.get("reason") in ("scheduled_pause", "motion_idle"))
        if gap and gap.get("seconds") is not None and not gap_is_pause:   # a planned pause is not an outage
            candidates.append(gap["seconds"])
        if not candidates:
            candidates.append(now - self._started_mono)
        outage = max(candidates)
        outage_since = (gap["since_utc"] if gap and gap.get("since_utc") and not gap_is_pause
                        else iso_utc(time.time() - outage))
        if resumed_mono is not None and now - resumed_mono < outage:
            # After a scheduled pause, an outage is measured from the scheduled restart.
            outage = now - resumed_mono
            outage_since = iso_utc(time.time() - outage)

        m = Measurements(
            now_mono=now, service_started_mono=self._started_mono, ffmpeg_running=ffmpeg_running,
            media_seen_this_run=media_seen, seconds_since_media_advance=since_adv,
            seconds_since_last_seal=since_seal,
            storage_level=sample.level if sample else StorageLevel.OK,
            storage_error=sample.error if sample else None, component_errors=errors,
            in_backoff=in_backoff, stopping=stopping, outage_seconds=outage, outage_since_utc=outage_since,
            last_end_reason=last_end, ever_recorded=ever_recorded, attempts=attempts,
            unstable_restarts=unstable, clock_anomaly=clock_anomaly, clock_synchronized=self._ntp,
            corrupt_recent=corrupt_recent, verify_problem=verify_problem, verify_critical=verify_critical,
            ledger_altered=ledger_altered, ledger_unprotected=ledger_unprotected, simulated=cfg.camera.development_source,
            scheduled_pause=paused, resumed_s=(now - resumed_mono) if resumed_mono is not None else None,
            camera_pending=cfg.camera.pending, motion_idle=motion_idle,
            motion_broken=self._motion_broken(), motion_record_failures=motion_failures,
            motion_quiet=bool(self.quiet is not None and self.quiet.active),
            audio_missing=audio_missing, audio_suspended=audio_suspended,
            audio_native_missing=audio_native_missing)
        d = evaluate(m, rec.stall_timeout_s, rec.segment_seconds, rec.connect_timeout_s, rec.escalate_after_s)
        if self.schedule is not None:
            for a in d.alerts:
                if a.code == "P-001":      # name the resume time, in the schedule's time zone
                    generic, a.message = a.message, pause_message(self.schedule, resume_epoch)
                    a.detail = {"resume_utc": iso_utc(resume_epoch) if resume_epoch else None,
                                "paused_since_utc": iso_utc(pause_since) if pause_since else None}
                    d.messages[:] = [a.message if x == generic else x for x in d.messages]

        storage_d = {}
        if sample is not None:
            storage_d = {"level": str(sample.level), "free_bytes": sample.free_bytes,
                         "total_bytes": sample.total_bytes, "rate_bytes_per_s": sample.rate_bytes_per_s,
                         "seconds_until_attention": sample.seconds_until_critical}
        doc = StatusDocument(
            overall=str(d.overall), camera_link=str(d.link), messages=d.messages, camera_id=cfg.camera.id,
            generated_utc=iso_utc(time.time()), heartbeat_epoch=time.time(),
            service={"version": __version__, "platform": self.platform.name,
                     "uptime_s": round(now - self._started_mono, 1), "simulated_camera": cfg.camera.development_source,
                     "clock_synchronized": self._ntp, "clock_observation": self.last_clock_observation},
            recording=live_d, storage=storage_d, integrity=integrity_d, last_segment=last_seg, open_gap=gap,
            terminal=self._terminal, power=dict(self._power))
        if self.schedule is not None:
            nxt = resume_epoch if paused else self.schedule.next_change(self.clock.wall())
            doc.schedule = {"enabled": True, "paused": paused, "timezone": cfg.schedule.timezone,
                            "next_change_utc": iso_utc(nxt) if nxt else None,
                            "next_change_text": self.schedule.format_local(nxt) if nxt else None,
                            # three modes: ask the schedule (review 2026-11-10: was "pause"/"record" only)
                            "next_change_is": self.schedule.mode_at(nxt) if nxt else None}
        if self.motion is not None:
            # Also without a schedule (0.3.31): the detector then runs for the reviewers' markers, and the
            # status said "Motion: not in use" (review 2026-12-07). "scheduled" tells the two uses apart.
            doc.motion = {**self.motion.snapshot(), "mode_now": self._mode_now(),
                          "scheduled": self.schedule is not None, "markers": bool(cfg.motion.markers),
                          "waiting": motion_idle,
                          "source": f"second stream {cfg.motion.stream_path}" if cfg.motion.stream_path
                          else "main stream key frames"}
            if self.quiet is not None:
                doc.motion["quiet"] = self.quiet.snapshot()
        alerts = list(d.alerts)
        if self._power_risks:
            h = make_alert("H-001", Severity.WARNING, detail={"risks": list(self._power_risks)})
            alerts.append(h)
            doc.messages = doc.messages + [h.message]
        if self.retention is not None:
            try:
                alerts += self._retention_status(doc, sample)
            except Exception:
                log.exception("could not build retention status")
        if cfg.archive.enabled:  # archive-drive copy runs in its own process; show its state and A-0xx alerts here
            try:
                if self._archive_view is None:
                    from .archive.status import RecorderArchiveView

                    a = cfg.archive
                    self._archive_view = RecorderArchiveView(cfg.data_path, cfg.camera.id, a.poll_interval_s,
                                                             a.backlog_alert_hours * 3600, a.not_running_critical_after_s)
                doc.archive, archive_alerts = self._archive_view.evaluate(self.ledger)
                alerts = sorted(alerts + archive_alerts, key=lambda a: -a.severity)
                doc.messages = doc.messages + [a.message for a in archive_alerts]
            except Exception:
                log.exception("could not read archive status")
        apply_alerts(doc, alerts)
        return doc

    # ------------------------------------------------------------------ watchdog (watchdog thread)
    def _on_watchdog_expired(self, age_s: float) -> None:
        """The recording loop is hung. Record what we can — each step bounded, because the hang
        may be holding a lock any of them needs — then end the process for a clean restart."""
        limit = self.cfg.service.watchdog_timeout_s
        msg = (f"WATCHDOG: recording loop has not run for {age_s:.0f} s (limit {limit:.0f} s); "
               f"exiting with code {EXIT_WATCHDOG} so the service manager restarts the recorder")
        _bounded("log", lambda: log.critical(msg), WATCHDOG_STEP_TIMEOUT_S)
        _bounded("threads", self._dump_threads, WATCHDOG_STEP_TIMEOUT_S)
        _bounded("status", lambda: self._write_watchdog_status(age_s), WATCHDOG_STEP_TIMEOUT_S)
        if self.ledger is not None:
            ledger = self.ledger
            _bounded("ledger", lambda: ledger.add_event(
                "error", "recorder", "watchdog_restart",
                "Recording loop stopped responding; recorder restarting",
                {"stalled_s": round(age_s, 1), "limit_s": limit, "exit_code": EXIT_WATCHDOG}),
                WATCHDOG_STEP_TIMEOUT_S)
        _bounded("ffmpeg", self._watchdog_stop_ffmpeg, self.cfg.recording.stop_grace_s + 2.0)
        self._watchdog_exit(EXIT_WATCHDOG)

    def _dump_threads(self) -> None:
        """All thread stacks to a file in the log directory (for support: where was it hung?)."""
        self.cfg.log_path.mkdir(parents=True, exist_ok=True)
        path = self.cfg.log_path / f"watchdog-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.txt"
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"Sentinel {__version__} watchdog thread dump\n")
            fh.flush()
            faulthandler.dump_traceback(file=fh, all_threads=True)

    def _write_watchdog_status(self, age_s: float) -> None:
        # Built without the supervisor's locks or the ledger: either may be what is hung. Not
        # terminal: a restart is expected, so an old R-006 must turn into X-001.
        doc = fatal_status_document(
            "R-006", self.cfg.camera.id, terminal=False, detail={"watchdog_stalled_s": round(age_s, 1)},
            service={"version": __version__, "platform": self.platform.name,
                     "uptime_s": round(self.clock.mono() - self._started_mono, 1),
                     "simulated_camera": self.cfg.camera.development_source,
                     "clock_synchronized": self._ntp, "watchdog_exit": EXIT_WATCHDOG})
        write_status(self.status_path, doc)

    def _watchdog_stop_ffmpeg(self) -> None:
        """Ask FFmpeg to finish its current segment ('q') so the file ends cleanly; startup
        recovery seals it. If it does not exit in time it dies with the process anyway."""
        proc = self.supervisor.current_proc if self.supervisor is not None else None
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return
        try:
            proc.stdin.write(b"q")
            proc.stdin.flush()
        except (OSError, ValueError):
            return
        try:
            proc.wait(self.cfg.recording.stop_grace_s)
        except Exception:
            pass

    def request_shutdown(self) -> None:
        """Stop because the operating system is shutting down: same graceful FFmpeg stop, but the
        verification backlog is drained only within SHUTDOWN_BUDGET_S (rest: recovery at boot)."""
        self._system_shutdown = True
        self.request_stop()

    def _retention_status(self, doc: StatusDocument, sample: Any) -> list[Any]:
        """Retention section of the status ("Oldest footage kept on this computer: <date>") and alerts:
        L-001 when retention is OFF and storage will reach the critical level before the next expected
        swap (measured rate); L-002 when retention is ON but could not free enough space."""
        from .alerts import make_alert
        from .retention.manager import oldest_kept_text

        rcfg = self.cfg.retention
        st = self.retention.status()
        st["text"] = oldest_kept_text(st["oldest_kept_utc"], self.cfg.recording.display_timezone)
        doc.retention = st
        # How long recording can go on counts what may still be removed (0.3.26): a computer that holds its
        # free space at the start level otherwise reads "about 3 days left" for ever, with a week more in hand.
        reclaimable = st.get("reclaimable_bytes")
        rate = getattr(sample, "rate_bytes_per_s", None)
        until = getattr(sample, "seconds_until_critical", None)
        if rcfg.enabled and reclaimable and rate and until is not None and isinstance(doc.storage, dict):
            doc.storage["reclaimable_bytes"] = int(reclaimable)
            doc.storage["seconds_until_attention"] = until + reclaimable / rate
        out = []
        horizon = rcfg.expected_swap_days * 86400
        if (not rcfg.enabled and sample is not None and sample.seconds_until_critical is not None
                and sample.seconds_until_critical < horizon):
            out.append(make_alert("L-001", Severity.WARNING,
                                  detail={"seconds_until_critical": round(sample.seconds_until_critical),
                                          "horizon_s": horizon}))
        last = self.retention.last
        if rcfg.enabled and last is not None and (last.blocked or last.error):
            out.append(make_alert("L-002", Severity.WARNING, detail={"skipped": last.skipped, "error": last.error}))
        doc.messages = doc.messages + [a.message for a in out]
        return out

    def request_stop(self, *_: object) -> None:
        log.info("stop requested")
        self.watchdog.disarm()   # shutdown is supervised by the service manager's stop timeout
        self.stop_event.set()


# ---------------------------------------------------------------------- CLI
def run_recorder(config_path: str | Path, before_run: Callable[[RecorderService], None] | None = None) -> int:
    """Load the configuration and run the recorder in this process until stopped.

    ``before_run`` lets a host (the launcher, a Windows service wrapper) attach an extra stop
    channel to the service before recording starts; it must not block."""
    config_path = Path(config_path).resolve()   # absolute: the process changes directory below
    try:
        cfg = load_config(config_path)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    setup_logging(cfg.log_path, cfg.service.log_level)
    from .install_check import location_problems
    from .paths import safe_cwd

    problems = location_problems(Path(config_path), cfg)
    if problems:
        for p in problems:
            log.error("refusing to record: %s", p)
            print(f"configuration error: {p}", file=sys.stderr)
        return EXIT_CONFIG
    # All paths are absolute by now (config.py); run, and let FFmpeg run, from a folder that
    # standard users cannot write, so nothing is ever loaded from a user-controlled directory.
    os.chdir(safe_cwd())
    svc = RecorderService(cfg)
    signal.signal(signal.SIGINT, svc.request_stop)
    signal.signal(signal.SIGTERM, svc.request_stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, svc.request_stop)  # Windows CTRL_BREAK_EVENT
    if before_run is not None:
        before_run(svc)
    log.info("Sentinel recorder %s starting (camera %s, ffmpeg %s)", __version__, cfg.camera.id, cfg.tools.ffmpeg)
    return svc.run()


def _cmd_run(args: argparse.Namespace) -> int:
    return run_recorder(args.config)


def _cmd_schedule(args: argparse.Namespace) -> int:
    """Print what the recording schedule will do over the next days (for the technician)."""
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"configuration error: {exc}")
        return EXIT_CONFIG
    print(render_plan(RecordingSchedule(cfg.schedule), time.time(), days=args.days))
    return EXIT_OK


def _cmd_check(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"configuration error: {exc}")
        return EXIT_CONFIG
    problems = check_tools(cfg)
    parsed = parse_version(ffmpeg_version(cfg.tools.ffmpeg)) if not problems else None
    if parsed is not None and parsed < MIN_FFMPEG:
        problems.append(f"FFmpeg {parsed[0]}.{parsed[1]} is older than the minimum")
    from .install_check import location_problems

    problems += location_problems(Path(args.config), cfg)
    if cfg.camera.credentials_file:
        try:
            load_credentials(cfg.camera.credentials_file)
        except CredentialError as exc:
            problems.append(str(exc))
    sound = ("excluded" if not cfg.camera.include_audio else
             "INCLUDED (converted to AAC)" if cfg.camera.audio_format == "aac" else "INCLUDED (as sent by the camera)")
    if cfg.camera.include_audio:
        sound += (", the camera's own sound kept unchanged" if cfg.camera.native_audio else
                  ", the camera's own sound not kept")
    print(f"camera {cfg.camera.id}: segments {cfg.recording.segment_seconds:g}s, audio {sound}, "
          f"spool {cfg.storage.spool_dir}")
    if cfg.camera.development_source:
        print("WARNING: development_source = true (simulated/test camera; recordings are not evidence)")
    if cfg.camera.pending:
        print("NOTE: no camera added yet (set up with --camera-later). Nothing is recorded until you run "
              "'Sentinel set-camera' on site.")
    if cfg.schedule.enabled:
        print(render_plan(RecordingSchedule(cfg.schedule), time.time(), days=7))
    if cfg.motion.no_motion_days > 0:
        days = ", ".join(cfg.motion.no_motion_count_days)
        if cfg.schedule.enabled and RecordingSchedule(cfg.schedule).uses_motion:
            print(f"no-motion fail safe: records all the time after {cfg.motion.no_motion_days:g} counted day(s) "
                  f"without motion (counting {days}; schedule pauses and particular dates are not counted)")
        else:
            print("NOTE: [motion] no_motion_days is set, but the schedule has no 'record on motion' period, so "
                  "it does nothing.")
    for p in problems:
        print(f"PROBLEM: {p}")
    print("configuration OK" if not problems else "configuration has problems")
    return EXIT_OK if not problems else EXIT_CONFIG


def stopped_text(doc: dict | None) -> str:
    """For a status document that says the recorder shut down in an orderly way: what happened and when."""
    try:
        at = time.strftime(" at %Y-%m-%d %H:%M:%S UTC", time.gmtime(parse_iso_utc(str((doc or {})["generated_utc"]))))
    except (KeyError, ValueError, OverflowError, OSError):
        at = ""
    return f"The recorder was stopped{at}. Nothing is recorded until it is started again."


def banner(doc: dict | None, problem: str | None) -> str:
    """Large, unmissable text block for terminals and the support console."""
    alert = (doc or {}).get("alert")
    if (doc or {}).get("overall") == "STOPPED":
        # Field report 2026-11-19: a recorder that was stopped in an orderly way wrote this as its last
        # document. That is a known state however old the document is, not "RECORDER NOT RESPONDING" (and,
        # while it was fresh, not "STOPPED / No problems detected" either).
        title, body = "NOT RECORDING: THE RECORDER IS STOPPED", stopped_text(doc)
    elif problem:
        title, body = "RECORDER NOT RESPONDING", problem
    elif alert and alert.get("severity", 0) >= Severity.WARNING:
        title = "RECORDING STOPPED" if alert.get("recording_stopped") else "ATTENTION REQUIRED"
        body = alert["message"]
    else:
        title = {"RECORDING": "RECORDING NORMALLY", "STARTING": "STARTING", "PAUSED": "PAUSED BY SCHEDULE",
                 "WATCHING": "WATCHING FOR MOTION",
                 "CAMERA_NOT_SET_UP": "NOT RECORDING: CAMERA NOT ADDED YET"}.get(
            (doc or {}).get("overall", ""), str((doc or {}).get("overall", "UNKNOWN")))
        body = alert["message"] if alert else "No problems detected."
    width = 72
    lines = ["#" * width, f"#  {title}".ljust(width - 1) + "#", "#" + " " * (width - 2) + "#"]
    for ln in textwrap.wrap(body, width - 6):
        lines.append(f"#  {ln}".ljust(width - 1) + "#")
    lines.append("#" * width)
    return "\n".join(lines)


def _cmd_status(args: argparse.Namespace) -> int:
    from .status import read_status

    cfg = load_config(args.config)
    doc, problem = read_status(cfg.status_path)
    print(banner(doc, problem))
    if args.json and doc:
        print(json.dumps(doc, indent=2))
    healthy = doc is not None and not problem and doc.get("overall") in ("RECORDING", "STORAGE_WARNING")
    return EXIT_OK if healthy else EXIT_RUNTIME


def _cmd_diagnostics(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    path = build_report(cfg, "requested by administrator", Path(args.out) if args.out else None)
    print(f"Diagnostic report: {path}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sentinel-recorder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "check-config", "status", "diagnostics", "schedule"):
        p = sub.add_parser(name)
        p.add_argument("--config", required=True)
        if name == "schedule":
            p.add_argument("--days", type=int, default=14, help="how many days ahead to show")
        if name == "status":
            p.add_argument("--json", action="store_true", help="also print the full status document")
        if name == "diagnostics":
            p.add_argument("--out", help="directory for the report (default: data_dir/diagnostics)")
    args = ap.parse_args(argv)
    return {"run": _cmd_run, "check-config": _cmd_check, "status": _cmd_status,
            "diagnostics": _cmd_diagnostics, "schedule": _cmd_schedule}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
