"""Operator view model: turns measured state into the words and tones the GUI shows.

Qt-free so every mapping is unit-testable. Inputs are only:
* the status document returned by :func:`sentinel.status.read_status` (plus its problem string),
* a :class:`~sentinel.gui.ledger_view.LedgerSnapshot` read through a read-only connection.

Rules (requirements U1, U7):
* the alert text shown is exactly ``alert.message`` from the recorder; it is never rewritten;
* a missing, unreadable or stale status is alert X-001, shown as a critical banner;
* nothing derived here contains paths, commands, network addresses or codec terms. Text that
  could contain them (``problem`` strings, ``detail`` dictionaries, end reasons) is never shown
  to operators; it is available on the administrator page only.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..alerts import CATALOG, Severity, make_alert
from ..clock import parse_iso_utc
from ..models import CameraLink, OverallStatus
from ..status import read_status
from . import textfmt as tf


class Tone(StrEnum):
    OK = "ok"
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"
    NEUTRAL = "neutral"


class ReadKind(StrEnum):
    OK = "ok"
    MISSING = "missing"          # no status file at all
    UNREADABLE = "unreadable"    # file exists but could not be parsed (after retries)
    STALE = "stale"              # heartbeat too old
    STOPPED = "stopped"          # the recorder shut down in an orderly way; this is the last thing it wrote


@dataclass(frozen=True)
class StatusRead:
    doc: dict[str, Any] | None
    problem: str | None          # raw text from read_status; ADMINISTRATOR ONLY (may contain paths)
    kind: ReadKind
    age_s: float | None          # heartbeat age when a document was read (negative: heartbeat in the future)
    frozen_s: float | None = None  # set when the heartbeat stopped changing (monotonic clock)


def recorder_stopped(read: StatusRead | None) -> bool:
    """The recorder was shut down in an orderly way and has not started again.

    The recorder writes ``overall = STOPPED`` as its very last document, and only when it ends without an
    error (``RecorderService.run``: a crash is "reported as an error, never as a clean stop"). That document
    then stays as it is until a recorder starts and replaces it. So it is a known state, however old the
    document gets, and not a recorder that stopped answering (field report 2026-11-19: fifteen seconds after
    Stop recorder the window changed from "Not recording" to "System error")."""
    return (read is not None and read.doc is not None and read.kind in (ReadKind.OK, ReadKind.STOPPED)
            and read.doc.get("overall") == str(OverallStatus.STOPPED))


def stopped_at(doc: dict[str, Any] | None) -> float | None:
    """When the recorder wrote its last document (epoch seconds), or None when the document does not say."""
    at = _epoch((doc or {}).get("generated_utc"))
    if at is not None:
        return at
    try:
        return float((doc or {}).get("heartbeat_epoch"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def read_status_robust(path: Path, max_age_s: float = 15.0, attempts: int = 5,
                       retry_sleep_s: float = 0.02) -> StatusRead:
    """Read status.json via :func:`read_status`, tolerating the file being replaced mid-read.

    The recorder replaces the file atomically, but on Windows a read can still fail transiently
    (sharing violation) while ``os.replace`` runs. A failed read is retried a few times before it
    is reported as X-001, so a single unlucky refresh does not flash a false alarm.

    ``read_status`` only flags a heartbeat that is too OLD. After the wall clock is set backwards a
    dead recorder's heartbeat lies in the future (negative age) and would look fresh forever, so
    here ``|age| > max_age_s`` is stale too. (A live recorder rewrites its heartbeat every ~2 s,
    so after such a clock change this can show X-001 for at most one refresh.) A heartbeat that
    stops changing is caught independently of any wall clock by :class:`HeartbeatWatch`, which the
    window applies to every read.

    A document whose parts have the wrong type (a list where an object belongs) is UNREADABLE, never shown
    (review 2026-12-10: every refresh raised, and the window kept its last "Recording normally" in green).

    A document that says the recorder shut down in an orderly way is never stale: see
    :func:`recorder_stopped`. It is returned as :attr:`ReadKind.STOPPED` whatever its age.
    """
    doc: dict[str, Any] | None = None
    problem: str | None = None
    for i in range(max(1, attempts)):
        try:
            doc, problem = read_status(path, max_age_s=max_age_s)
        except (TypeError, ValueError, AttributeError) as exc:   # valid JSON, malformed document
            doc, problem = None, f"status document malformed: {exc}"
        if doc is not None or not path.exists():
            break
        if i + 1 < attempts:
            time.sleep(retry_sleep_s * (i + 1))
    if doc is not None and (bad := shape_problem(doc)):
        doc, problem = None, f"status document malformed: {bad}"
    if doc is None:
        return StatusRead(None, problem, ReadKind.MISSING if not path.exists() else ReadKind.UNREADABLE, None)
    try:
        age = time.time() - float(doc.get("heartbeat_epoch", 0))
    except (TypeError, ValueError):
        age = None
    if doc.get("overall") == str(OverallStatus.STOPPED):
        return StatusRead(doc, None, ReadKind.STOPPED, age)
    if problem:
        return StatusRead(doc, problem, ReadKind.STALE, age)
    if age is None:
        return StatusRead(doc, "heartbeat missing or not a number", ReadKind.STALE, None)
    if age > max_age_s and doc.get("terminal") and doc.get("alert"):
        # Review 2026-11-12: a recorder that stopped for good (e.g. C-001, settings error) leaves this last
        # document on purpose; show its own error, not X-001 "not responding" (docs/05 row 33).
        return StatusRead(doc, None, ReadKind.OK, age)
    if abs(age) > max_age_s:
        return StatusRead(doc, f"heartbeat is {-age:.0f} s in the future (wall clock changed?)", ReadKind.STALE, age)
    return StatusRead(doc, None, ReadKind.OK, age)


_OBJECTS = ("alert", "storage", "archive", "recording", "last_segment", "service", "schedule", "motion", "retention")


def shape_problem(doc: Any) -> str | None:
    """Why the status document cannot be shown as it is ("" or None: it can). Only the types the window relies on
    are checked; the values are the recorder's."""
    if not isinstance(doc, dict):
        return "not an object"
    if not isinstance(doc.get("overall"), str):
        return "overall is not text"
    alerts = doc.get("alerts")
    if alerts is not None and (not isinstance(alerts, list) or not all(isinstance(a, dict) for a in alerts)):
        return "alerts is not a list of objects"
    for key in _OBJECTS:
        if doc.get(key) is not None and not isinstance(doc.get(key), dict):
            return f"{key} is not an object"
    return None


class HeartbeatWatch:
    """Detects a heartbeat that has stopped CHANGING, measured on the GUI's own monotonic clock.

    Robust to any wall-clock change on either side: it never compares the heartbeat with the
    current time, only notices that the value has not moved for longer than ``limit_s``.
    """

    def __init__(self, limit_s: float, mono: Callable[[], float] = time.monotonic) -> None:
        self.limit_s = limit_s
        self.mono = mono
        self._value: Any = object()
        self._changed_at: float | None = None

    def observe(self, read: StatusRead) -> StatusRead:
        if read.doc is None or (read.doc.get("terminal") and read.doc.get("alert")):
            return read          # a recorder that stopped for good leaves its last document on purpose
        now = self.mono()
        value = read.doc.get("heartbeat_epoch")
        if value != self._value or self._changed_at is None:
            self._value, self._changed_at = value, now
            return read
        frozen = now - self._changed_at
        if frozen > self.limit_s and read.kind is ReadKind.OK:
            return replace(read, kind=ReadKind.STALE, frozen_s=frozen,
                           problem=f"heartbeat unchanged for {frozen:.0f} s (monotonic)")
        return read


# --------------------------------------------------------------------------- view dataclasses
@dataclass(frozen=True)
class AlertView:
    code: str
    message: str                 # exactly alert.message
    severity: int
    tone: Tone
    label: str                   # words that accompany the icon, e.g. "Recording stopped"
    recording_stopped: bool
    offer_report: bool           # show "Save diagnostic report"
    title: str = ""              # the catalogue headline, e.g. "Camera connection lost"

    @property
    def code_text(self) -> str:
        return f"Error {self.code}"


@dataclass(frozen=True)
class TileView:
    title: str
    value: str
    tone: Tone
    detail: str = ""
    detail2: str = ""


@dataclass(frozen=True)
class DashboardView:
    headline: str
    supporting: str
    tone: Tone
    banner: AlertView | None             # full-width high-contrast banner
    banner_takes_over: bool              # critical: the banner replaces the status area
    notice: AlertView | None             # below-banner alert (severity NOTICE), shown in the status area
    other_alerts: tuple[AlertView, ...]
    test_camera: AlertView | None        # Z-001 anywhere in the alert list
    stale: bool
    camera: TileView
    storage: TileView
    drive: TileView
    updated: str
    live: bool                           # fresh status that says footage is being recorded now
    raw_overall: str | None = None
    detail: str = ""                     # measured context, e.g. "No recording since 22:56 (03:56 UTC) — 7 min."
    stopped: bool = False                # the recorder was shut down in an orderly way (recorder_stopped)


# --------------------------------------------------------------------------- mappings
HEADLINES: dict[str, tuple[str, Tone]] = {
    str(OverallStatus.RECORDING): ("Recording normally", Tone.OK),
    str(OverallStatus.STARTING): ("Starting recording", Tone.INFO),
    str(OverallStatus.INTERRUPTED): ("Recording interrupted", Tone.WARNING),
    str(OverallStatus.STORAGE_WARNING): ("Storage warning", Tone.WARNING),
    str(OverallStatus.STORAGE_FULL): ("Recording stopped", Tone.CRITICAL),
    str(OverallStatus.ERROR): ("System error", Tone.CRITICAL),
    str(OverallStatus.STOPPED): ("Not recording", Tone.CRITICAL),
    str(OverallStatus.PAUSED): ("Paused by schedule", Tone.INFO),
    # Not recording, so never green; but planned, so not an alarm either.
    str(OverallStatus.CAMERA_NOT_SET_UP): ("Not recording: camera not added yet", Tone.WARNING),
    str(OverallStatus.WATCHING): ("Watching for motion", Tone.INFO),
}
UNKNOWN_HEADLINE = ("System error", Tone.CRITICAL)
RECORDING_STATES = {str(OverallStatus.RECORDING), str(OverallStatus.STORAGE_WARNING)}
# The notice that explains each planned not-recording state.
STATE_ALERTS = {str(OverallStatus.PAUSED): "P-001", str(OverallStatus.CAMERA_NOT_SET_UP): "P-002",
                str(OverallStatus.WATCHING): "P-003"}


def severity_tone(severity: int) -> Tone:
    if severity >= Severity.CRITICAL:
        return Tone.CRITICAL
    if severity >= Severity.WARNING:
        return Tone.WARNING
    return Tone.INFO


def alert_label(code: str, severity: int, recording_stopped: bool) -> str:
    if code == "Z-001":
        return "Test system — not evidence"
    if severity >= Severity.CRITICAL:
        return "Recording stopped" if recording_stopped else "Action required"
    if severity >= Severity.WARNING:
        return "Attention needed"
    return "Recovering automatically" if recording_stopped else "Notice"


def alert_view(a: dict[str, Any]) -> AlertView | None:
    code, message = a.get("code"), a.get("message")
    if not isinstance(code, str) or not isinstance(message, str):
        return None
    try:
        sev = int(a.get("severity", 0))
    except (TypeError, ValueError):
        sev = 0
    stopped = bool(a.get("recording_stopped"))
    d = CATALOG.get(code)
    return AlertView(code=code, message=message, severity=sev, tone=severity_tone(sev),
                     label=alert_label(code, sev, stopped), recording_stopped=stopped,
                     offer_report=sev >= Severity.WARNING and code != "Z-001",
                     title=d.headline if d else alert_label(code, sev, stopped))


def x001_view() -> AlertView:
    a = make_alert("X-001", Severity.CRITICAL)
    return AlertView(code=a.code, message=a.message, severity=a.severity, tone=Tone.CRITICAL,
                     label="Recorder not responding", recording_stopped=False, offer_report=True,
                     title=CATALOG["X-001"].headline)


def z001_view() -> AlertView:
    """The test-camera marker, exactly as the recorder words it (same catalogue, same severity)."""
    v = alert_view(make_alert("Z-001", Severity.WARNING).to_dict())
    assert v is not None
    return v


def _epoch(iso: Any) -> float | None:
    if not isinstance(iso, str):
        return None
    try:
        return parse_iso_utc(iso)
    except ValueError:
        return None


def _stale_detail(read: StatusRead, tz: ZoneInfo, now: float) -> str:
    if read.kind is ReadKind.MISSING:
        return "No status information has been received from the recording service."
    if read.kind is ReadKind.UNREADABLE:
        return "The recorder's status information could not be read."
    doc = read.doc or {}
    hb = doc.get("heartbeat_epoch")
    try:
        hb_f = float(hb)
    except (TypeError, ValueError):
        return "The recorder has stopped reporting its status."
    if read.frozen_s is not None:
        # measured on this screen's own clock, so it is right even if the computer clock was changed
        return f"The recorder's status has not changed for {tf.duration(read.frozen_s)}."
    if hb_f > now:
        return "The recorder's status shows a time later than this computer's clock, so it cannot be trusted."
    return f"Last status update {tf.duration(now - hb_f)} ago, at {tf.when(hb_f, tz, now)}."


def stopped_words(doc: dict[str, Any] | None, tz: ZoneInfo, now: float) -> str:
    """One sentence for a recorder that was shut down in an orderly way: what happened and when."""
    at = stopped_at(doc)
    when = ""
    if at is not None:
        day = tf.day_prefix(at, tz, now).strip()             # "", "Yesterday" or "3 Nov"
        when = (" yesterday" if day == "Yesterday" else f" on {day}" if day else "") + f" at {tf.hm(at, tz)}"
    return f"The recorder was stopped{when}. Nothing is recorded until it is started again."


def _gap_detail(doc: dict[str, Any], tz: ZoneInfo, now: float) -> str:
    gap_since = _epoch((doc.get("open_gap") or {}).get("since_utc"))
    if not gap_since:
        return ""
    return (f"No recording since {tf.when(gap_since, tz, now)} ({tf.hm_utc(gap_since)}) "
            f"— {tf.duration(now - gap_since)} so far.")


def _camera_tile(doc: dict[str, Any] | None, stale: bool, top: AlertView | None, last_saved: float | None,
                 tz: ZoneInfo, now: float) -> TileView:
    if last_saved is None and doc:
        last_saved = _epoch((doc.get("last_segment") or {}).get("end_utc"))
    saved = (f"Last recording saved {tf.when(last_saved, tz, now, seconds=True)} "
             f"({tf.hm_utc(last_saved, seconds=True)})") if last_saved else "No recording saved yet"
    if stale or not doc:
        return TileView("Camera", "Unknown", Tone.NEUTRAL,
                        "Not known while the recorder is not responding.", saved)
    link = doc.get("camera_link")
    if link == str(CameraLink.CONNECTED):
        return TileView("Camera", "Connected", Tone.OK, saved)
    if link == str(CameraLink.CONNECTING):
        return TileView("Camera", "Connecting", Tone.INFO, saved)
    overall = doc.get("overall")
    if overall == str(OverallStatus.STOPPED):
        return TileView("Camera", "Not in use", Tone.NEUTRAL, "The recording service is shut down.", saved)
    # When recording is stopped for a reason that is not the camera, "disconnected" would blame the
    # camera without evidence: the recorder simply is not reading from it.
    if overall == str(OverallStatus.STORAGE_FULL):
        return TileView("Camera", "Not in use", Tone.NEUTRAL, "Recording is stopped because storage is full.", saved)
    if overall == str(OverallStatus.PAUSED):
        return TileView("Camera", "Not in use", Tone.NEUTRAL, "Recording is paused by the recording schedule.", saved)
    if overall == str(OverallStatus.WATCHING):
        return TileView("Camera", "Watching", Tone.INFO, "Recording starts when motion is detected.", saved)
    if overall == str(OverallStatus.CAMERA_NOT_SET_UP):
        return TileView("Camera", "Not added yet", Tone.WARNING,
                        "The installing technician has not added the camera yet.", saved)
    if overall == str(OverallStatus.ERROR):
        return TileView("Camera", "Not in use", Tone.NEUTRAL, "Recording is stopped by a system error.", saved)
    tone = Tone.CRITICAL if top and top.severity >= Severity.CRITICAL else Tone.WARNING
    return TileView("Camera", "Disconnected", tone, saved)


def _storage_tile(doc: dict[str, Any] | None, stale: bool) -> TileView:
    st = (doc or {}).get("storage") or {}
    free = st.get("free_bytes")
    level = st.get("level")
    tone = {"ok": Tone.OK, "warning": Tone.WARNING, "critical": Tone.CRITICAL}.get(level, Tone.NEUTRAL)
    if not isinstance(free, (int, float)):
        return TileView("Recording storage", "Not measured yet", Tone.NEUTRAL,
                        "Free space has not been reported." if not stale else
                        "Not known while the recorder is not responding.")
    value = f"{tf.size(free)} free"
    secs = st.get("seconds_until_attention")
    if level == "critical":
        detail = "Full — no space left for new recordings."
    elif isinstance(secs, (int, float)):
        detail = f"Space for {tf.approx_remaining(secs)} of recording."
        if isinstance(st.get("reclaimable_bytes"), (int, float)) and st["reclaimable_bytes"] > 0:
            # 0.3.26: the recorder counts what it may still remove; the free space alone would not explain it.
            detail = detail[:-1] + ", counting archived recordings that are deleted as space is needed."
    elif (doc or {}).get("overall") not in RECORDING_STATES:
        detail = "Recording time left is measured once recording starts."
    else:
        detail = "Recording time left is still being measured."
    if stale:
        return TileView("Recording storage", value, Tone.NEUTRAL, "Last known value. " + detail)
    return TileView("Recording storage", value, tone, detail)


def drive_tile(export_available: bool) -> TileView:
    if not export_available:
        return TileView("Review drive", "Not available", Tone.NEUTRAL,
                        "The review-drive feature is not installed in this version.")
    # Installed but not connected to this screen (the GUI<->export interface is not defined yet).
    return TileView("Review drive", "Not available here yet", Tone.NEUTRAL,
                    "Ask technical support to prepare a review drive.")


def build_dashboard(read: StatusRead, *, tz: ZoneInfo, now: float | None = None,
                    last_saved_epoch: float | None = None, recording_since_epoch: float | None = None,
                    export_available: bool = False, config_test_camera: bool = False) -> DashboardView:
    """``config_test_camera``: the configuration says the source is a test camera
    (``development_source = true``, the recorder's own Z-001 condition). Z-001 is then shown even
    when no status can be read, so test footage is never mistaken for evidence."""
    now = time.time() if now is None else now
    doc = read.doc
    stale = read.kind is not ReadKind.OK
    alerts = [v for v in (alert_view(a) for a in ((doc or {}).get("alerts") or [])) if v is not None]
    top = alert_view((doc or {}).get("alert") or {}) if doc else None
    test_cam = next((a for a in alerts if a.code == "Z-001"), None)
    if top is not None and top.code == "Z-001":
        test_cam = top
    if test_cam is None and config_test_camera:
        test_cam = z001_view()

    if recorder_stopped(read):
        # One look from the first second to the hundredth day (field report 2026-11-19). Nothing in the
        # document is measured any more, so its alerts are not shown as current and the tiles say so.
        assert doc is not None
        saved = last_saved_epoch if last_saved_epoch is not None else _epoch((doc.get("last_segment") or {})
                                                                             .get("end_utc"))
        saved_text = (f"Last recording saved {tf.when(saved, tz, now, seconds=True)} "
                      f"({tf.hm_utc(saved, seconds=True)})") if saved else "No recording saved yet"
        at = stopped_at(doc)
        headline, tone = HEADLINES[str(OverallStatus.STOPPED)]   # never green, and never "System error"
        return DashboardView(headline=headline, supporting=stopped_words(doc, tz, now), tone=tone, banner=None,
                             banner_takes_over=False, notice=None, other_alerts=(), test_camera=test_cam,
                             stale=False, stopped=True,
                             camera=TileView("Camera", "Not in use", Tone.NEUTRAL, "The recorder is stopped.",
                                             saved_text),
                             storage=_storage_tile(doc, True), drive=drive_tile(export_available),
                             updated=(f"Recorder stopped {tf.when(at, tz, now, seconds=True)}" if at is not None
                                      else "Recorder stopped"),
                             live=False, raw_overall=str(OverallStatus.STOPPED), detail=_gap_detail(doc, tz, now))

    if stale:
        banner = x001_view()
        cam = _camera_tile(doc, True, banner, last_saved_epoch, tz, now)
        sto = _storage_tile(doc, True)
        # Alerts inside a stale document are no longer current and are not shown, except the
        # test-camera warning, which comes from the configuration and is still true.
        return DashboardView(headline="System error", supporting="", tone=Tone.CRITICAL, banner=banner,
                             banner_takes_over=True, notice=None, other_alerts=(), test_camera=test_cam,
                             stale=True, camera=cam, storage=sto, drive=drive_tile(export_available),
                             updated="Status not updating", live=False, raw_overall=(doc or {}).get("overall"),
                             detail=_stale_detail(read, tz, now))

    assert doc is not None
    overall = doc.get("overall")
    headline, tone = HEADLINES.get(overall if isinstance(overall, str) else "", UNKNOWN_HEADLINE)
    if top is not None and top.recording_stopped and top.severity >= Severity.CRITICAL:
        headline, tone = "Recording stopped", Tone.CRITICAL

    banner = top if (doc.get("banner") and top is not None) else None
    notice = top if (top is not None and banner is None) else None
    takes_over = banner is not None and banner.severity >= Severity.CRITICAL
    # The notice that explains the headline (P-001/P-002/P-003) belongs under it, not in the
    # "Also:" list, even when a warning such as T-002 holds the banner (owner review 2026-11-10).
    state_alert = next((a for a in alerts if a.code == STATE_ALERTS.get(str(overall))), None)
    others = tuple(a for a in alerts if a.code != "Z-001"
                   and (top is None or a.code != top.code or a.message != top.message)
                   and a is not state_alert)

    supporting = ""
    if overall in RECORDING_STATES:
        if recording_since_epoch:
            supporting = f"Since {tf.when(recording_since_epoch, tz, now)}"
            supporting += " today" if not tf.day_prefix(recording_since_epoch, tz, now) else ""
        supporting = (supporting + " · " if supporting else "") + (
            "No action needed." if overall == str(OverallStatus.RECORDING) else
            "Recording continues, but storage is running low.")
    elif overall == str(OverallStatus.STARTING):
        supporting = "Connecting to the camera. This usually takes less than a minute."
    elif overall not in HEADLINES:
        supporting = "The recorder reported a state this screen does not recognise. Contact technical support."
    if notice is not None:
        supporting = notice.message      # exact text; the notice IS the explanation
    elif state_alert is not None:
        supporting = state_alert.message

    detail = _gap_detail(doc, tz, now) if overall not in RECORDING_STATES else ""

    gen = _epoch(doc.get("generated_utc"))
    updated = f"Updated {tf.hm(gen, tz, seconds=True)}" if gen else "Updated"
    live = overall in RECORDING_STATES
    return DashboardView(headline=headline, supporting=supporting, tone=tone, banner=banner,
                         banner_takes_over=takes_over, notice=notice, other_alerts=others,
                         test_camera=test_cam, stale=False,
                         camera=_camera_tile(doc, False, top, last_saved_epoch, tz, now),
                         storage=_storage_tile(doc, False), drive=drive_tile(export_available),
                         updated=updated, live=live, raw_overall=overall if isinstance(overall, str) else None,
                         detail=detail)
