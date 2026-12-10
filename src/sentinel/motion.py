"""Motion-triggered recording: Sentinel watches the camera for movement (``[motion]``).

Used where the recording schedule (``sentinel.schedule``) says ``action = "motion"``, typically
outside working hours: the recorder records only after motion is seen and keeps recording for
``keep_recording_s`` after the LAST motion; every new motion restarts that timer.

    [motion]
    stream_path = "stream2"     # camera's low-resolution second stream (recommended; "" = main stream)
    keep_recording_s = 120      # keep recording this long after the last motion
    changed_percent = 1.0       # share of the picture that must change to count as motion
    pixel_threshold = 25        # how much a point must brighten/darken to count as changed (0-255)
    min_frames = 2              # motion must be seen in this many analysed frames in a row
    analysis_fps = 4            # frames analysed per second (second stream only)

Motion markers for reviewers (``markers = true``, on in deployed configurations): the detector
also runs while recording, and every stretch of motion (from its first moving frame to its last,
joined when less than ``marker_merge_s`` apart, split every ``MAX_PERIOD_S``) is written to the
recording log as a ``motion_period`` event. The review-drive export lists them per video as
"time into this video", and the operator screen's timeline marks them.

How it works. A separate low-priority FFmpeg reads the camera stream (the second, low-resolution
stream when ``stream_path`` is set, otherwise only the key frames of the main stream), shrinks
each analysed frame to 160x120 grey levels and hands it to :class:`MotionAnalyzer`, which counts
how many points changed by more than ``pixel_threshold`` since the previous frame. Motion =
``changed_percent`` of the picture or more, in ``min_frames`` frames in a row (filters single-frame
noise). Detection is Sentinel's own, so it works the same with any camera and is tested here with
the simulated camera; it is not the camera's built-in motion detection.

Fail safe. The detector is working only while pictures arrive in a steady run that can confirm motion
(``STEADY_MIN_S``; a picture now and then is not enough). When they have not for ``unhealthy_after_s``
(camera second stream unreachable or dropping again and again, FFmpeg failing),
:meth:`MotionDetector.recording_wanted` says "record": a broken detector never stops recording. The status
shows W-001 and the recording log gets ``motion_detector_down`` / ``motion_detector_up``, in a motion period or
not (without the detector, motion is not marked either). What is not known is recorded too (0.3.31): the
detector's first seconds, and ``keep_recording_s`` after detection started or came back.

No-motion fail safe (``no_motion_days``, off by default; 0.3.21). A detector that still gets pictures
but no longer notices movement (camera moved or covered, a frozen second stream, settings too coarse)
looks healthy and would record nothing. :class:`QuietWatch` adds up how long the detector has watched,
on days that count, without seeing any motion; at ``no_motion_days`` the recorder records all the
time (W-003) until motion is seen again. Not counted: days of the week outside
``no_motion_count_days``, schedule pauses, and the schedule's particular dates (days off, holidays).

Lighting (``light_aware``, off by default; 0.3.22). A change of at least ``light_change_percent`` of the
picture at once is the room light being switched (or the camera changing to night vision): someone is
there, so it is motion **at once**, not after ``min_frames`` (a clean switch is one changed frame). An even
brightening or darkening of a smaller part (daylight through a window, the camera adjusting its exposure)
is cancelled out before the frames are compared (:meth:`MotionAnalyzer.even_change_removed`). Whether or
not it is on, a change of the whole picture never sets the no-motion count back: only movement in part of
the picture shows that the detector still notices movement (``scene_motion_count``).

Honest limits (also in docs/branches/motion-recording.md): recording starts a few seconds after
motion begins (detection, then connecting to the main stream and waiting for its next key frame);
nothing before the trigger is kept. On main-stream key frames FFmpeg hands each picture over only when the
next key frame arrives, so motion is confirmed two to three key-frame intervals after it begins (measured
2026-12-07; no FFmpeg option was found that removes this): use the second stream where the camera has one. Slow movement, small objects far away, darkness and the
camera's day/night switch can be missed or cause false triggers; tune on site with
``Sentinel.exe motion-test`` and the bench test (docs/09).
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .schedule import DAY_GROUPS, DAY_NAMES

log = logging.getLogger(__name__)

WIDTH, HEIGHT = 160, 120
FRAME_BYTES = WIDTH * HEIGHT
MAX_PERIOD_S = 300.0          # a longer stretch of motion is logged in parts (none is lost in a crash)
DAY_S = 86400.0
MAX_NO_MOTION_DAYS = 60.0
QUIET_STATE = "motion_quiet.json"     # in the data folder: QuietWatch's count, kept across restarts
QUIET_MAX_STEP_S = 120.0      # a longer gap between two looks (computer asleep, recorder stuck) is not watching
QUIET_SAVE_EVERY_S = 60.0
# After a change of the whole picture, the camera adjusts its exposure for a moment: the pictures of that
# time still belong to the light change (they do not show that the detector notices movement).
LIGHT_SETTLE_S = 3.0
GAIN_LIMITS = (0.25, 4.0)     # brightness ratios outside this are not "the same picture, brighter"
# The detector is working only while pictures arrive in a steady run (0.3.31): at least min_frames + 1 of them
# from one FFmpeg (fewer cannot confirm motion), spread over at least STEADY_MIN_S, with no silence longer than
# STEADY_GAP_MAX_S (or unhealthy_after_s, if that is shorter) between two of them. STEADY_GAP_MAX_S is below the
# 10 s after which FFmpeg gives up on a silent stream (detector_argv): the pictures it hands over as it ends are
# then never taken for a stream that works again.
STEADY_MIN_S = 1.0
STEADY_GAP_MAX_S = 8.0


class MotionConfigError(ValueError):
    pass


@dataclass(frozen=True)
class MotionConfig:
    stream_path: str = ""
    keep_recording_s: float = 120.0
    changed_percent: float = 1.0
    pixel_threshold: int = 25
    min_frames: int = 2
    analysis_fps: float = 4.0
    unhealthy_after_s: float = 15.0
    markers: bool = False              # log motion periods for reviewers (deployed configurations: true)
    marker_merge_s: float = 10.0       # motion less than this far apart is one period
    # No-motion fail safe (QuietWatch). 0 = off. Neither key is written to the settings file while it is
    # off, so versions before 0.3.21 (which refuse a key they do not know) can still read the file.
    no_motion_days: float = 0.0        # record all the time once this many counted days passed without motion
    no_motion_count_days: tuple[str, ...] = ("weekdays",)   # mon..sun, "weekdays", "weekend", "daily"
    # Lighting (0.3.22, off by default; not written to the settings file while off). With it on, a change of
    # most of the picture at once (the room light switched) is motion at once, whatever min_frames says, and
    # an even brightening or darkening of a smaller part (daylight, the camera adjusting) is cancelled out.
    light_aware: bool = False
    # A change of at least this share of the picture at once is "the light" (also used, whether or not
    # light_aware is on, to keep such changes from setting the no-motion count back).
    light_change_percent: float = 60.0


def count_day_numbers(value: Any) -> frozenset[int]:
    """``no_motion_count_days`` as weekday numbers (0 = Monday). Written like the schedule's ``days``."""
    items = [value] if isinstance(value, str) else list(value) if isinstance(value, (list, tuple)) else []
    full = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    out: set[int] = set()
    for it in items:
        key = it.strip().lower() if isinstance(it, str) else None
        if key in DAY_GROUPS:
            out.update(DAY_GROUPS[key])
        elif key in DAY_NAMES or key in full:
            out.add(DAY_NAMES.index(key[:3]))
        else:
            raise MotionConfigError(f"[motion] no_motion_count_days: unknown day {it!r} (use mon, tue, wed, thu, "
                                    "fri, sat, sun, weekdays, weekend or daily)")
    if not out:
        raise MotionConfigError('[motion] no_motion_count_days must name at least one day, for example ["weekdays"]')
    return frozenset(out)


def validate(m: MotionConfig) -> None:
    def rng(name: str, lo: float, hi: float) -> None:
        v = getattr(m, name)
        if not lo <= v <= hi:
            raise MotionConfigError(f"[motion] {name} must be between {lo:g} and {hi:g}")

    rng("keep_recording_s", 10, 3600)
    rng("changed_percent", 0.05, 50)
    rng("pixel_threshold", 5, 200)
    rng("min_frames", 1, 20)
    rng("analysis_fps", 0.5, 15)
    rng("unhealthy_after_s", 5, 300)
    rng("marker_merge_s", 1, 300)
    if not 0 <= m.no_motion_days <= MAX_NO_MOTION_DAYS:
        raise MotionConfigError(f"[motion] no_motion_days must be between 0 (off) and {MAX_NO_MOTION_DAYS:g}")
    count_day_numbers(m.no_motion_count_days)
    rng("light_change_percent", 20, 100)
    if m.light_change_percent <= m.changed_percent:
        raise MotionConfigError("[motion] light_change_percent must be larger than changed_percent")
    p = m.stream_path
    if p and (any(c.isspace() for c in p) or "@" in p or "://" in p):
        raise MotionConfigError("[motion] stream_path must be only the path of the camera's second stream "
                                "(no spaces, '@' or '://')")


_HOST_PORT = re.compile(r"[A-Za-z0-9.\-]+:\d{2,5}")          # camera.local:8554, 192.168.0.10:554
_IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")


def stream_path_only(text: str) -> str:
    """The path of the camera's second stream out of what someone typed. A whole address is reduced to its
    path: ``rtsp://192.168.0.10:554/stream2`` and ``192.168.0.10:554/stream2`` both give ``stream2``.

    Field report 2026-11-18: the address was typed into "Second stream path" and accepted, and the detector
    then asked the camera for ``/192.168.0.10:554/stream2``. An account in a pasted address is dropped, never
    kept (credentials live in the credentials file only)."""
    t = text.strip()
    if "://" in t:
        parts = urlsplit(t)
        t = parts.path + (f"?{parts.query}" if parts.query else "")
    t = t.lstrip("/")
    first, sep, rest = t.partition("/")
    host = first.rpartition("@")[2]
    if sep and ("@" in first or _HOST_PORT.fullmatch(host) or _IPV4.fullmatch(host)):
        t = rest
    return t.lstrip("/")


def detection_url(camera_url: str, stream_path: str) -> str:
    """The camera URL with its path replaced by ``stream_path`` ("" = the main stream itself). A ``stream_path``
    saved as a whole address (see :func:`stream_path_only`) is read as its path."""
    stream_path = stream_path_only(stream_path)
    if not stream_path:
        return camera_url
    parts = urlsplit(camera_url)
    path, _, query = stream_path.partition("?")
    return urlunsplit((parts.scheme, parts.netloc, "/" + path, query, ""))


def detector_argv(ffmpeg: str, url: str, m: MotionConfig, transport: str = "tcp", input_format: str | None = None,
                  io_timeout_s: float = 10.0) -> list[str]:
    scheme = urlsplit(url).scheme
    io_us = str(int(io_timeout_s * 1_000_000))
    argv = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "error", "-nostdin"]
    if scheme in ("rtsp", "rtsps"):
        argv += ["-rtsp_transport", transport, "-timeout", io_us]
    elif scheme == "tcp":
        argv += ["-rw_timeout", io_us]
    # One decoder thread. FFmpeg otherwise decodes with one thread per processor (up to 16) and hands each
    # picture over only when that many later ones have arrived: measured 2026-12-07 with FFmpeg 9.0.2 on a
    # 20-processor computer, a second stream of 2 pictures a second arrived 7.6 s late, and 0.06 s late with
    # one thread. It also leaves fewer old pictures to be handed over when FFmpeg gives up on a frozen stream.
    argv += ["-threads", "1"]
    if not m.stream_path:
        argv += ["-skip_frame", "nokey"]        # main stream: decode key frames only (cheap)
    if input_format:
        argv += ["-f", input_format]
    argv += ["-i", url, "-map", "0:v:0", "-an", "-dn", "-sn"]
    vf = f"scale={WIDTH}:{HEIGHT},format=gray"
    if m.stream_path:
        vf = f"fps={m.analysis_fps:g}," + vf
    argv += ["-vf", vf]
    if not m.stream_path:
        # Key frames only: never repeat a key frame to fill the frame rate (repeats look like
        # "no change" and would hide motion).
        argv += ["-fps_mode", "passthrough"]
    argv += ["-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    return argv


# ---------------------------------------------------------------------- analysis (pure)
class MotionAnalyzer:
    """Frame differencing on small grey frames. ``feed`` returns True when motion is confirmed."""

    def __init__(self, m: MotionConfig) -> None:
        self.m = m
        self._prev: bytes | None = None
        self._run = 0
        self.last_score = 0.0           # percent of the picture changed in the last frame
        self.duplicate = False          # the last frame was an exact repeat of the one before
        self._repeats = 0
        # Repeats the fps filter can make (second stream only, down to ~0.5 pictures a second); a longer
        # run of identical frames is a picture that really did not change (a frozen stream), scored as
        # such. Main-stream key frames are passed through, never repeated: no allowance there.
        self._max_repeats = max(2, int(2 * float(m.analysis_fps))) if m.stream_path else 0
        # Lighting. ``last_raw``: share changed before any brightness is cancelled out. ``light``: this frame is
        # a change of the whole picture, or follows one within LIGHT_SETTLE_S. ``light_started``: it began here.
        self.last_raw = 0.0
        self.light = False
        self.light_started = False
        self._light_until: float | None = None
        self._clock = 0.0               # when the caller gives no time: counted from the frames
        self._frame_s = 1.0 / float(m.analysis_fps) if m.stream_path else 1.0

    @property
    def run_length(self) -> int:
        """Consecutive frames above the threshold so far (0 = this frame showed no motion)."""
        return self._run

    def score(self, a: bytes, b: bytes) -> float:
        t = self.m.pixel_threshold
        changed = sum(1 for x, y in zip(a, b) if (x - y if x > y else y - x) > t)
        return 100.0 * changed / max(1, len(a))

    def even_change_removed(self, a: bytes, b: bytes) -> float:
        """The share that changed once an even brightening or darkening is cancelled out (``light_aware``).

        ``b`` is compared with ``a`` made as bright as ``b`` is on average. A point counts only if it differs
        both from ``a`` as it was and from the brightened ``a``: cancelling can remove changes, never add one
        (a window that stays white while the room darkens does not become a change). Something that moves
        changes its own points far more than it changes the average, so it stays."""
        mean_a, mean_b = sum(a) / max(1, len(a)), sum(b) / max(1, len(b))
        if mean_a < 2.0 or mean_b < 2.0:
            return self.score(a, b)                      # (almost) black: no brightness to compare
        gain = min(max(mean_b / mean_a, GAIN_LIMITS[0]), GAIN_LIMITS[1])
        if abs(gain - 1.0) < 0.02:
            return self.score(a, b)
        scaled = a.translate(bytes(min(255, int(i * gain + 0.5)) for i in range(256)))
        t = self.m.pixel_threshold
        changed = sum(1 for x, s, y in zip(a, scaled, b)
                      if (x - y if x > y else y - x) > t and (s - y if s > y else y - s) > t)
        return 100.0 * changed / max(1, len(a))

    def feed(self, frame: bytes, now: float | None = None) -> bool:
        """``now``: a clock in seconds (the detector's); without it time is counted from the frames."""
        self._clock = self._clock + self._frame_s if now is None else now
        self.light_started = False
        self.light = self._light_until is not None and self._clock <= self._light_until
        # An exact repeat carries no new picture: FFmpeg's fps filter repeats frames when the second
        # stream is slower than analysis_fps. Scoring it as "no change" reset the count every other
        # frame, so motion was never confirmed (review 2026-11-12). It is skipped instead.
        self.duplicate = False
        if self._prev is not None and frame == self._prev:
            self._repeats += 1
            if self._repeats <= self._max_repeats:
                self.duplicate = True
                return False
            self.last_score, self.last_raw, self._run = 0.0, 0.0, 0
            return False
        self._repeats = 0
        prev, self._prev = self._prev, frame
        if prev is None or len(prev) != len(frame):
            return False
        raw = self.last_raw = self.score(prev, frame)
        whole = raw >= self.m.light_change_percent
        if whole:
            self.light_started = not self.light
            self._light_until = self._clock + LIGHT_SETTLE_S
        self.light = self._light_until is not None and self._clock <= self._light_until
        if self.m.light_aware and whole:
            # The room light was switched (or something else changed the whole picture at once): motion now,
            # not after min_frames. A clean step is one changed frame, and would otherwise be missed.
            self.last_score = raw
            self._run = max(self._run + 1, self.m.min_frames)
            return True
        self.last_score = (self.even_change_removed(prev, frame)
                           if self.m.light_aware and raw >= self.m.changed_percent else raw)
        if self.last_score >= self.m.changed_percent:
            self._run += 1
        else:
            self._run = 0
        return self._run >= self.m.min_frames

    def reset(self) -> None:
        self._prev, self._run, self.duplicate, self._repeats = None, 0, False, 0
        self.light = self.light_started = False
        self._light_until = None


# ---------------------------------------------------------------------- detector (thread + FFmpeg)
class MotionDetector:
    """Keeps a low-priority FFmpeg reading the camera and tracks the last motion time."""

    def __init__(self, ffmpeg: str, url: str, m: MotionConfig, transport: str = "tcp",
                 input_format: str | None = None, popen_kwargs: dict[str, Any] | None = None,
                 clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 on_motion: Callable[[float, float], None] | None = None,
                 on_period: Callable[[float, float, float], None] | None = None) -> None:
        self.m = m
        self.argv = detector_argv(ffmpeg, url, m, transport, input_format)
        self.popen_kwargs = dict(popen_kwargs or {})
        self.clock, self.mono = clock, mono
        self.on_motion = on_motion
        self.on_period = on_period            # (start_epoch, end_epoch, peak_percent) of a closed motion period
        self._candidate_start: float | None = None
        self._period: list[float] | None = None   # [start, last motion, peak]
        self.analyzer = MotionAnalyzer(m)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self.started_mono: float | None = None
        self.last_frame_mono: float | None = None
        self.last_motion_epoch: float | None = None
        self.last_motion_mono: float | None = None
        self.motion_count = 0
        self.restarts = 0
        self.last_error = ""
        # Set by the recorder while the no-motion fail safe is on (QuietWatch): record without motion.
        self.force_record = False
        # Lighting (0.3.22): changes of the whole picture are counted apart from movement in part of it.
        self.scene_motion_count = 0                     # confirmed motion that was not a light change
        self.last_scene_motion_epoch: float | None = None
        self.light_count = 0                            # changes of the whole picture (each counted once)
        self.last_light_epoch: float | None = None
        self.last_trigger = ""                          # what began the latest motion: "movement" or "light"
        # Working or not (0.3.31; see STEADY_MIN_S). ``last_good_mono``: the last picture of a steady run long
        # enough to confirm motion. ``watching_since_mono``: when such a run last began after a time without one
        # (the start, or an outage): what happened before it is not known (see recording_wanted).
        self._steady = 0
        self._steady_from = 0.0
        self._steady_need = int(m.min_frames) + 1
        self._steady_gap_s = min(float(m.unhealthy_after_s), STEADY_GAP_MAX_S)
        self.last_good_mono: float | None = None
        self.watching_since_mono: float | None = None

    # -------------------------------------------------------------- state (thread-safe)
    def healthy(self) -> bool:
        """Pictures are arriving in a steady run that can confirm motion (0.3.31). Before, any one picture in
        the last unhealthy_after_s was enough: a stream that kept dropping after a picture or two looked
        healthy and could never confirm motion, and the pictures FFmpeg hands over as it gives up on a frozen
        stream counted as new ones (review 2026-12-07)."""
        with self._lock:
            return self.last_good_mono is not None and self.mono() - self.last_good_mono <= self.m.unhealthy_after_s

    def warming_up(self) -> bool:
        """Just started, no steady run of pictures yet, still within the allowance: not yet a fault (no alert).
        The allowance is twice unhealthy_after_s: on main-stream key frames the first run takes three key
        frames. It decides only what is reported; a detector that is starting is recorded for all the same."""
        with self._lock:
            return (self.started_mono is not None and self.last_good_mono is None
                    and self.mono() - self.started_mono <= 2 * self.m.unhealthy_after_s)

    def seconds_since_motion(self) -> float | None:
        with self._lock:
            return None if self.last_motion_mono is None else self.mono() - self.last_motion_mono

    def watching_began_recently(self) -> bool:
        """Detection started, or came back after an outage, less than keep_recording_s ago."""
        with self._lock:
            since = self.watching_since_mono
            return since is not None and self.mono() - since <= self.m.keep_recording_s

    def recording_wanted(self) -> bool:
        """Record now? Yes within keep_recording_s of the last motion; whenever the detector is not working,
        which includes its first seconds (fail safe); when it has seen no motion for too long
        (``force_record``, QuietWatch); and for keep_recording_s after detection started or came back.

        The last of these is new in 0.3.31. What moved while nothing was watching is not known, so that time
        is treated like a motion. Before, a detector that had just started answered "no": a recorder
        restarted in a motion period (a settings save, an update, a restart of the computer) dropped the
        running keep_recording_s and recorded nothing until the next motion was confirmed, and a recording
        made because the detector had no pictures stopped at its first picture (review 2026-12-07)."""
        since = self.seconds_since_motion()
        if since is not None and since <= self.m.keep_recording_s:
            return True
        if self.force_record:
            return True
        return not self.healthy() or self.watching_began_recently()

    def snapshot(self) -> dict[str, Any]:
        since = self.seconds_since_motion()
        return {"healthy": self.healthy(), "warming_up": self.warming_up(),
                "watching_began_recently": self.watching_began_recently(),
                "last_motion_epoch": self.last_motion_epoch,
                "seconds_since_motion": None if since is None else round(since, 1),
                "keep_recording_s": self.m.keep_recording_s, "motion_count": self.motion_count,
                "last_score_percent": round(self.analyzer.last_score, 2), "restarts": self.restarts,
                "forced": self.force_record, "trigger": self.last_trigger, "light_count": self.light_count,
                "last_light_epoch": self.last_light_epoch, "scene_motion_count": self.scene_motion_count}

    # -------------------------------------------------------------- lifecycle
    def start(self) -> MotionDetector:
        with self._lock:
            self.started_mono = self.mono()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="motion", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._kill()
        if self._thread is not None:
            self._thread.join(timeout)
        self._close_period()

    # -------------------------------------------------------------- motion periods (reviewer markers)
    def _track(self, now: float, confirmed: bool) -> None:
        score = self.analyzer.last_score
        if self.analyzer.duplicate:
            pass                                     # a repeated frame: the count did not change
        elif self.analyzer.run_length == 1:
            self._candidate_start = now              # first moving frame of a possible period
        elif self.analyzer.run_length == 0:
            self._candidate_start = None
        p = self._period
        if confirmed:
            if p is None:
                self._period = [self._candidate_start or now, now, score]
            else:
                p[1], p[2] = now, max(p[2], score)
                if p[1] - p[0] >= MAX_PERIOD_S:
                    self._close_period()
                    self._period = [now, now, score]
        elif p is not None and now - p[1] > self.m.marker_merge_s:
            self._close_period()

    def _close_period(self) -> None:
        with self._lock:                         # reader thread and stop() may both close it
            p, self._period = self._period, None
        if p is not None and self.on_period is not None:
            try:
                self.on_period(p[0], p[1], p[2])
            except Exception:
                log.exception("motion period could not be logged")

    def _kill(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def _loop(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            got = self._run_ffmpeg()
            if self._stop.is_set():
                break
            self.restarts += 1
            delay = 1.0 if got else min(delay * 2, 30.0)
            log.warning("motion detector stopped (%s); restarting in %.0f s", self.last_error or "end of stream",
                        delay)
            self._stop.wait(delay)

    def _new_ffmpeg(self) -> None:
        """A new FFmpeg begins: nothing to compare its first picture with, and its pictures are a new run
        (a stream that drops after a picture or two, again and again, never becomes a working detector)."""
        self.analyzer.reset()
        with self._lock:
            self._steady = 0

    def _on_frame(self, frame: bytes) -> None:
        """One analysed picture: motion or not, and whether it is a change of the whole picture."""
        now_mono, now = self.mono(), self.clock()
        with self._lock:
            last = self.last_frame_mono
            if self._steady == 0 or last is None or now_mono - last > self._steady_gap_s:
                self._steady, self._steady_from = 1, now_mono          # a new run of pictures begins here
            else:
                self._steady += 1
            self.last_frame_mono = now_mono
            if self._steady >= self._steady_need and now_mono - self._steady_from >= STEADY_MIN_S:
                good = self.last_good_mono
                if good is None or now_mono - good > self.m.unhealthy_after_s:
                    self.watching_since_mono = now_mono                # detection starts, or is back
                self.last_good_mono = now_mono
        confirmed = self.analyzer.feed(frame, now_mono)
        self._track(now, confirmed)
        if self.analyzer.light_started:
            with self._lock:
                self.light_count += 1
                self.last_light_epoch = now
        if confirmed:
            light = self.analyzer.light
            with self._lock:
                first = self.last_motion_mono is None or now_mono - self.last_motion_mono > self.m.keep_recording_s
                self.last_motion_mono, self.last_motion_epoch = now_mono, now
                self.motion_count += 1
                if first:
                    self.last_trigger = "light" if light else "movement"
                if not light:
                    # Movement in part of the picture: what the no-motion fail safe counts as proof that
                    # the detector still notices movement. A light change is not.
                    self.scene_motion_count += 1
                    self.last_scene_motion_epoch = now
            if first and self.on_motion is not None:
                try:
                    self.on_motion(now, self.analyzer.last_score)
                except Exception:
                    log.exception("motion callback failed")

    def _run_ffmpeg(self) -> bool:
        """One FFmpeg lifetime. True if any frame arrived."""
        self._new_ffmpeg()
        got = False
        kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                              **self.popen_kwargs}
        if sys.platform == "win32":
            kw["creationflags"] = kw.get("creationflags", 0) | 0x08000000      # CREATE_NO_WINDOW
        try:
            self._proc = proc = subprocess.Popen(self.argv, **kw)
        except OSError as exc:
            self.last_error = f"FFmpeg could not be started: {exc}"
            return False
        # Only the last lines are kept (review 2026-11-10: the whole stderr of a days-long FFmpeg
        # was held in memory).
        err: deque[bytes] = deque(maxlen=40)

        def read_err() -> None:
            for line in iter(proc.stderr.readline, b"") if proc.stderr else ():
                err.append(line)

        t = threading.Thread(target=read_err, name="motion-stderr", daemon=True)
        t.start()
        # An FFmpeg that stays connected but delivers no frames is restarted (review 2026-11-10:
        # it blocked the reader for good, so motion stayed broken until the service restarted).
        started = self.mono()
        stall_s = max(30.0, 2 * self.m.unhealthy_after_s)
        stalled: list[bool] = []

        def watchdog() -> None:
            while proc.poll() is None and not self._stop.is_set():
                with self._lock:
                    last = self.last_frame_mono
                if self.mono() - max(started, last or started) > stall_s:
                    stalled.append(True)
                    log.warning("motion detector: no pictures for %.0f s; restarting it", stall_s)
                    self._kill()
                    return
                self._stop.wait(1.0)

        threading.Thread(target=watchdog, name="motion-watchdog", daemon=True).start()
        try:
            assert proc.stdout is not None
            while not self._stop.is_set():
                frame = _read_exact(proc.stdout, FRAME_BYTES)
                if frame is None:
                    break
                got = True
                self._on_frame(frame)
        finally:
            self._close_period()                     # stream ended: the period ends at its last motion
            self._kill()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
            t.join(2)
            from .credentials import redact

            tail = b"".join(err).decode("utf-8", "replace").strip().splitlines()
            self.last_error = (f"no pictures for {stall_s:.0f} s" if stalled else
                               redact(tail[-1].strip()) if tail else f"exit code {proc.returncode}")
        return got


def _read_exact(stream: Any, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


# ---------------------------------------------------------------------- no-motion fail safe
def counts_now(schedule: Any, days: frozenset[int], epoch: float) -> bool:
    """Does this moment count towards the no-motion fail safe? Not on a day of the week outside ``days``, not
    while the schedule pauses, and not inside one of the schedule's particular dates (days off, holidays:
    nobody is expected to move then). ``schedule`` is a :class:`sentinel.schedule.RecordingSchedule`."""
    state = schedule.state_at(epoch)
    if state.mode == "pause" or state.source == "dates":
        return False
    return datetime.fromtimestamp(epoch, schedule.tz).weekday() in days


def quiet_duration(seconds: float) -> str:
    """'2 days 3 h', '5 h', '40 min' (status wording)."""
    s = max(0, int(seconds))
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    if d:
        return f"{d} day{'s' if d != 1 else ''}" + (f" {h} h" if h else "")
    return f"{h} h" + (f" {m} min" if m and h < 10 else "") if h else f"{m} min"


def quiet_text(snap: dict[str, Any]) -> str:
    """One status line for the no-motion fail safe (window and ``Sentinel.exe status``)."""
    limit = quiet_duration(float(snap.get("limit_s") or 0))
    quiet = quiet_duration(float(snap.get("quiet_s") or 0))
    if snap.get("active"):
        return (f"ON: no motion seen in {quiet} of watching, so recording all the time until motion is seen "
                "again (W-003)")
    tail = "" if snap.get("counting") else "; not counting now (day off, pause, or a day that does not count)"
    return f"no motion for {quiet} of the {limit} allowed{tail}"


class QuietWatch:
    """No-motion fail safe: how long the detector has watched, in time that counts, without seeing motion.

    ``update`` is called from the recording loop every moment or so. It adds the time since the last call
    when the detector is getting pictures (``watching``) and the moment counts (:func:`counts_now`); any
    motion the detector confirmed since the last call sets the count back to zero. At ``no_motion_days`` the
    fail safe switches on (``active``); the next motion switches it off. A blind detector never sees motion,
    so it stays on until someone puts the camera or the settings right.

    The count is kept in a small file in the data folder, so restarting the recorder (an update, a reboot)
    does not start it again from zero. Time when the recorder was not running is never counted.
    What it cannot tell: a detector that still fires on something that is not the scene (the camera's
    day/night switch) looks like one that works."""

    def __init__(self, m: MotionConfig, state_path: Path | None = None) -> None:
        self.limit_s = float(m.no_motion_days) * DAY_S
        self.days = count_day_numbers(m.no_motion_count_days)
        self.state_path = Path(state_path) if state_path is not None else None
        self.quiet_s = 0.0
        self.active = False
        self.active_since_epoch: float | None = None
        self.last_motion_epoch: float | None = None
        self.counting = False                  # the last look was added to the count
        self._last_mono: float | None = None
        self._seen = 0                         # the detector's motion_count at the last look
        self._saved_mono: float | None = None
        self._dirty = False
        self._load()

    # -------------------------------------------------------------- the look
    def update(self, mono: float, wall: float, *, watching: bool, counts: bool, motion_count: int,
               last_motion_epoch: float | None = None) -> str | None:
        """Returns "started" when the fail safe switches on, "ended" when motion switches it off."""
        dt = 0.0 if self._last_mono is None else max(0.0, min(mono - self._last_mono, QUIET_MAX_STEP_S))
        self._last_mono = mono
        change = None
        if motion_count != self._seen:
            self._seen = motion_count
            self.last_motion_epoch = last_motion_epoch if last_motion_epoch is not None else wall
            self._dirty = self._dirty or self.quiet_s > 0 or self.active
            self.quiet_s, self.counting = 0.0, False
            if self.active:
                self.active, self.active_since_epoch, change = False, None, "ended"
        else:
            self.counting = bool(watching and counts)
            if self.counting and dt > 0:
                self.quiet_s += dt
                self._dirty = True
            if not self.active and self.limit_s > 0 and self.quiet_s >= self.limit_s:
                self.active, self.active_since_epoch, change = True, wall, "started"
        if change is not None or (self._dirty and (self._saved_mono is None
                                                   or mono - self._saved_mono >= QUIET_SAVE_EVERY_S)):
            self._saved_mono = mono
            self.save(wall)
        return change

    def snapshot(self) -> dict[str, Any]:
        from .clock import iso_utc

        snap: dict[str, Any] = {
            "limit_s": self.limit_s, "quiet_s": round(self.quiet_s, 1), "active": self.active,
            "counting": self.counting, "count_days": [DAY_NAMES[d] for d in sorted(self.days)],
            "active_since_utc": iso_utc(self.active_since_epoch) if self.active_since_epoch else None,
            "last_motion_utc": iso_utc(self.last_motion_epoch) if self.last_motion_epoch else None}
        snap["text"] = quiet_text(snap)
        return snap

    # -------------------------------------------------------------- kept across restarts
    def save(self, wall: float) -> None:
        if self.state_path is None:
            return
        doc = {"format": "sentinel-motion-quiet", "version": 1, "quiet_s": round(self.quiet_s, 1),
               "active": self.active, "active_since_epoch": self.active_since_epoch,
               "last_motion_epoch": self.last_motion_epoch, "saved_epoch": wall}
        try:
            tmp = self.state_path.with_name(self.state_path.name + ".partial")
            tmp.write_text(json.dumps(doc), "utf-8")
            os.replace(tmp, self.state_path)
            self._dirty = False
        except OSError as exc:
            log.warning("the no-motion count could not be saved (%s); it is tried again", type(exc).__name__)

    def _load(self) -> None:
        if self.state_path is None:
            return
        try:
            doc = json.loads(self.state_path.read_text("utf-8"))
            if not isinstance(doc, dict) or doc.get("format") != "sentinel-motion-quiet":
                raise ValueError("not a no-motion count")
            quiet = float(doc.get("quiet_s") or 0.0)
            if not 0 <= quiet < 10 * 365 * DAY_S:
                raise ValueError("count out of range")
            self.quiet_s = quiet
            since, last = doc.get("active_since_epoch"), doc.get("last_motion_epoch")
            # Still on only if it would be on with today's setting (the limit may have been raised).
            self.active = bool(doc.get("active")) and self.limit_s > 0 and quiet >= self.limit_s
            self.active_since_epoch = float(since) if self.active and isinstance(since, (int, float)) else None
            self.last_motion_epoch = float(last) if isinstance(last, (int, float)) else None
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as exc:
            # A count that cannot be read starts again from zero: it delays the fail safe, never recording.
            log.warning("the saved no-motion count could not be read (%s); counting from zero", exc)

    @staticmethod
    def forget(state_path: Path) -> None:
        """The fail safe is switched off: a count left from earlier must not be used when it is switched on
        again later."""
        try:
            Path(state_path).unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------- technician tuning
def run_motion_test(cfg: Any, seconds: float = 60.0, out: Callable[[str], None] = print,
                    sleep: Callable[[float], None] = time.sleep) -> int:
    """``Sentinel.exe motion-test``: watch the camera with the configured settings and print, once a
    second, how much of the picture changed and whether that counts as motion. Walk through the
    scene while it runs; adjust [motion] changed_percent / pixel_threshold until walking through
    is always MOTION and an empty scene never is. Records nothing."""
    from .credentials import CredentialError, load_credentials, url_with_credentials

    if cfg.camera.pending:
        out("No camera has been added yet (run 'Sentinel set-camera' first).")
        return 2
    creds = None
    if cfg.camera.credentials_file:
        try:
            creds = load_credentials(cfg.camera.credentials_file)
        except CredentialError as exc:
            out(f"The camera credentials cannot be read: {exc}")
            return 2
    m = cfg.motion
    url = detection_url(url_with_credentials(cfg.camera.url, creds), m.stream_path)
    det = MotionDetector(cfg.tools.ffmpeg, url, m, cfg.camera.transport, cfg.camera.input_format).start()
    out(f"Watching {'the second stream ' + m.stream_path if m.stream_path else 'key frames of the main stream'} "
        f"for {seconds:.0f} s. Motion = at least {m.changed_percent:g} % of the picture changed by more than "
        f"{m.pixel_threshold} levels, in {m.min_frames} analysed frame(s) in a row. Walk through the scene now.")
    if m.light_aware:
        out(f"Lighting is on: a change of at least {m.light_change_percent:g} % of the picture at once is the light "
            "being switched and counts as motion at once (shown as LIGHT); an even change of brightness is "
            "cancelled out. Switch the room light off and on to try it.")
    else:
        out(f"A change of at least {m.light_change_percent:g} % of the picture at once is shown as LIGHT. It is "
            "motion only if MOTION is shown as well (Settings > Motion > Lighting makes it motion at once).")
    shown_motion = shown_light = 0
    try:
        for i in range(int(seconds)):
            sleep(1.0)
            snap = det.snapshot()
            if not snap["healthy"]:
                state = "connecting..." if snap["warming_up"] else f"NO PICTURES ({det.last_error or 'no answer'})"
                out(f"{i + 1:4d}s  {state}")
                continue
            moving = det.motion_count > shown_motion
            light = det.light_count > shown_light
            shown_motion, shown_light = det.motion_count, det.light_count
            bar = "#" * min(40, int(snap["last_score_percent"] / max(m.changed_percent, 0.01) * 10))
            out(f"{i + 1:4d}s  changed {snap['last_score_percent']:6.2f} %  {'MOTION' if moving else '      '}  "
                f"{'LIGHT  ' if light else ''}{bar}")
    finally:
        det.stop()
    out(f"Done: motion seen {det.motion_count} time(s), of which movement in part of the picture "
        f"{det.scene_motion_count}; the whole picture changed {det.light_count} time(s). "
        "(Ten '#' = exactly the motion threshold.)")
    return 0 if det.last_frame_mono is not None else 4
