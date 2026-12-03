"""The date and time while a day is played back: a caption the player draws (0.3.30).

Field request 2026-12-02: the people who watch the recordings want a clear running date and time on the
picture, so they can note when something happens without looking it up in the file names. The camera's own
stamp was small and showed day and month only.

**Nothing is drawn into any video and no video is copied or re-made.** The day files on the archive drive
(``1 - Watch the recordings``) can be written so that VLC shows the time as a caption over the recordings
exactly as they are. The recordings stay as the camera sent them, hashed and chained as before; nothing here
reads or writes the recording log's evidence tables. What is added to the drive is small text files:

* per recording, a caption file (WebVTT, one line per second) and a list of where the recording's key pictures
  are (``.clock.json``);
* per stretch of recordings that follow each other without a break, three lists in the streaming-playlist
  format (HLS): which pieces of which recording to play, which caption files go with them, and one that
  names the other two. The day file points at that last one.

**Off unless switched on** (``[archive] day_clock``). Owner, 2026-12-02: a recorder that only stores the
camera's feed is easy to defend; one that also supplies times to the people watching is examined for how it
does that. Whether the office wants that is the office's decision.

Why this form (all measured 2026-12-02 with VLC 3.0.23):

* A caption file beside a recording does not work: with any subtitle file loaded VLC does not play these
  MPEG-TS recordings at all. As a caption track of an HLS list it works, and the day file can switch the
  track on (``#EXTVLCOPT:sub-track=0``), so the viewer chooses nothing. The V key hides it.
* The caption files are one folder below the lists (``layout.CLOCK_EACH``). Beside a list of the same name
  VLC picks the caption file up by itself as a second, untimed track that shows nothing, and that is the
  track ``sub-track=0`` then switches on.
* A whole one-hour recording as one HLS piece does not work: VLC loads the piece into memory (1.8 GB) and
  every jump lands on the start of the hour. Listed as byte ranges of about ten seconds, each beginning at
  a key picture, memory stays small (about 170 MB) and jumps land where they should. That is why each
  recording is read once here to find its key pictures.
* Playing across a restart of the recorder inside one list stops VLC, so each unbroken stretch is its own
  entry of the day file. The 33-bit time stamps of MPEG-TS start again every 26.5 hours of recording; VLC
  follows that correctly, inside a recording and from one to the next.

The time shown is the one in the recording log: the recording's start and end (UTC receipt time on the
recording computer), spread evenly over its pictures, shown in the display time zone. It is as accurate as
those times are (docs/03 section 4.5). The captions are tied to the recording's own time stamps, so a pause
in the camera's stream inside a recording does not shift what follows it. Where the recording log marks a
recording's times as uncertain (the computer's clock was changed during the run), or a recording's length
does not match its start and end, its captions end in "(approximate)".
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from zoneinfo import ZoneInfo

from . import layout

INFO_FORMAT = "sentinel-day-clock-1"
TS_PACKET = 188
PTS_WRAP_S = (1 << 33) / 90000.0    # MPEG-TS time stamps are 33 bits of 1/90000 s: 26.5 hours
MAX_PIECE_S = 60.0                  # key pictures further apart than this: no clock for the recording
MAX_SCALE_ERROR = 0.02              # clock time and media time may differ by this share before 1:1 is used
JOIN_TOLERANCE_S = 1.0              # recordings whose time stamps follow each other this closely are one stretch
PAT_NEAR, PAT_FAR = 512, 8192       # packets searched back from a key picture for the programme table
CUT_SLACK_S = 0.02                  # a key picture this much short of the asked length still ends a piece
                                    # (time stamps are fractions: 17.4 - 13.4 is a hair less than 4)
STDERR_TAIL = 600
POLL_S = 0.25
VLC_OPTION = "#EXTVLCOPT:sub-track=0"


class ClockError(RuntimeError):
    pass


class ClockAborted(Exception):
    pass


@dataclass(frozen=True)
class Scan:
    """What one read of a recording found (video stream only)."""
    first_pts_s: float              # earliest picture time stamp, as FFprobe gives it (can be negative)
    duration_s: float               # from the first picture to the end of the last
    frames: int
    keys: tuple[tuple[float, int], ...]     # (time stamp, byte position) of each key picture, in file order


@dataclass(frozen=True)
class Piece:
    duration_s: float
    offset: int
    length: int


@dataclass(frozen=True)
class ClockInfo:
    """What the day files need to know about one recording on the drive. Kept beside its caption file."""
    segment_id: str
    run_id: str
    seq: int
    first_pts_s: float
    duration_s: float
    size: int
    approximate: bool
    pieces: tuple[Piece, ...]

    def to_bytes(self) -> bytes:
        doc = {"format": INFO_FORMAT, "note": "Used by the day files to show the date and time. Not evidence.",
               "segment_id": self.segment_id, "run_id": self.run_id, "seq": self.seq,
               "first_pts_s": round(self.first_pts_s, 6), "duration_s": round(self.duration_s, 6), "size": self.size,
               "approximate": self.approximate,
               "pieces": [[round(p.duration_s, 6), p.offset, p.length] for p in self.pieces]}
        return (json.dumps(doc, separators=(",", ":")) + "\n").encode("ascii")

    @staticmethod
    def from_bytes(data: bytes) -> ClockInfo | None:
        """None for anything that is not a complete, consistent file of this format."""
        try:
            doc = json.loads(data.decode("ascii"))
            if doc.get("format") != INFO_FORMAT:
                return None
            pieces = tuple(Piece(float(d), int(o), int(n)) for d, o, n in doc["pieces"])
            info = ClockInfo(str(doc["segment_id"]), str(doc["run_id"]), int(doc["seq"]), float(doc["first_pts_s"]),
                             float(doc["duration_s"]), int(doc["size"]), bool(doc["approximate"]), pieces)
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        return info if pieces_ok(info.pieces, info.size) else None


def pieces_ok(pieces: Sequence[Piece], size: int) -> bool:
    """The pieces cover the file from its first byte to its last, in order, each of a sensible length."""
    at = 0
    for p in pieces:
        if p.offset != at or p.length <= 0 or not 0 < p.duration_s <= MAX_PIECE_S:
            return False
        at += p.length
    return bool(pieces) and at == size


# ------------------------------------------------------------------------------------- reading a recording
def probe_argv(ffprobe: str, src: str) -> list[str]:
    return [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,pos,flags",
            "-of", "compact=p=0:nk=0", src]


def parse_packets(lines: Any) -> Scan:
    """FFprobe's packet list (``pts_time=1.4|pos=564|flags=K__`` per line) to a :class:`Scan`."""
    first = last = None
    frames = 0
    keys: list[tuple[int, float]] = []
    for ln in lines:
        pts = pos = None
        key = False
        for field in ln.strip().split("|"):
            name, _, value = field.partition("=")
            if name == "pts_time":
                try:
                    pts = float(value)
                except ValueError:
                    pts = None
            elif name == "pos":
                try:
                    pos = int(value)
                except ValueError:
                    pos = None
            elif name == "flags":
                key = value.startswith("K")
        if pts is None or not math.isfinite(pts):
            continue
        frames += 1
        first = pts if first is None or pts < first else first
        last = pts if last is None or pts > last else last
        if key and pos is not None and pos >= 0:
            keys.append((pos, pts))
    if first is None or last is None or frames < 2:
        raise ClockError("no pictures with time stamps were found in the recording")
    keys.sort()
    interval = (last - first) / (frames - 1)
    return Scan(first, last - first + interval, frames, tuple((pts, pos) for pos, pts in keys))


def scan_recording(*, ffprobe: str, src: Path, work_dir: Path, should_abort: Callable[[], bool],
                   popen_kwargs: dict[str, Any] | None = None, timeout_s: float = 1800.0,
                   clock: Callable[[], float] = time.monotonic) -> Scan:
    """Read ``src`` once with FFprobe. Raises :class:`ClockAborted` or :class:`ClockError`."""
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path, err_path = work_dir / "packets.txt", work_dir / "ffprobe-stderr.txt"
    try:
        with open(out_path, "wb") as out, open(err_path, "wb") as err:
            try:
                proc = subprocess.Popen(probe_argv(ffprobe, str(src)), stdin=subprocess.DEVNULL, stdout=out,
                                        stderr=err, **(popen_kwargs or {}))
            except FileNotFoundError:
                raise ClockError(f"tool not found: {ffprobe}") from None
            began = clock()
            while True:
                try:
                    rc = proc.wait(POLL_S)
                    break
                except subprocess.TimeoutExpired:
                    pass
                stop = should_abort()
                if stop or clock() - began > timeout_s:
                    proc.kill()
                    try:
                        proc.wait(15)
                    except subprocess.TimeoutExpired:
                        pass
                    if stop:
                        raise ClockAborted()
                    raise ClockError(f"reading the recording took longer than {timeout_s:.0f} s")
        if rc != 0:
            tail = err_path.read_bytes().decode("utf-8", "replace").strip()[-STDERR_TAIL:]
            raise ClockError(f"FFprobe ended with {rc}: {tail}")
        with open(out_path, encoding="ascii", errors="replace") as fh:
            return parse_packets(fh)
    finally:
        for p in (out_path, err_path):
            try:
                os.unlink(p)
            except OSError:
                pass


def table_before(fh: BinaryIO, pos: int) -> int:
    """Where a piece that is to begin with the key picture at ``pos`` starts: at the programme table (PAT)
    written just before it, so a player that jumps there knows the streams before it meets the picture.
    Without one nearby: at the picture's own packet."""
    pos -= pos % TS_PACKET
    for reach in (PAT_NEAR, PAT_FAR):
        start = max(0, pos - reach * TS_PACKET)
        fh.seek(start)
        buf = fh.read(pos - start + TS_PACKET)
        for off in range(len(buf) - len(buf) % TS_PACKET - TS_PACKET, -1, -TS_PACKET):
            if buf[off] == 0x47 and buf[off + 1] & 0x40 and ((buf[off + 1] & 0x1F) << 8 | buf[off + 2]) == 0:
                return start + off
        if start == 0:
            break
    return pos


def cut_pieces(scan: Scan, src: Path, piece_s: float) -> tuple[Piece, ...]:
    """The recording as byte ranges of about ``piece_s`` seconds, each (after the first) beginning at a key
    picture. Raises :class:`ClockError` when the key pictures are too far apart for that."""
    size = src.stat().st_size
    cuts: list[tuple[float, int]] = [(scan.first_pts_s, 0)]
    with open(src, "rb") as fh:
        for pts, pos in scan.keys:
            if pts - cuts[-1][0] < piece_s - CUT_SLACK_S or pos <= cuts[-1][1]:
                continue
            at = table_before(fh, pos)
            if at <= cuts[-1][1] or at >= size:
                continue
            cuts.append((pts, at))
    end = scan.first_pts_s + scan.duration_s
    pieces = []
    for i, (pts, off) in enumerate(cuts):
        next_pts, next_off = cuts[i + 1] if i + 1 < len(cuts) else (end, size)
        pieces.append(Piece(next_pts - pts, off, next_off - off))
    if not pieces_ok(pieces, size):
        longest = max((p.duration_s for p in pieces), default=0.0)
        raise ClockError(f"the recording cannot be listed in short pieces (longest {longest:.0f} s, "
                         f"{len(scan.keys)} key pictures in {scan.duration_s:.0f} s)")
    return tuple(pieces)


# ------------------------------------------------------------------------------------- the captions
def stamp_text(epoch: float, tz: ZoneInfo) -> str:
    """``2026-12-02  14:03:27 EST``: date, time to the second, zone abbreviation (the UTC offset where the
    zone has no letters)."""
    from datetime import UTC, datetime

    t = datetime.fromtimestamp(epoch, tz=UTC).astimezone(tz)
    return f"{t.strftime('%Y-%m-%d')}  {t.strftime('%H:%M:%S')} {t.tzname() or t.strftime('%z')}"


def _vtt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def build_vtt(*, start_epoch: float, end_epoch: float, first_pts_s: float, media_duration_s: float, tz: ZoneInfo,
              approximate: bool = False) -> tuple[str, bool]:
    """The captions of one recording: one for every clock second from its start to its end. Returns the file's
    text and whether the times are approximate.

    Media time ``m`` (from the recording's first picture) shows clock time ``start + m * scale``, where
    ``scale`` is clock duration over media duration (the recorder corrects for camera clock drift, so the two
    differ slightly). If they differ by more than :data:`MAX_SCALE_ERROR`, something else is going on (a gap
    inside the file), and if the log's end is not after its start the times are wrong: 1:1 is used and the
    captions are marked approximate.

    ``X-TIMESTAMP-MAP`` ties caption time 0 to the recording's first picture, so a player places the captions
    by the recording's own time stamps and not by where the recording sits in a list."""
    clock = max(0.0, end_epoch - start_epoch)
    media = float(media_duration_s or 0.0)
    if media <= 0:
        media = clock
    scale = clock / media if media > 0 and clock > 0 else 1.0
    if abs(scale - 1.0) > MAX_SCALE_ERROR or (media > 0 and clock <= 0):
        scale, approximate = 1.0, True
    mark = " (approximate)" if approximate else ""
    out = ["WEBVTT", f"X-TIMESTAMP-MAP=MPEGTS:{int(round(first_pts_s * 90000)) % (1 << 33)},LOCAL:00:00:00.000", "",
           "NOTE Written by Sentinel for its day files. The date and time of each second, from the recording log.", ""]
    sec = math.floor(start_epoch)
    count = 0
    while count <= 6 * 3600:                   # a recording file is at most an hour; never loop on bad times
        m0 = max(0.0, (sec - start_epoch) / scale)
        m1 = min(media, (sec + 1 - start_epoch) / scale)
        if m0 >= media:
            break
        a, b = _vtt_time(m0), _vtt_time(m1)
        if a != b:                             # not a caption shorter than the file can say (rounding at the end)
            out += [f"{a} --> {b}", stamp_text(sec, tz) + mark, ""]
            count += 1
        sec += 1
    return "\n".join(out), approximate


# ------------------------------------------------------------------------------------- the day lists
def follows(prev: ClockInfo, nxt: ClockInfo) -> bool:
    """``nxt`` carries on where ``prev`` ends: the next file of the same run, its time stamps following on
    (also across the 26.5-hour point where they start again)."""
    if prev.run_id != nxt.run_id or nxt.seq != prev.seq + 1:
        return False
    step = (nxt.first_pts_s - (prev.first_pts_s + prev.duration_s)) % PTS_WRAP_S
    return min(step, PTS_WRAP_S - step) <= JOIN_TOLERANCE_S


def stretch_files(items: Sequence[tuple[str, ClockInfo]]) -> tuple[str, dict[str, bytes]]:
    """The three lists for one unbroken stretch of recordings. ``items``: (path of the original on the drive,
    its :class:`ClockInfo`), in order. Returns (path of the list a day file points at, {path: bytes}).
    All paths are relative to the top of the drive; the lists are named after the stretch's first recording."""
    first = items[0][0]
    master = layout.clock_rel_for(first, layout.CLOCK_MASTER)
    video = layout.clock_rel_for(first, layout.CLOCK_VIDEO)
    times = layout.clock_rel_for(first, layout.CLOCK_TIMES)
    assert master is not None and video is not None and times is not None
    here = posixpath.dirname(master)
    longest = max(p.duration_s for _path, info in items for p in info.pieces)
    v = ["#EXTM3U", "#EXT-X-VERSION:4", f"#EXT-X-TARGETDURATION:{math.ceil(longest)}", "#EXT-X-MEDIA-SEQUENCE:0",
         "#EXT-X-PLAYLIST-TYPE:VOD"]
    t = ["#EXTM3U", "#EXT-X-VERSION:3",
         f"#EXT-X-TARGETDURATION:{math.ceil(max(info.duration_s for _path, info in items))}",
         "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    total_bytes = total_s = 0.0
    for path, info in items:
        rel = posixpath.relpath(path, here)
        for p in info.pieces:
            v += [f"#EXTINF:{p.duration_s:.3f},", f"#EXT-X-BYTERANGE:{p.length}@{p.offset}", rel]
        vtt = layout.clock_rel_for(path, layout.CLOCK_VTT)
        assert vtt is not None
        t += [f"#EXTINF:{info.duration_s:.3f},", posixpath.relpath(vtt, here)]
        total_bytes += info.size
        total_s += info.duration_s
    v.append("#EXT-X-ENDLIST")
    t.append("#EXT-X-ENDLIST")
    rate = max(1, int(total_bytes * 8 / total_s)) if total_s > 0 else 1
    m = ["#EXTM3U",
         '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="clock",NAME="Date and time",DEFAULT=YES,AUTOSELECT=YES,FORCED=NO,'
         f'LANGUAGE="en",URI="{posixpath.basename(times)}"',
         f'#EXT-X-STREAM-INF:BANDWIDTH={rate},SUBTITLES="clock"', posixpath.basename(video)]
    enc = lambda lines: ("\n".join(lines) + "\n").encode("ascii")  # noqa: E731
    return master, {master: enc(m), video: enc(v), times: enc(t)}


def group_stretches(items: Sequence[tuple[Any, ClockInfo | None]]) -> list[list[tuple[Any, ClockInfo | None]]]:
    """Recordings in time order, split where one does not carry on from the one before. A recording without
    clock information is a group of its own (it is played as it always was, without the caption)."""
    groups: list[list[tuple[Any, ClockInfo | None]]] = []
    for item in items:
        info = item[1]
        prev = groups[-1][-1][1] if groups else None
        if info is not None and prev is not None and follows(prev, info):
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups
