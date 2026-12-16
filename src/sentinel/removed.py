"""State in the recording log that recordings which are already gone were removed by hand (0.3.38).

Owner, 2026-12-15: the recorder had filled up with two weeks of recordings nobody wanted (a leave period saved on the
Schedule page with the schedule switched off, and the archive drive taken away). They were deleted from the storage
folder by hand so that recording could go on. The recording log still lists them, so Sentinel reported each one as
missing for good (V-001, A-008, A-004) and refused every review drive that covers those days (E-006). "Mistaken
recordings should be correctable."

``Sentinel.exe removed-by-hand`` (administrator; also System > Diagnostics in the window) is that correction. It

* **deletes nothing.** It looks for sealed recordings of the log whose file is not on this computer any more, lists
  them, and after a name, a reason and the word REMOVED writes that they were removed by hand;
* **hides nothing.** Every entry about those recordings stays in the log with its SHA-256 and times. What is added:
  a ``retention_deletions`` record per recording (the record the retention rule writes for its own removals; its
  ``reason`` begins with :data:`BY_HAND`), the recording's ``local_deleted_utc``, and one audit event naming them all.
  These are ordinary entries of the log's hash chain, in the format that exists since 0.3.9, so the log still checks
  as intact, also with older versions;
* **claims no more than is known.** When a file was deleted, and by whom, the log cannot know. It records who stated
  it and when, and which checked archive copies exist (often none);
* **covers only what is gone now.** Each file is looked for again inside the transaction. A recording whose file, or
  whose own sound file, is still here is left alone; a file that goes missing later is reported as before.

It refuses when the recording folder is not there or holds nothing at all: then a drive is missing, not recordings.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .clock import iso_utc, parse_iso_utc
from .config import AppConfig
from .db import EventSpec, Ledger
from .newlog import _windows_user, ask_to_confirm, discard_typed_ahead, is_administrator

BY_HAND = "removed by hand"
CONFIRM_WORDS = "REMOVED"
EVENT_CODE = "recordings_removed_by_hand"
EXIT_OK, EXIT_CONFIG, EXIT_REFUSED, EXIT_FAILED = 0, 2, 3, 4
BATCH = 100                     # recordings per transaction: the recorder never waits long for the log
JOIN_S = 5.0                    # recordings closer together than this are one period in the list
TEXT_MAX = 500


class Refused(RuntimeError):
    """Nothing was written. The message is for the person at the keyboard."""


def is_by_hand(reason: Any) -> bool:
    """A ``retention_deletions.reason`` written here, not by the retention rule."""
    return str(reason or "").startswith(BY_HAND)


def _digest(items: list[str]) -> str:
    return hashlib.sha256("\n".join(items).encode()).hexdigest()[:16]


def fingerprint_of(days: list[dict[str, Any]]) -> str:
    """The fingerprint of the list made of these :attr:`Survey.days` (the window lets the person choose dates)."""
    return _digest([f"{d['day']} {d['fingerprint']}" for d in days])


@dataclass(frozen=True)
class Period:
    start_local: str
    end_local: str
    files: int
    bytes: int


@dataclass
class Survey:
    files: list[dict[str, Any]] = field(default_factory=list)
    periods: list[Period] = field(default_factory=list)
    with_archive_copy: int = 0
    sound_still_here: int = 0       # the picture file is gone, its own sound file is not: left alone

    @property
    def bytes(self) -> int:
        return sum(int(f["size_bytes"] or 0) for f in self.files)

    @property
    def days(self) -> list[dict[str, Any]]:
        """Per local date ("" = start not known): how many, how big, and a fingerprint of which."""
        by: dict[str, list[dict[str, Any]]] = {}
        for f in self.files:
            by.setdefault(f["day"], []).append(f)
        return [{"day": d, "files": len(fs), "bytes": sum(int(f["size_bytes"] or 0) for f in fs),
                 "with_archive_copy": sum(f["copied"] for f in fs),
                 "fingerprint": _digest(sorted(f["segment_id"] for f in fs))} for d, fs in sorted(by.items())]

    @property
    def fingerprint(self) -> str:
        """Names exactly this list, so that what is confirmed is what was shown."""
        return fingerprint_of(self.days)

    def to_dict(self) -> dict[str, Any]:
        return {"files": len(self.files), "bytes": self.bytes, "periods": [asdict(p) for p in self.periods],
                "days": self.days, "with_archive_copy": self.with_archive_copy,
                "sound_still_here": self.sound_still_here, "fingerprint": self.fingerprint}


@dataclass
class Result:
    segment_ids: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)       # came back, or changed, between the list and the entry


def _gone(path: Path) -> bool:
    """The file is certainly not there. Any other trouble (access denied, a drive that does not answer) raises: it
    must never be taken for a removal."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return True
    return False


def _folder_problem(spool: Path) -> str | None:
    try:
        if not spool.is_dir():
            return f"The recording folder {spool} is not there."
        for _root, _dirs, names in os.walk(spool):
            if any(n.endswith((".ts", ".mka", ".mp4", ".mkv")) for n in names):
                return None
    except OSError as exc:
        return f"The recording folder {spool} cannot be read ({type(exc).__name__})."
    return (f"The recording folder {spool} holds no recording at all. If its drive was changed or is not connected, "
            "put that right first. If everything was deleted on purpose, let the recorder finish one new recording "
            "file, then do this again.")


def _day(text: str | None, what: str) -> str | None:
    if not text:
        return None
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise Refused(f"{what}: a date looks like 2026-12-01, not {text!r}. Nothing was changed.") from None


def survey(ledger: Ledger, cfg: AppConfig, first_day: str | None = None, last_day: str | None = None) -> Survey:
    """The sealed recordings of the log that are not on this computer and not accounted for. Changes nothing.
    ``first_day``/``last_day``: local dates (inclusive) a recording must start on."""
    spool = cfg.spool_path
    problem = _folder_problem(spool)
    if problem:
        raise Refused(f"{problem} Nothing was changed.")
    lo, hi = _day(first_day, "From"), _day(last_day, "Until")
    tz = ZoneInfo(cfg.recording.display_timezone)
    out = Survey()
    spans: list[tuple[float, float, int]] = []
    copies = {r["segment_id"] for r in ledger.query(
        "SELECT DISTINCT segment_id FROM archive_copies WHERE kind='original' AND state IN ('VERIFIED','TRANSFERRED')")}
    sound: dict[str, list[str]] = {}
    for r in ledger.query("SELECT segment_id, rel_path FROM audio_files WHERE camera_id=? AND local_deleted_utc IS NULL",
                          (cfg.camera.id,)):
        sound.setdefault(str(r["segment_id"]), []).append(str(r["rel_path"]))
    try:
        for s in ledger.query("SELECT segment_id, rel_path, sha256, size_bytes, start_utc, end_utc FROM segments WHERE "
                              "camera_id=? AND state IN ('FINALIZED','INTERRUPTED','CORRUPT') AND sha256 IS NOT NULL "
                              "AND local_deleted_utc IS NULL ORDER BY start_utc, rowid", (cfg.camera.id,)):
            start = parse_iso_utc(s["start_utc"]) if s["start_utc"] else None
            day = datetime.fromtimestamp(start, tz).strftime("%Y-%m-%d") if start is not None else ""
            if (lo and day < lo) or (hi and (not day or day > hi)):
                continue
            if not _gone(spool / s["rel_path"]):
                continue
            if any(not _gone(spool / p) for p in sound.get(s["segment_id"], [])):
                out.sound_still_here += 1
                continue
            out.files.append({**dict(s), "day": day, "copied": s["segment_id"] in copies})
            out.with_archive_copy += s["segment_id"] in copies
            if start is not None:
                end = parse_iso_utc(s["end_utc"]) if s["end_utc"] else start
                spans.append((start, end, int(s["size_bytes"] or 0)))
    except OSError as exc:
        raise Refused(f"A recording could not be looked for ({type(exc).__name__}: {exc}). Nothing was changed.") from exc
    out.periods = list(_periods(spans, tz))
    return out


def _periods(spans: list[tuple[float, float, int]], tz: ZoneInfo) -> Iterator[Period]:
    def text(t: float) -> str:
        return datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M:%S")

    cur: list[Any] | None = None
    for a, b, size in spans:
        if cur is not None and a - cur[1] <= JOIN_S:
            cur = [cur[0], max(cur[1], b), cur[2] + 1, cur[3] + size]
            continue
        if cur is not None:
            yield Period(text(cur[0]), text(cur[1]), cur[2], cur[3])
        cur = [a, b, 1, size]
    if cur is not None:
        yield Period(text(cur[0]), text(cur[1]), cur[2], cur[3])


def account(ledger: Ledger, cfg: AppConfig, *, who: str, reason: str, first_day: str | None = None,
            last_day: str | None = None, expect: str | None = None) -> Result:
    """Write the statement. ``expect``: the :attr:`Survey.fingerprint` of the list the person saw."""
    who, reason = " ".join(who.split())[:TEXT_MAX], " ".join(reason.split())[:TEXT_MAX]
    if not who or not reason:
        raise Refused("A name and a reason are needed: they are what the recording log will say. Nothing was changed.")
    found = survey(ledger, cfg, first_day, last_day)
    if expect and expect != found.fingerprint:
        raise Refused("The list of missing recordings has changed since it was shown. Look at it again. "
                      "Nothing was changed.")
    user = _windows_user()
    res = Result()
    for i in range(0, len(found.files), BATCH):
        _account_batch(ledger, cfg, found.files[i:i + BATCH], who, user, reason, res)
    return res


def _account_batch(ledger: Ledger, cfg: AppConfig, files: list[dict[str, Any]], who: str, user: str, reason: str,
                   res: Result) -> None:
    """One transaction: the records, the marks and the event that names them are in the log together or not at all."""
    import time

    now = iso_utc(time.time())
    done: list[dict[str, Any]] = []
    with ledger.tx() as c:
        for f in files:
            sid = f["segment_id"]
            s = c.execute("SELECT * FROM segments WHERE segment_id=?", (sid,)).fetchone()
            sounds = [str(r["rel_path"]) for r in c.execute(
                "SELECT rel_path FROM audio_files WHERE segment_id=? AND local_deleted_utc IS NULL", (sid,))]
            if s is None or s["local_deleted_utc"] or any(
                    not _gone(cfg.spool_path / p) for p in (s["rel_path"], *sounds)):
                res.skipped.append(sid)
                continue
            copies = [dict(r) for r in c.execute(
                "SELECT copy_id, drive_id, path, sha256, state FROM archive_copies WHERE segment_id=? AND "
                "state IN ('VERIFIED','TRANSFERRED') ORDER BY copy_id", (sid,))]
            ins = c.execute(
                "INSERT INTO retention_deletions(segment_id, state, rel_path, sha256, size_bytes, framehash_rel_path, "
                "archive_copies, reason, decided_utc, deleted_utc) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sid, "DONE", s["rel_path"], s["sha256"], s["size_bytes"], s["framehash_rel_path"],
                 json.dumps(copies, sort_keys=True), f"{BY_HAND}, stated by {who} (Windows account {user}): {reason}",
                 now, now))
            ledger.chain_insert(c, "retention_deletions", int(ins.lastrowid or 0))
            with ledger.chained(c, "segments", [sid]):
                c.execute("UPDATE segments SET local_deleted_utc=?, updated_utc=? WHERE segment_id=?", (now, now, sid))
            ledger.mark_audio_removed_in(c, sid, now)
            done.append({"segment_id": sid, "rel_path": s["rel_path"], "sha256": s["sha256"],
                         "start_utc": s["start_utc"], "end_utc": s["end_utc"], "archive_copies": len(copies)})
        if done:
            ledger._event_in(c, EventSpec(
                "audit", "storage", EVENT_CODE, f"{len(done)} recording(s) stated to have been removed from this "
                "computer by hand", {"who": who, "windows_account": user, "reason": reason, "files": done,
                                     "when_removed": "not known; the files were found to be gone when this was stated"}))
    res.segment_ids += [d["segment_id"] for d in done]


# --------------------------------------------------------------------------- the command
def _size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.1f} MB"


def describe(s: Survey, tz: str) -> list[str]:
    n = len(s.files)
    if not n:
        lines = ["No recording is missing from this computer without a reason in the recording log."]
    else:
        lines = [f"{n} recording{'s' if n != 1 else ''} ({_size(s.bytes)}) in the recording log "
                 f"{'are' if n != 1 else 'is'} not on this computer any more (times in {tz}):"]
        lines += [f"  {p.start_local}  to  {p.end_local}   {p.files} file(s), {_size(p.bytes)}" for p in s.periods]
        lines.append(f"Of these, {s.with_archive_copy} have a checked copy on an archive drive, "
                     f"{n - s.with_archive_copy} have none.")
    if s.sound_still_here:
        lines.append(f"Left alone: {s.sound_still_here} recording(s) whose own sound file (.mka) is still here.")
    return lines


def main(cfg_path: Path | None, *, list_only: bool = False, as_json: bool = False, who: str | None = None,
         reason: str | None = None, first_day: str | None = None, last_day: str | None = None,
         confirm: str | None = None, expect: str | None = None, reader: Callable[[str], str] = input,
         admin: Callable[[], bool] = is_administrator, interactive: bool | None = None,
         load: Callable[[Path], AppConfig] | None = None) -> int:
    """``Sentinel.exe removed-by-hand``. Prints for the person at the keyboard; returns the exit code."""
    from .config import ConfigError, load_config

    if cfg_path is None or not Path(cfg_path).is_file():
        print("No configuration file found: this computer has not been set up, so there is no recording log.")
        return EXIT_CONFIG
    try:
        cfg = (load or load_config)(Path(cfg_path))
    except (ConfigError, OSError) as exc:
        print(f"The settings cannot be read ({exc}). Nothing was changed.")
        return EXIT_CONFIG
    db = cfg.data_path / "sentinel.db"
    if not db.is_file():
        print("There is no recording log yet. Nothing was changed.")
        return EXIT_CONFIG
    looking = list_only or as_json
    if not looking and not admin():
        print("This needs Windows administrator rights (right-click, \"Run as administrator\"). Nothing was changed.")
        return EXIT_REFUSED
    if interactive is None:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    led = Ledger(db, readonly=looking)
    try:
        s = survey(led, cfg, first_day, last_day)
        if as_json:
            print(json.dumps(s.to_dict()))
            return EXIT_OK
        for line in describe(s, cfg.recording.display_timezone):
            print(line, flush=True)
        if looking or not s.files:
            return EXIT_OK
        print("\nThis deletes nothing. It writes into the recording log that these files were removed by hand, with "
              "your name and the reason.\nIt cannot be taken back. Files that were NOT removed on purpose must not be "
              "stated here: limit the dates with --from and --until.\n", flush=True)
        if interactive and not confirm:
            who = who or reader("Your name (it is recorded): ").strip()
            reason = reason or reader("Why were they removed (it is recorded): ").strip()
            confirm = ask_to_confirm(reader, discard_typed_ahead if reader is input else (lambda: None), CONFIRM_WORDS)
        if (confirm or "").strip().upper() != CONFIRM_WORDS:
            print("Not confirmed. Nothing was changed.")
            return EXIT_REFUSED
        res = account(led, cfg, who=who or "", reason=reason or "", first_day=first_day, last_day=last_day,
                      expect=expect or s.fingerprint)
    except Refused as exc:
        print(f"NOT DONE. {exc}")
        return EXIT_REFUSED
    except EOFError:
        print("Not confirmed. Nothing was changed.")
        return EXIT_REFUSED
    finally:
        led.close()
    print(f"DONE: the recording log now says that {len(res.segment_ids)} recording(s) were removed by hand. Their "
          "alerts end within a few minutes.")
    if res.skipped:
        print(f"{len(res.skipped)} recording(s) were left alone: a file was there again, or the log had changed.")
    return EXIT_OK
