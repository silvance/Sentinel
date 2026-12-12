"""Self-check and "last known good" settings (owner request 2026-11-10).

``run_checks`` looks at the whole chain as the recorder reports it: the settings file loads, the
recorder is running and answering, it is in a healthy state, the camera sends video, recording files
are being saved, and there is no critical alert. It only reads (status.json, the settings file); it
never contacts the camera or changes anything.

When the check passes, the settings are copied to ``<config>.good`` (the last known good settings).
After a settings change the window waits for a pass; if none comes, it restores ``<config>.good``.
Every restore first keeps the current file as a dated ``.bak``, so a rollback can be undone too.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .clock import iso_utc, parse_iso_utc

GOOD_SUFFIX = ".good"
GOOD_INFO_SUFFIX = ".good.json"
# Healthy overall states: recording, or not recording on purpose (schedule, motion, no camera yet).
HEALTHY = ("RECORDING", "STORAGE_WARNING", "PAUSED", "WATCHING", "CAMERA_NOT_SET_UP")
RECORDING_STATES = ("RECORDING", "STORAGE_WARNING")


@dataclass
class Check:
    name: str
    ok: bool | None           # None: not applicable now (e.g. no files are due while paused)
    detail: str = ""
    warning: bool = False     # ok, but worth knowing (e.g. clock not synchronised)
    preexisting: bool = False  # not judged: the same problem was there before the settings change (ok is None)


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    checked_utc: str = ""

    @property
    def ok(self) -> bool:
        return all(c.ok is not False for c in self.checks)

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if c.ok is False]

    @property
    def preexisting(self) -> list[Check]:
        """Checks not judged because the problem was already there before the change. A report with any of these
        is not proof that the settings work: it is never remembered as the last known good settings."""
        return [c for c in self.checks if c.preexisting]

    def summary(self) -> str:
        if self.ok and self.preexisting:
            return "No new problem since the change. Already so before it: " + "; ".join(
                f"{c.name}: {c.detail}" for c in self.preexisting)
        if self.ok:
            return "Everything works." + (" Notes: " + "; ".join(f"{c.name}: {c.detail}" for c in self.checks
                                                                  if c.warning) if any(c.warning for c in self.checks)
                                          else "")
        return "Not working: " + "; ".join(f"{c.name}: {c.detail}" for c in self.failures)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checked_utc": self.checked_utc, "checks": [asdict(c) for c in self.checks]}


@dataclass(frozen=True)
class Before:
    """What was already wrong before a settings change (see :func:`before_change`). The check after the change
    does not blame the change for it."""
    alerts: frozenset[str] = frozenset()     # critical alert codes open before, and every archive-drive alert
    state: tuple[str, str] | None = None     # (overall state, its alert code) when the recorder was not healthy
    camera_down: bool = False                # recording, but the camera link was not "connected"


def run_checks(cfg_path: Path, read_status: Callable[[], tuple[dict[str, Any] | None, str | None]],
               now: float | None = None, require_saved_file: bool = True,
               ignore_alerts: frozenset[str] = frozenset(), before: Before | None = None) -> Report:
    """``read_status`` returns (status document, problem) like ``sentinel.status.read_status``.
    ``require_saved_file``: also require a recording file saved recently (off right after a
    restart, when the first file of the new run is not due yet). ``ignore_alerts``: critical alert
    codes that do not fail the check (the check after a settings change: alerts the change did not cause).
    ``before``: the check after a settings change: a problem that was already there before it, unchanged, is
    not judged (hardening 2026-12-11). The settings file loading and the recorder answering are always judged:
    the change restarts the recorder, so these are always its doing."""
    from .config import ConfigError, load_config

    now = time.time() if now is None else now
    if before is not None:
        ignore_alerts = ignore_alerts | before.alerts
    rep = Report(checked_utc=iso_utc(now))
    try:
        cfg = load_config(cfg_path)
        rep.checks.append(Check("Settings file", True, "valid"))
    except (ConfigError, OSError) as exc:
        rep.checks.append(Check("Settings file", False, str(exc)))
        return rep
    doc, problem = read_status()
    if doc is None or problem is not None:
        # An outdated status is the recorder NOT answering (review 2026-11-12: an old RECORDING or
        # STOPPED document passed as "answering", so a dead recorder passed the check and the update
        # watch never went back to the previous version). read_status already accepts a stale
        # terminal document that names its own fault; that one is judged below.
        rep.checks.append(Check("Recorder running", False, problem or "no status from the recorder"))
        return rep
    rep.checks.append(Check("Recorder running", True, "answering"))
    overall = str(doc.get("overall"))
    top = (doc.get("alert") or {}).get("message") or overall
    if overall not in HEALTHY and before is not None and before.state is not None \
            and before.state == _state_of(doc):
        # Review 2026-12-10: the camera offline (R-003) or storage full (S-002) before the save made this check
        # fail for 3 minutes, then the old settings were put back and the recorder restarted once more.
        rep.checks.append(Check("Recorder state", None, f"{top} (already so before the change)", preexisting=True))
    else:
        rep.checks.append(Check("Recorder state", overall in HEALTHY, overall.replace("_", " ").lower()
                                if overall in HEALTHY else top))
    recording = overall in RECORDING_STATES
    if cfg.camera.pending:
        rep.checks.append(Check("Camera", None, "not added yet"))
    elif recording:
        link = str(doc.get("camera_link") or "")
        if link != "connected" and before is not None and before.camera_down:
            rep.checks.append(Check("Camera sends video", None, (link.replace("_", " ") or "unknown")
                                    + " (already so before the change)", preexisting=True))
        else:
            rep.checks.append(Check("Camera sends video", link == "connected", link.replace("_", " ") or "unknown"))
    else:
        rep.checks.append(Check("Camera sends video", None, "not recording now (planned)" if overall in HEALTHY
                                else "not recording"))
    if recording and require_saved_file:
        last = (doc.get("last_segment") or {}).get("end_utc")
        due = cfg.recording.segment_seconds * 1.5 + 120
        # The first file of a recording run is finished only at the end of its period (up to an hour):
        # measure from the later of the last saved file and the start of the current run.
        run_start = (doc.get("recording") or {}).get("run_started_utc")
        try:
            started = parse_iso_utc(run_start) if run_start else None
        except ValueError:
            started = None
        if last:
            age = now - max(parse_iso_utc(last), started or 0.0)
            rep.checks.append(Check("Recordings being saved", age <= due,
                                    f"last file saved {int(now - parse_iso_utc(last))} s ago" if age <= due else
                                    f"no file saved for {int(age // 60)} min"))
        elif started is not None and now - started <= due:
            rep.checks.append(Check("Recordings being saved", True, "the first file of this recording is still open"))
        else:
            rep.checks.append(Check("Recordings being saved", False, "no recording file saved yet"))
    critical = [a for a in doc.get("alerts") or [] if isinstance(a, dict) and a.get("severity") == 3
                and str(a.get("code")) not in ignore_alerts]
    rep.checks.append(Check("No critical alerts", not critical,
                            "none" if not critical else "; ".join(str(a.get("code")) for a in critical)))
    warns = [a for a in doc.get("alerts") or [] if isinstance(a, dict) and a.get("severity") == 2]
    if warns:
        rep.checks.append(Check("Warnings", True, ", ".join(str(a.get("code")) for a in warns), warning=True))
    return rep


def _state_of(doc: dict[str, Any]) -> tuple[str, str]:
    return str(doc.get("overall")), str((doc.get("alert") or {}).get("code") or "")


def before_change(read_status: Callable[[], tuple[dict[str, Any] | None, str | None]]) -> Before:
    """Read just before a settings change takes effect: what the check after it must not blame on it
    (hardening 2026-12-11). Only a problem the recorder measured while it answered counts; a recorder that did not
    answer before is no excuse for one that does not answer after."""
    try:
        doc, problem = read_status()
    except Exception:  # noqa: BLE001 - no status: nothing known before
        doc, problem = None, "unreadable"
    alerts = unrelated_alerts(lambda: (doc, problem))
    if doc is None or problem is not None:
        return Before(alerts=alerts)
    overall = str(doc.get("overall"))
    # STARTING passes by itself; STOPPED cannot outlive the restart that follows every save.
    state = _state_of(doc) if overall not in HEALTHY and overall not in ("STARTING", "STOPPED") else None
    down = overall in RECORDING_STATES and str(doc.get("camera_link") or "") != "connected"
    return Before(alerts=alerts, state=state, camera_down=down)


def unrelated_alerts(read_status: Callable[[], tuple[dict[str, Any] | None, str | None]]) -> frozenset[str]:
    """Critical alerts a settings change cannot have caused (first review run, 2026-11-12: the check after a
    save rolled the settings back because of them): every archive-drive alert (A-…), and the alerts already
    open before the change."""
    try:
        doc, _problem = read_status()
    except Exception:  # noqa: BLE001 - no status: nothing open before
        doc = None
    before = {str(a.get("code")) for a in (doc or {}).get("alerts") or [] if isinstance(a, dict)
              and a.get("severity") == 3}
    return frozenset(before | {"A-001", "A-002", "A-003", "A-004", "A-005", "A-006", "A-007", "A-008", "A-009"})


# ---------------------------------------------------------------------- known good and history
def good_path(cfg_path: Path) -> Path:
    return cfg_path.with_name(cfg_path.name + GOOD_SUFFIX)


def _secret_of(cfg_path: Path) -> Path | None:
    from .config import load_config

    try:
        cred = load_config(cfg_path).camera.credentials_file
    except Exception:  # noqa: BLE001 - no usable settings: no secret to keep
        return None
    return Path(cred) if cred else None


def _copy_atomic(src: Path, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".partial")
    shutil.copy2(src, tmp)                    # the copy takes the private folder's permissions
    os.replace(tmp, dest)


def write_secret_like(dest: Path, data: bytes, like: Path | None) -> None:
    """Write a camera-account file with the permissions of ``like`` (Windows: its DACL; POSIX: 0600), never the
    folder's. First review run, 2026-11-12: copies made with copy2 took the configuration folder's ACL
    (Users: read), and the DPAPI machine-scope secret can be decrypted by any local account."""
    tmp = dest.with_name(dest.name + ".partial")
    tmp.unlink(missing_ok=True)
    try:
        if sys.platform == "win32":
            from .platform import winacl

            sddl = winacl.get_sddl(like) if like is not None and like.exists() else None
            winacl.write_private_file(tmp, data)          # private from creation
            if sddl and sddl.startswith("D:P"):
                winacl.set_dacl(tmp, sddl)                # exactly the original's (protected) permissions
        else:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def mark_known_good(cfg_path: Path, report: Report) -> Path:
    """Remember the current settings, and the camera account file, as working (passing report only)."""
    assert report.ok
    dest = good_path(cfg_path)
    _copy_atomic(cfg_path, dest)
    secret = _secret_of(cfg_path)
    if secret is not None and secret.is_file():
        write_secret_like(secret.with_name(secret.name + GOOD_SUFFIX), secret.read_bytes(), secret)
    cfg_path.with_name(cfg_path.name + GOOD_INFO_SUFFIX).write_text(json.dumps(report.to_dict(), indent=1),
                                                                    encoding="utf-8")
    return dest


def known_good_info(cfg_path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(cfg_path.with_name(cfg_path.name + GOOD_INFO_SUFFIX).read_text("utf-8"))
    except (OSError, ValueError):
        return None


def same_settings(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def history(cfg_path: Path) -> list[Path]:
    """Earlier versions (``<config>.<UTC time>.bak``), newest first."""
    return sorted(cfg_path.parent.glob(cfg_path.name + ".*.bak"), key=lambda p: p.stat().st_mtime, reverse=True)


def restore_known_good(cfg_path: Path, clock: Callable[[], float] = time.time) -> Path:
    """Put the last known good settings back, with the camera account file that went with them."""
    backup = restore(cfg_path, good_path(cfg_path), clock)
    secret = _secret_of(cfg_path)
    if secret is not None:
        good_secret = secret.with_name(secret.name + GOOD_SUFFIX)
        if good_secret.is_file() and not same_settings(good_secret, secret):
            # the live file's permissions (an older .good copy may still have the folder's)
            write_secret_like(secret, good_secret.read_bytes(), secret if secret.exists() else good_secret)
    return backup


def restore(cfg_path: Path, source: Path, clock: Callable[[], float] = time.time) -> Path:
    """Put ``source`` back as the settings. It must load as a valid configuration; the current file
    is kept as a dated .bak first (so this can be undone). Returns that backup."""
    from .config import ConfigError, load_config_dict

    import tomllib

    # Bytes, not text: the restored file must equal ``source`` byte for byte (review 2026-11-12:
    # write_text turned LF into CRLF on Windows, so same_settings() never matched and every failed
    # watch restored and restarted again).
    data = source.read_bytes()
    text = data.decode("utf-8")
    try:
        load_config_dict(tomllib.loads(text), base_dir=cfg_path.parent, source=str(cfg_path))
    except (ConfigError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{source.name} is not a valid configuration: {exc}") from None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    backup = cfg_path.with_name(f"{cfg_path.name}.{stamp}.bak")
    n = 1
    while backup.exists():
        backup = cfg_path.with_name(f"{cfg_path.name}.{stamp}-{n}.bak")
        n += 1
    shutil.copy2(cfg_path, backup)
    tmp = cfg_path.with_name(cfg_path.name + ".partial")
    tmp.write_bytes(data)
    os.replace(tmp, cfg_path)
    return backup
