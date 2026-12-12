"""Self-describing archive drive: ``Sentinel/<camera>/INDEX/`` documents (pure builders, no I/O).

One index **per camera** (a drive may receive footage from several cameras / appliances; each
system only rewrites its own camera's index). Built from this system's VERIFIED
``archive_copies`` rows of the drive (= files read back and matched to the sealed hash), plus
``carried_forward[]``: entries a previous index or journal on the drive listed that this system's
ledger does not know (e.g. the ledger was reinstalled), kept as long as the file is still there with
the recorded size — never silently dropped, and clearly marked as verified by another ledger.
Copies found missing/damaged are marked LOST in the ledger and are no longer listed.

Between rewrites, ``verified_journal.csv`` documents every copy: its line is appended and flushed
**before** the copy is recorded as verified in the ledger, so a drive pulled at any moment lists
(index ∪ journal) every verified copy on it.

Formats:

* ``archive_index.json`` — ``format: "sentinel-archive-index"``, ``format_version: 2``,
  ``generation``, ``generated_utc``, ``camera_id``, ``ledger_instance``, ``display_timezone``,
  ``drive``, ``software``, ``policy``, ``verification``, ``coverage``, ``copies[]``,
  ``carried_forward[]``, ``set_aside_files[]``, ``gaps[]``, ``not_on_this_drive[]``, ``notes[]``.
* ``archive_index.csv`` — one row per listed file (``source`` = this_ledger | carried_forward).
* ``gaps.csv`` — recorded gaps overlapping the span on the drive, and segments in that span that
  are NOT on this drive (held on another archive drive, or not yet archived).
* ``SHA256SUMS.txt`` — ``<sha256>  <path>`` (paths relative to the drive root, ``/``), LF. Check
  with ``sha256sum -c Sentinel/<camera>/INDEX/SHA256SUMS.txt`` from the drive root.
* ``verified_journal.csv`` — ``verified_utc,camera_id,segment_id,kind,sha256,size_bytes,path``.
  A reader must ignore a final line that does not end with a newline (torn by a power cut).
"""

from __future__ import annotations

import csv
import io
import json
import posixpath
import re
from collections.abc import Mapping
from typing import Any
from zoneinfo import ZoneInfo

from ..clock import parse_iso_utc
from ..export.layout import local_text, to_local
from . import dayclock, layout

FORMAT = "sentinel-archive-index"
FORMAT_VERSION = 2

JOURNAL_FIELDS = ("verified_utc", "camera_id", "segment_id", "kind", "sha256", "size_bytes", "path")
JOURNAL_HEADER = ",".join(JOURNAL_FIELDS) + "\n"

README_TEXT = """SENTINEL ARCHIVE DRIVE
======================

This drive holds archive copies of recordings made by Sentinel recording systems.

* To watch: the folder "1 - Watch the recordings" at the top of the drive has one playlist per
  day, named by the local date and weekday. Open one in VLC or Windows Media Player to watch that
  day's recordings back to back. Playlists only point at the recording files; they are not
  evidence and are rewritten as recordings are added.
* Sentinel/<camera>/<date>/ contains the original recording files, unchanged, named by their
  UTC start and end time (UTC dates and times; the playlists use local time).
* Sentinel/<camera>/Fingerprints/<date>/ lists a fingerprint for every picture of each recording
  (.framehash.txt, same name as the recording).
* Sentinel/<camera>/Sound/<date>/ (only where sound was recorded) holds the camera's own sound,
  exactly as the camera sent it, in Matroska sound files (.mka; VLC plays them). The index says
  which recording each one goes with. The sound inside the recordings is a copy made by the
  recorder for listening with the picture.
* Sentinel/<camera>/Quarantine/ holds recordings that were damaged when they were made.
* Sentinel/<camera>/INDEX/ describes the files of that camera on this drive:
  archive_index.csv (one line per file), gaps.csv (times with no recording, and recordings kept
  on a different archive drive), SHA256SUMS.txt (a fingerprint of every listed file, to check the
  copies), and verified_journal.csv (every file checked since the index was last rewritten).
* Every file listed was read back from this drive and checked against the fingerprint taken
  when it was recorded. Files whose name contains ".unverified-" failed that check; they were
  kept, are not evidence copies, and are listed separately in the index.

Do not change, rename or delete anything on this drive. For review, ask for a review drive.
"""

# The way in for people (owner request 2026-11-18): what someone who has never seen the drive reads first.
# Plain ASCII with Windows line ends; no dates or names in them, so they are written once and stay the same.
START_HERE_TEXT = """SENTINEL ARCHIVE DRIVE - START HERE
===================================

To watch the recordings:

  1. Open the folder "1 - Watch the recordings".
  2. Double-click a day, for example "2026-11-18 Wednesday - CAM01".
     The whole day plays in order, one hour after the other.
     If Windows asks which program to use, choose VLC media player.

Leave the folder "Sentinel" alone. It holds the original recording files and the lists that
prove they are unchanged. There is no need to open them one by one. Do not move, rename or
delete anything on this drive.

To copy this drive, copy EVERYTHING on it into one new, empty folder. The days then play from
the copy in the same way.
"""

HOWTO_TEXT = """HOW TO WATCH THE RECORDINGS
===========================

Each file in this folder is one day. Double-click a day and the whole day plays in order.
If Windows asks which program to use, choose VLC media player (Windows Media Player also works).

* The names are the local date and the weekday, then the camera.
* In the player's list every line is one recording file, with its local start and end time.
  To go to a time of day, pick the line for that hour and move along it.
* A day that is not here has no recordings on this drive. Times without a recording inside a day
  are listed in the folder "Sentinel", under the camera, in INDEX, in the file gaps.csv.
* The newest hour appears here once its file is finished and has been copied and checked.

These day files only point at the original recordings in the folder "Sentinel" next to this
folder; they hold no video themselves and are not evidence. They work only while both folders
are kept side by side, so copy the whole drive, never this folder alone.
"""

# The same note when the day files show the date and time (0.3.30, [archive] day_clock).
HOWTO_CLOCK_TEXT = """HOW TO WATCH THE RECORDINGS
===========================

Each file in this folder is one day. Double-click a day and the whole day plays in order.
If Windows asks which program to use, choose VLC media player. These day files are made for
VLC: the date and time are shown only in VLC, and another player may not play them at all.
Without VLC, the recordings can be opened one by one from the folder "Sentinel".

* The names are the local date and the weekday, then the camera.
* The date and time at the bottom of the picture are put there by the player while it plays.
  They are the times in Sentinel's recording log. They are NOT part of the recording: the
  recording files are exactly as the camera sent them. Press V to hide the date and time or to
  show them again. If they end in "(approximate)", the recording log marks the times of that
  recording as uncertain, for example because the computer's clock was changed.
* In the player's list a line is a stretch of recordings that follow each other without a break,
  with its local start and end time. To go to a time of day, move along the line; the date and
  time shown tell you where you are. A line without the date and time is a recording Sentinel
  has not prepared yet, or could not prepare.
* A day that is not here has no recordings on this drive. Times without a recording inside a day
  are listed in the folder "Sentinel", under the camera, in INDEX, in the file gaps.csv.
* The newest hour appears here once its file is finished and has been copied and checked.

These day files, and the folder "Date and time (used by the day files)", only point at the
original recordings in the folder "Sentinel" next to this folder; they hold no video themselves
and are not evidence. They work only while both folders are kept side by side, so copy the whole
drive, never this folder alone.

Do not move, rename or delete anything on this drive.
"""


def people_files(day_clock: bool = False) -> dict[str, bytes]:
    """{relative path: bytes} of the two notes for people at the top of the drive. ``day_clock``: the day
    files show the date and time (0.3.30), and the note on how to watch says so."""
    def text(s: str) -> bytes:
        return s.replace("\n", "\r\n").encode("ascii")

    return {layout.START_HERE: text(START_HERE_TEXT),
            layout.WATCH_HOWTO: text(HOWTO_CLOCK_TEXT if day_clock else HOWTO_TEXT)}


def _local(iso: str | None, tz: ZoneInfo) -> str | None:
    return local_text(parse_iso_utc(iso), tz) if iso else None


def _flags(r: Any) -> list[str]:
    f = []
    if r["state"] == "INTERRUPTED" or r["interrupted"]:
        f.append("interrupted")
    if r["state"] == "CORRUPT":
        f.append("corrupt")
    if r["clock_anomaly"]:
        f.append("clock_anomaly")
    if r["warnings"]:
        try:
            f.extend(f"warning:{w}" for w in json.loads(r["warnings"]))
        except ValueError:
            f.append("warning:unparsed")
    return f


def previous_entries(index_json: bytes | None, journal: bytes | None) -> dict[str, dict[str, Any]]:
    """Entries listed on the drive by an earlier index / journal (any ledger), keyed by path."""
    out: dict[str, dict[str, Any]] = {}
    if index_json:
        try:
            doc = json.loads(index_json)
            for e in list(doc.get("copies") or []) + list(doc.get("carried_forward") or []):
                if isinstance(e, dict) and e.get("path") and e.get("sha256"):
                    src = e.get("ledger_instance") or doc.get("ledger_instance")
                    out[e["path"]] = dict(e, ledger_instance=src)
        except ValueError:
            pass
    if journal:
        for j in parse_journal(journal):
            try:
                size = int(j["size_bytes"])
            except ValueError:      # a damaged journal line (review 2026-11-12): skipped, never fatal
                continue
            out.setdefault(j["path"], {"path": j["path"], "kind": j["kind"], "sha256": j["sha256"],
                                       "size_bytes": size, "segment_id": j["segment_id"],
                                       "verified_utc": j["verified_utc"], "ledger_instance": None,
                                       "from": "journal"})
    return out


def _audio_entry(r: Any, tz: ZoneInfo) -> dict[str, Any]:
    """A native sound file's copy (native sound, 2026-12-11), described by the sound file: its own times and state; ``segment_id``
    is the video file it goes with."""
    def g(k: str) -> Any:
        try:
            return r[k]
        except (KeyError, IndexError):
            return None
    flags = []
    if g("au_state") == "INTERRUPTED" or g("au_interrupted"):
        flags.append("interrupted")
    if g("au_state") == "CORRUPT":
        flags.append("corrupt")
    try:
        flags.extend(f"warning:{w}" for w in json.loads(g("au_warnings") or "[]"))
    except ValueError:
        flags.append("warning:unparsed")
    return {
        "path": r["path"], "kind": r["kind"], "sha256": r["sha256"], "size_bytes": r["size_bytes"],
        "segment_id": r["segment_id"], "audio_id": g("au_id"), "run_id": g("au_run_id"), "seq": g("au_seq"),
        "segment_state": g("au_state"), "start_utc": g("au_start_utc"), "end_utc": g("au_end_utc"),
        "start_local": _local(g("au_start_utc"), tz), "end_local": _local(g("au_end_utc"), tz),
        "duration_s": g("au_duration_s"), "sealed_utc": g("au_sealed_utc"), "verified_utc": r["verified_utc"],
        "verify_method": r["verify_method"], "already_present": bool(r["already_present"]),
        "codec": g("au_codec"), "sample_rate": g("au_sample_rate"), "channels": g("au_channels"),
        "payload_sha256": g("au_payload_sha256"), "content_sha256": None, "content_hash_method": None,
        "video_codec": None, "width": None, "height": None, "flags": flags,
    }


def build_index(*, camera_id: str, generation: int, generated_utc: str, ledger_instance: str, tz: ZoneInfo,
                drive: dict[str, Any], software: dict[str, Any], policy: str, copies: list[Any], gaps: list[Any],
                not_on_drive: list[dict[str, Any]], carried: list[dict[str, Any]] | None = None,
                set_aside: list[dict[str, Any]] | None = None) -> dict[str, bytes]:
    """Return {relative path: bytes} for the index files (the journal and README excluded)."""
    names = layout.index_files(camera_id)
    carried = carried or []
    entries = []
    for r in copies:
        if r["kind"] == layout.KIND_AUDIO:
            entries.append(_audio_entry(r, tz))
            continue
        entries.append({
            "path": r["path"], "kind": r["kind"], "sha256": r["sha256"], "size_bytes": r["size_bytes"],
            "segment_id": r["segment_id"], "run_id": r["run_id"], "seq": r["seq"], "segment_state": r["state"],
            "start_utc": r["start_utc"], "end_utc": r["end_utc"], "start_local": _local(r["start_utc"], tz),
            "end_local": _local(r["end_utc"], tz), "duration_s": r["duration_s"],
            "sealed_utc": r["sealed_utc"], "verified_utc": r["verified_utc"], "verify_method": r["verify_method"],
            "already_present": bool(r["already_present"]), "content_sha256": r["content_sha256"],
            "content_hash_method": r["content_hash_method"], "video_codec": r["video_codec"],
            "width": r["width"], "height": r["height"], "flags": _flags(r),
        })
    media = [e for e in entries if e["kind"] in layout.MEDIA_KINDS]
    starts = [e["start_utc"] for e in media if e["start_utc"]]
    ends = [e["end_utc"] for e in media if e["end_utc"]]
    gap_list = [{
        "gap_id": g["gap_id"], "kind": g["kind"], "start_utc": g["start_utc"], "end_utc": g["end_utc"],
        "start_local": _local(g["start_utc"], tz), "end_local": _local(g["end_utc"], tz),
        "duration_s": g["duration_s"], "reason": g["reason"], "open": g["end_utc"] is None,
        "prev_segment_id": g["prev_segment_id"], "next_segment_id": g["next_segment_id"],
    } for g in gaps]
    doc = {
        "format": FORMAT, "format_version": FORMAT_VERSION, "generation": generation,
        "generated_utc": generated_utc, "camera_id": camera_id, "ledger_instance": ledger_instance,
        "display_timezone": str(tz.key), "drive": drive, "software": software, "policy": policy,
        "verification": {
            "rule": "Every file in copies[] was read back from this drive and its SHA-256 equals the SHA-256 "
                    "recorded when the recording was sealed on the recording system. carried_forward[] entries "
                    "were verified by another ledger (ledger_instance) and are still present with the recorded "
                    "size; they are not re-verified by this index.",
            "method_notes": "Read-back bypasses the operating-system cache (Windows FILE_FLAG_NO_BUFFERING; Linux "
                            "O_DIRECT). It cannot bypass a cache inside the drive or its USB adapter."},
        "coverage": {"first_start_utc": min(starts) if starts else None, "last_end_utc": max(ends) if ends else None,
                     "media_files": len(media), "sidecar_files": len(entries) - len(media),
                     "recorded_seconds": round(sum(float(e["duration_s"] or 0) for e in media), 3),
                     "bytes": sum(int(e["size_bytes"]) for e in entries),
                     "carried_forward_files": len(carried)},
        "copies": entries, "carried_forward": carried, "set_aside_files": set_aside or [],
        "gaps": gap_list, "not_on_this_drive": not_on_drive,
        "notes": ["Copies verified after this index was written are listed in verified_journal.csv.",
                  "Times are UTC unless marked local; local times use the display time zone.",
                  "Files in set_aside_files[] failed read-back verification; they are kept but are not copies."],
    }
    files: dict[str, bytes] = {}
    files[names["json"]] = json.dumps(doc, indent=1, sort_keys=True).encode("utf-8")

    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    cols = ["path", "kind", "sha256", "size_bytes", "segment_id", "run_id", "seq", "segment_state", "start_utc",
            "end_utc", "start_local", "end_local", "duration_s", "verified_utc", "verify_method", "flags"]
    w.writerow(cols + ["source"])
    for e in entries:
        w.writerow([";".join(e[c]) if c == "flags" else ("" if e[c] is None else e[c]) for c in cols] + ["this_ledger"])
    for e in carried:
        w.writerow([("" if e.get(c) is None else (";".join(e[c]) if c == "flags" else e[c])) for c in cols]
                   + ["carried_forward"])
    files[names["csv"]] = buf.getvalue().encode("utf-8")

    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["what", "start_utc", "end_utc", "start_local", "end_local", "duration_s", "reason", "detail"])
    for g in gap_list:
        w.writerow(["no_recording" if g["kind"] == "between_runs" else "gap_inside_recording", g["start_utc"] or "",
                    g["end_utc"] or "", g["start_local"] or "", g["end_local"] or "",
                    "" if g["duration_s"] is None else round(float(g["duration_s"]), 3), g["reason"],
                    "still open" if g["open"] else ""])
    for n in not_on_drive:
        w.writerow([n["what"], n["start_utc"] or "", n["end_utc"] or "", _local(n["start_utc"], tz) or "",
                    _local(n["end_utc"], tz) or "", "" if n["duration_s"] is None else n["duration_s"],
                    n["segment_state"], ";".join(n["other_drives"])])
    files[names["gaps"]] = buf.getvalue().encode("utf-8")

    files[names["sums"]] = "".join(f"{e['sha256']}  {e['path']}\n" for e in entries + carried).encode("utf-8")
    return files


def build_playlists(camera_id: str, entries: list[dict[str, Any]], tz: ZoneInfo,
                    clock: Mapping[str, dayclock.ClockInfo] | None = None) -> dict[str, bytes]:
    """{relative path: bytes}: one ``.m3u`` per local day (display time zone) listing that day's verified
    originals on this drive in time order (owner request 2026-11-11), in the folder for people at the top
    of the drive, named by date and weekday (0.3.22). Quarantined (damaged) recordings and files without a
    start time are left out. Paths inside are relative to the playlist, with ``/`` separators; the text is
    ASCII. Entries: index entries or ledger rows with path, kind, start_utc, end_utc, duration_s.

    ``clock`` (0.3.30, :mod:`dayclock`): what is known about the recordings prepared for showing the date and
    time, by path. With it, recordings that follow each other without a break become one line of the day
    file, played through lists (also returned here) that make VLC show the date and time as a caption. A
    recording that is not in ``clock`` keeps its own line and plays as it always did. None: every day file
    is exactly as it was before 0.3.30."""
    days: dict[str, list[tuple[float, str, str, float]]] = {}
    spans: dict[str, tuple[str, str | None, str]] = {}    # path: local start, local end, zone
    seen: set[str] = set()
    for e in entries:
        if e.get("kind") != layout.KIND_ORIGINAL or not e.get("start_utc") or not e.get("path"):
            continue
        if e["path"] in seen:
            continue
        seen.add(e["path"])
        try:
            start = parse_iso_utc(e["start_utc"])
            end = parse_iso_utc(e["end_utc"]) if e.get("end_utc") else None
        except (TypeError, ValueError):
            continue
        a = to_local(start, tz)
        title = a.strftime("%H:%M:%S")
        if end is not None:
            title += "-" + to_local(end, tz).strftime("%H:%M:%S")
        title += f" {a.tzname()}"
        spans[e["path"]] = (a.strftime("%H:%M:%S"),
                            to_local(end, tz).strftime("%H:%M:%S") if end is not None else None, str(a.tzname()))
        dur = float(e.get("duration_s") or ((end - start) if end is not None else 0) or 0)
        days.setdefault(a.strftime("%Y-%m-%d"), []).append((start, e["path"], title, dur))
    out: dict[str, bytes] = {}
    pdir = layout.playlist_dir(camera_id)
    for day, items in sorted(days.items()):
        lines = ["#EXTM3U", f"#PLAYLIST:{layout.safe(camera_id)} {day} ({tz.key})"]
        ordered = sorted(items)
        groups = dayclock.group_stretches([(it, clock.get(it[1]) if clock else None) for it in ordered])
        for group in groups:
            (_start, path, title, dur), info = group[0]
            if info is None:
                lines.append(f"#EXTINF:{max(0, round(dur))},{camera_id} {day} {title}")
                lines.append(posixpath.relpath(path, pdir))
                continue
            master, lists = dayclock.stretch_files([(it[1], inf) for it, inf in group if inf is not None])
            out.update(lists)
            last = group[-1][0]
            if len(group) > 1:                              # from the first recording's start to the last one's end
                begin, _end, zone = spans[path]
                finish = spans[last[1]][1]
                title = f"{begin}-{finish} {zone}" if finish else f"{begin} {zone}"
            total = sum(it[3] for it, _inf in group)
            lines.append(f"#EXTINF:{max(0, round(total))},{camera_id} {day} {title}")
            lines.append(dayclock.VLC_OPTION)
            lines.append(posixpath.relpath(master, pdir))
        text = "\r\n".join(lines) + "\r\n"
        out[layout.playlist_rel_path(camera_id, day)] = text.encode("ascii", "replace")
    return out


def journal_line(verified_utc: str, camera_id: str, segment_id: str, kind: str, sha256: str, size: int,
                 path: str) -> str:
    return f"{verified_utc},{camera_id},{segment_id},{kind},{sha256},{size},{path}\n"


_UTC_AT_END = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


def parse_journal(data: bytes) -> list[dict[str, str]]:
    """Complete lines only (a torn last line without a newline is ignored).

    Hardening 2026-12-11 (review 2026-12-10): until then a line appended after an unclean unplug was glued
    onto the torn line (no newline between them), and both were skipped. Such a line is read from its end: the
    last six fields and the time at the end of the field before them. The torn part itself is never used."""
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    out = []
    n = len(JOURNAL_FIELDS)
    for ln in lines[1:-1]:   # skip header; the element after the last "\n" is incomplete or empty
        parts = ln.split(",")
        if len(parts) < n:
            continue
        head = ",".join(parts[:-(n - 1)])
        m = _UTC_AT_END.search(head)
        if m is None:
            continue
        rec = dict(zip(JOURNAL_FIELDS, [m.group(0), *parts[-(n - 1):]]))
        if len(rec["sha256"]) != 64 or not rec["size_bytes"].isdigit():
            continue
        out.append(rec)
    return out
