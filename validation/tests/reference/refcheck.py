"""Compare a recording with what the reference camera sent.

    python refcheck.py DATASET --log sent.jsonl --ledger <data>/sentinel.db --recordings <recording folder>
                       [--out FOLDER] [--name NAME]
    python refcheck.py DATASET --log sent.jsonl --video seg_*.ts --sound aud_*.mka [--out FOLDER]

Independent of the recorder: the recording log is read with the standard library's sqlite3, read-only; the
video files (MPEG-TS) and sound files (Matroska) are read by code in this folder, written from the standards.
No FFmpeg and no Sentinel code is used. Nothing in the recording folder is written or changed.

What is checked (the criteria are in ACCEPTANCE_CRITERIA.md, written before the first run):

* Pictures. Every stored picture is split into its NAL units; the access unit delimiter the MPEG-TS writer
  adds is set aside; the picture's number is read from its counter; the remaining bytes must equal the bytes
  of that picture in the data set. Within a run the numbers must follow one another as the reference camera
  sent them on that connection: nothing missing, nothing twice, nothing out of order, nothing that was not
  sent. The time stamp of each picture must advance by exactly the pictures' spacing.
* Sound. The stored sound bytes must equal the reference signal at the place the second markers give, in
  whole packets, following one another as sent; each block's time stamp must advance by its length.
* Against the reference camera's log: what was sent before the first stored picture or sound packet of a run
  (start loss), after the last (in flight at the end), and in between but not stored (must be none).
* Times (with the recording log): the time Sentinel states for the first picture and the first sound of each
  file against the reference camera's clock when it was due, and sound against picture.
* Every fault the reference camera made is listed with the gaps the recording log holds near it.

Writes <out>/<name>.json (everything measured) and <out>/<name>.txt (the summary), and prints the summary.
Exit code 0: every criterion passed; 1: at least one failed; 2: the comparison could not be made.
"""

from __future__ import annotations

import argparse
import bisect
import json
import sqlite3
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refmka  # noqa: E402
import refsignal  # noqa: E402
import refvideo  # noqa: E402

TS = 188
PTS_WRAP = 1 << 33
KEEP = 20                      # how many examples of each kind of anomaly are kept in the report


# ------------------------------------------------------------------ ranges of whole numbers
def count_in(ranges: list[list[int]], lo: int, hi: int) -> int:
    return sum(max(0, min(b, hi) - max(a, lo) + 1) for a, b in ranges)


def minus(a: list[list[int]], b: list[list[int]]) -> list[list[int]]:
    """The numbers in ``a`` that are not in ``b`` (both sorted, disjoint)."""
    out = []
    for lo, hi in a:
        cur = lo
        for x, y in b:
            if y < cur or x > hi:
                continue
            if x > cur:
                out.append([cur, x - 1])
            cur = max(cur, y + 1)
            if cur > hi:
                break
        if cur <= hi:
            out.append([cur, hi])
    return out


def clip(ranges: list[list[int]], lo: int, hi: int) -> list[list[int]]:
    return [[max(a, lo), min(b, hi)] for a, b in ranges if b >= lo and a <= hi]


class Runs:
    """Numbers seen in order, kept as runs; notes what is not 'the next number'."""

    def __init__(self) -> None:
        self.ranges: list[list[int]] = []
        self.count = 0
        self.breaks: list[dict] = []
        self.backwards = 0
        self.last_where: str | None = None

    def add(self, n: int, where: str) -> None:
        self.count += 1
        before, self.last_where = self.last_where, where
        if self.ranges and self.ranges[-1][1] + 1 == n:
            self.ranges[-1][1] = n
            return
        if self.ranges:
            prev = self.ranges[-1][1]
            if n <= prev:
                self.backwards += 1
            if len(self.breaks) < KEEP * 10:
                self.breaks.append({"after": prev, "next": n, "step": n - prev, "where": where,
                                    "where_before": before})
        self.ranges.append([n, n])

    def sorted_ranges(self) -> list[list[int]]:
        out: list[list[int]] = []
        for a, b in sorted(self.ranges):
            if out and a <= out[-1][1] + 1:
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b])
        return out


# ------------------------------------------------------------------ the reference camera's log
def utc(s: str | None) -> float | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def iso(t: float | None) -> str | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class SendLog:
    def __init__(self, path: Path) -> None:
        self.start: dict = {}
        self.conns: dict[int, dict] = {}
        self.faults: list[dict] = []
        self.clock: list[tuple[float, float]] = []       # (seconds since the reference started, its wall clock)
        self.stopped = False
        for line in path.read_text("utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            e = r["e"]
            self.clock.append((r["ref_s"], r["t"]))
            if e == "start":
                if self.start:
                    raise SystemExit("the log holds more than one start; use one log per run of the reference camera")
                self.start = r
            elif e == "connect":
                self.conns[r["c"]] = {"c": r["c"], "peer": r["peer"], "connect_t": r["t"], "played": False,
                                      "picture_ranges": [], "sound_ranges": [], "closed": False}
            elif e == "play":
                self.conns[r["c"]].update(played=True, play_t=r["t"], play_ref_s=r["ref_s"],
                                          play_next_picture=r["next_picture"])
            elif e in ("sent", "close"):
                c = self.conns[r["c"]]
                c["picture_ranges"], c["sound_ranges"] = r["picture_ranges"], r["sound_ranges"]
                if e == "close":
                    c.update(closed=True, close_t=r["t"], why=r.get("why"))
            elif e in ("fault", "fault_end", "online"):
                self.faults.append(r)
            elif e == "stop":
                self.stopped = True
        if not self.start:
            raise SystemExit("the log holds no start record")
        self.clock.sort()
        self.fps = self.start["pictures_per_second"]

    def wall(self, ref_s: float) -> float:
        """The reference computer's clock at ``ref_s`` seconds after its start (from the nearest log record)."""
        i = bisect.bisect_right(self.clock, (ref_s, float("inf")))
        r, t = self.clock[max(0, min(len(self.clock) - 1, i - 1))]
        return t + (ref_s - r)

    def connection_for(self, kind: str, first: int, last: int) -> dict | None:
        best, best_n = None, 0
        for c in self.conns.values():
            n = count_in(c[kind], first, last)
            if n > best_n:
                best, best_n = c, n
        return best


# ------------------------------------------------------------------ MPEG-TS (ISO/IEC 13818-1), one video stream
def _pts(b: bytes) -> int:
    return (((b[0] >> 1) & 0x07) << 30) | (b[1] << 22) | ((b[2] >> 1) << 15) | (b[3] << 7) | (b[4] >> 1)


def ts_pictures(path: Path):  # noqa: ANN201
    """(pts, elementary-stream bytes) of every video PES in the file, read piece by piece."""
    pmt_pid = video_pid = -1
    cur: bytearray | None = None
    cur_pts: int | None = None
    with path.open("rb") as f:
        while True:
            buf = f.read(TS * 8192)
            if len(buf) < TS:
                break
            for i in range(0, len(buf) - TS + 1, TS):
                if buf[i] != 0x47:
                    raise ValueError(f"{path.name}: lost MPEG-TS sync")
                b1 = buf[i + 1]
                pid = ((b1 & 0x1F) << 8) | buf[i + 2]
                if pid != video_pid and pid != 0 and pid != pmt_pid:
                    continue
                afc = (buf[i + 3] >> 4) & 3
                off = i + 4
                if afc & 2:
                    off = i + 5 + buf[i + 4]
                end = i + TS
                if not afc & 1 or off >= end:
                    continue
                pusi = b1 & 0x40
                if pid == video_pid:
                    if pusi:
                        if cur is not None:
                            yield cur_pts, bytes(cur)
                        if buf[off:off + 3] != b"\x00\x00\x01":
                            raise ValueError(f"{path.name}: a picture does not start with a PES header")
                        cur_pts = _pts(buf[off + 9:off + 14]) if buf[off + 7] & 0x80 else None
                        cur = bytearray(buf[off + 9 + buf[off + 8]:end])
                    elif cur is not None:
                        cur += buf[off:end]
                elif pusi:
                    sec = buf[off + 1 + buf[off]:end]
                    slen = ((sec[1] & 0x0F) << 8) | sec[2]
                    if pid == 0:
                        body = sec[8:3 + slen - 4]
                        for j in range(0, len(body) - 3, 4):
                            if (body[j] << 8) | body[j + 1]:
                                pmt_pid = ((body[j + 2] & 0x1F) << 8) | body[j + 3]
                    elif video_pid < 0:
                        j = 12 + (((sec[10] & 0x0F) << 8) | sec[11])
                        while j < 3 + slen - 4:
                            if sec[j] == 0x1B:
                                video_pid = ((sec[j + 1] & 0x1F) << 8) | sec[j + 2]
                                break
                            j += 5 + (((sec[j + 3] & 0x0F) << 8) | sec[j + 4])
    if cur is not None:
        yield cur_pts, bytes(cur)


# ------------------------------------------------------------------ checks
class VideoCheck:
    def __init__(self, ref: refvideo.Reference) -> None:
        self.ref = ref
        self.tick = 90000 // ref.fps
        self.by_hash = {t["sha256"]: t["k"] for t in ref.truth["pictures"]}
        self.runs = Runs()
        self.equal = self.different = self.unknown = self.no_counter = self.no_pts = 0
        self.examples: list[dict] = []
        self.prev: tuple[int, int] | None = None           # (number, pts) of the picture before
        self.pts_off = 0                                   # pictures whose time stamp step is not the spacing
        self.pts_off_at_start = 0                          # ... of these, the first two pictures of a run
        self.first_file_of_run = True
        self.pts_worst = 0
        self.pts_examples: list[dict] = []
        self.extra_nal_types: dict[int, int] = {}
        self.files: list[dict] = []

    def file(self, path: Path, name: str) -> dict:
        info = {"file": name, "pictures": 0, "first": None, "last": None, "first_pts": None, "different": 0}
        last_bad: dict | None = None
        for pts, es in ts_pictures(path):
            nals = []
            for x in refvideo.nal_units(es):
                if refvideo.nal_type(x) == refvideo.NAL_AUD:
                    continue
                nals.append(x)
            n, rest = refvideo.split_counter(nals)
            info["pictures"] += 1
            last_bad = None
            if n is None:
                self.no_counter += 1
                k = self.by_hash.get(refvideo.au_sha256(rest))
                if k is None:
                    self.unknown += 1
                    last_bad = self._example(name, info["pictures"] - 1, None, "not a picture of the data set", rest, None)
                    continue
                self.equal += 1
                prev_n = self.prev[0] if self.prev else None
                loop = self.ref.loop                         # without a counter the number is known only in the loop
                n = k if prev_n is None else prev_n + 1 + ((k - (prev_n + 1)) % loop)
            else:
                want = self.ref.pictures[n % self.ref.loop]
                if rest == want:
                    self.equal += 1
                else:
                    self.different += 1
                    info["different"] += 1
                    last_bad = self._example(name, info["pictures"] - 1, n, "bytes differ", rest, want)
            self.runs.add(n, name)
            if info["first"] is None:
                info["first"], info["first_pts"] = n, pts
            info["last"] = n
            if pts is None:
                self.no_pts += 1
            elif self.prev is not None:
                step = (pts - self.prev[1]) % PTS_WRAP
                err = abs(step - (n - self.prev[0]) * self.tick)
                if err:
                    self.pts_off += 1
                    self.pts_off_at_start += info["pictures"] <= 3 and self.first_file_of_run
                    self.pts_worst = max(self.pts_worst, err)
                    if len(self.pts_examples) < KEEP:
                        self.pts_examples.append({"file": name, "picture": n, "before": self.prev[0],
                                                  "pts_step": step, "expected": (n - self.prev[0]) * self.tick})
            if pts is not None:
                self.prev = (n, pts)
        info["last_picture_differs"] = last_bad is not None       # a file cut off while its last picture was written
        self.first_file_of_run = False
        self.files.append(info)
        return info

    def _example(self, name: str, index: int, n: int | None, what: str, got: list[bytes],
                 want: list[bytes] | None) -> dict:
        ex = {"file": name, "index_in_file": index, "picture": n, "what": what,
              "stored_nal_types": [refvideo.nal_type(x) for x in got], "stored_bytes": sum(len(x) for x in got)}
        if want is not None:
            ex["sent_nal_types"] = [refvideo.nal_type(x) for x in want]
            ex["sent_bytes"] = sum(len(x) for x in want)
            ex["coded_slices_equal"] = [x for x in got if refvideo.is_vcl(x)] == [x for x in want if refvideo.is_vcl(x)]
            for x in got:
                if x not in want:
                    self.extra_nal_types[refvideo.nal_type(x)] = self.extra_nal_types.get(refvideo.nal_type(x), 0) + 1
        if len(self.examples) < KEEP:
            self.examples.append(ex)
        return ex

    def new_run(self) -> None:
        self.prev = None
        self.first_file_of_run = True


class SoundCheck:
    def __init__(self) -> None:
        self.signal = refsignal.Signal()
        self.runs = Runs()                       # in sound packets (640 bytes)
        self.bytes = self.equal_bytes = self.different_bytes = self.unplaced_bytes = 0
        self.not_whole_packets = 0
        self.examples: list[dict] = []
        self.prev_end_ms: float | None = None
        self.prev_packet: int | None = None      # the last packet of the block before, when it could be placed
        self.ts_off = 0
        self.ts_worst = 0.0
        self.left_out_places = 0                 # blocks that follow sound the reference camera left out
        self.left_out_exact = 0                  # ... whose time stamp steps by exactly what was left out
        self.formats: dict[str, int] = {}
        self.files: list[dict] = []

    def file(self, path: Path, name: str) -> dict:
        s = refmka.read_file(path)
        fmt = f"{s.codec_id} {s.bit_depth} bit {s.sample_rate:g} Hz {s.channels} ch" if s.sample_rate else str(s.codec_id)
        self.formats[fmt] = self.formats.get(fmt, 0) + 1
        info = {"file": name, "blocks": len(s.blocks), "bytes": 0, "first_packet": None, "last_packet": None,
                "first_ms": None, "truncated": s.truncated, "format": fmt}
        scale = s.timestamp_scale_ns / 1_000_000
        pos: int | None = None                   # where the next block is expected in the signal
        blocks = s.blocks
        for i, (ts, data) in enumerate(blocks):
            ms = ts * scale
            self.bytes += len(data)
            info["bytes"] += len(data)
            if pos is None or self.signal.read(pos, len(data)) != data:
                window = b"".join(d for _, d in blocks[i:i + 110])       # a little over two seconds
                found = refsignal.locate(window)
                if found is None or found < 0 or self.signal.read(found, len(data)) != data:
                    if pos is not None and found == pos:
                        self.different_bytes += len(data)
                        what = "bytes differ"
                    else:
                        self.unplaced_bytes += len(data)
                        what = "could not be placed in the reference sound"
                    if len(self.examples) < KEEP:
                        self.examples.append({"file": name, "block": i, "what": what, "bytes": len(data)})
                    if pos is not None:
                        pos += len(data)
                    self._stamp(ms, len(data), None, None)
                    continue
                pos = found
            self._stamp(ms, len(data), pos // refsignal.PACKET_BYTES,
                        (pos + len(data) - 1) // refsignal.PACKET_BYTES)
            self.equal_bytes += len(data)
            if pos % refsignal.PACKET_BYTES or len(data) % refsignal.PACKET_BYTES:
                self.not_whole_packets += 1
            for m in range(pos // refsignal.PACKET_BYTES, (pos + len(data) - 1) // refsignal.PACKET_BYTES + 1):
                self.runs.add(m, name)
                if info["first_packet"] is None:
                    info["first_packet"], info["first_ms"] = m, ms
                info["last_packet"] = m
            pos += len(data)
        self.files.append(info)
        return info

    def _stamp(self, ms: float, nbytes: int, first: int | None, last: int | None) -> None:
        """REF-S4 for one block. ``first``/``last``: its packets in the reference sound (None: not placed)."""
        if self.prev_end_ms is not None:
            left = first - self.prev_packet - 1 if first is not None and self.prev_packet is not None else 0
            err = abs(ms - self.prev_end_ms)
            if left > 0:                         # the reference camera left sound out before this block
                self.left_out_places += 1
                packet_ms = refsignal.PACKET_SAMPLES * 1000.0 / refsignal.RATE
                if abs(ms - self.prev_end_ms - left * packet_ms) <= 1.0:
                    self.left_out_exact += 1
            elif err > 1.0:
                self.ts_off += 1
                self.ts_worst = max(self.ts_worst, err)
        self.prev_end_ms = ms + nbytes * 1000.0 / refsignal.BYTES_PER_SECOND
        self.prev_packet = last

    def new_run(self) -> None:
        self.prev_end_ms = None
        self.prev_packet = None


# ------------------------------------------------------------------ the recording
def from_ledger(db: Path, root: Path, since: float, until: float) -> tuple[list[dict], list[dict]]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    runs = []
    for r in con.execute("SELECT run_id, launched_utc, ended_utc, end_reason, app_version, ffmpeg_version "
                         "FROM recording_runs ORDER BY launched_utc"):
        t0, t1 = utc(r["launched_utc"]), utc(r["ended_utc"])
        if t0 is None or t0 > until or (t1 is not None and t1 < since):
            continue
        run = dict(r)
        run["video"] = [dict(x) for x in con.execute(
            "SELECT seq, rel_path, state, start_utc, end_utc, duration_s, packet_count, warnings, sha256, "
            "stream_start_s, stream_end_s FROM segments WHERE run_id=? ORDER BY seq", (r["run_id"],))]
        try:
            run["sound"] = [dict(x) for x in con.execute(
                "SELECT seq, rel_path, state, start_utc, end_utc, codec, sample_rate, block_count, payload_bytes, "
                "warnings, stream_start_s, stream_end_s FROM audio_files WHERE run_id=? ORDER BY seq", (r["run_id"],))]
        except sqlite3.OperationalError:
            run["sound"] = []                      # a recording log from before native sound
        for f in run["video"] + run["sound"]:
            f["path"] = root / f["rel_path"]
        runs.append(run)
    gaps = [dict(x) for x in con.execute("SELECT kind, reason, start_utc, end_utc, duration_s FROM recording_gaps "
                                         "ORDER BY start_utc")]
    gaps = [g for g in gaps if (utc(g["start_utc"]) or 0) <= until and (utc(g["end_utc"]) or until) >= since]
    con.close()
    return runs, gaps


def summarize(values: list[float]) -> dict | None:
    if not values:
        return None
    return {"n": len(values), "min": round(min(values), 4), "median": round(statistics.median(values), 4),
            "max": round(max(values), 4)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compare a recording with what the reference camera sent")
    ap.add_argument("dataset", type=Path)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--ledger", type=Path)
    ap.add_argument("--recordings", type=Path)
    ap.add_argument("--video", type=Path, nargs="*", default=[])
    ap.add_argument("--sound", type=Path, nargs="*", default=[])
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--name", default="refcheck")
    ap.add_argument("--end-loss-seconds", type=float, default=0.5)
    ap.add_argument("--start-loss-seconds", type=float, default=0.0)
    ap.add_argument("--clock-tolerance-seconds", type=float, default=1.0,
                    help="how far the two computers' clocks may differ when a hole in the pictures is looked up "
                         "among the gaps of the recording log (a reported section; no criterion uses it)")
    a = ap.parse_args(argv)
    ref = refvideo.load_reference(a.dataset)
    log = SendLog(a.log)
    if log.start["dataset_sha256"] != ref.truth["video_sha256"]:
        print("the log was made with another data set")
        return 2
    fps = log.fps
    t_first, t_last = log.clock[0][1], log.clock[-1][1]
    if a.ledger:
        if not a.recordings:
            print("--ledger needs --recordings")
            return 2
        runs, gaps = from_ledger(a.ledger, a.recordings, t_first - 5, t_last + 120)
    else:
        runs = [{"run_id": "files", "video": [{"path": p, "rel_path": p.name} for p in sorted(a.video)],
                 "sound": [{"path": p, "rel_path": p.name} for p in sorted(a.sound)]}]
        gaps = []
    if not any(r["video"] or r["sound"] for r in runs):
        print("no recording from the time of the reference camera's log was found")
        return 2

    vc, sc = VideoCheck(ref), SoundCheck()
    packet_s = refsignal.PACKET_SAMPLES / refsignal.RATE
    report_runs, missing_files = [], []
    v_start, a_start, av = [], [], []
    a_first: list[float] = []
    a_late: list[float] = []
    stated: dict[str, dict] = {}                 # rel_path -> what the recording log states for the file
    v_total = {"start_loss": [], "end_loss": [], "not_stored": 0, "not_sent": 0}
    a_total = {"start_loss": [], "end_loss": [], "not_stored": 0, "not_sent": 0}
    for run in runs:
        vc.new_run()
        sc.new_run()
        v0, a0 = len(vc.runs.ranges), len(sc.runs.ranges)
        vfiles, afiles = [], []
        for f in run["video"]:
            stated[f["rel_path"]] = {"run_id": run["run_id"], "start_utc": f.get("start_utc"),
                                     "end_utc": f.get("end_utc")}
            if not f["path"].is_file():
                missing_files.append(f["rel_path"])
                continue
            info = vc.file(f["path"], f["rel_path"])
            info.update(state=f.get("state"), start_utc=f.get("start_utc"), log_packets=f.get("packet_count"))
            t = utc(f.get("start_utc"))
            if t is not None and info["first"] is not None:
                info["start_minus_reference_s"] = round(t - log.wall(info["first"] / fps), 4)
                v_start.append(info["start_minus_reference_s"])
            vfiles.append(info)
        for f in run["sound"]:
            if not f["path"].is_file():
                missing_files.append(f["rel_path"])
                continue
            info = sc.file(f["path"], f["rel_path"])
            info.update(state=f.get("state"), start_utc=f.get("start_utc"), log_bytes=f.get("payload_bytes"))
            t = utc(f.get("start_utc"))
            if t is not None and info["first_packet"] is not None:
                info["start_minus_reference_s"] = round(t - log.wall(info["first_packet"] * packet_s), 4)
                a_start.append(info["start_minus_reference_s"])
                if f.get("stream_start_s") is not None and info["first_ms"] is not None:
                    # The stated start is for the file's place on the run's timeline; the first sound in the file
                    # can be later than that by the file's own time stamps.
                    late = info["first_ms"] / 1000.0 - float(f["stream_start_s"])
                    info["first_sound_after_stated_start_s"] = round(late, 4)
                    a_first.append(round(info["start_minus_reference_s"] + late, 4))
                    a_late.append(info["first_sound_after_stated_start_s"])
            afiles.append(info)
        for vf, af in zip(vfiles, afiles):
            if "start_minus_reference_s" in vf and "start_minus_reference_s" in af:
                av.append(round(af["start_minus_reference_s"] - vf["start_minus_reference_s"], 4))
        rr = {"run_id": run["run_id"], "launched_utc": run.get("launched_utc"), "ended_utc": run.get("ended_utc"),
              "end_reason": run.get("end_reason"), "app_version": run.get("app_version"), "video_files": vfiles,
              "sound_files": afiles}
        for kind, runs_obj, start, total, unit_s in (("picture_ranges", vc.runs, v0, v_total, 1.0 / fps),
                                                     ("sound_ranges", sc.runs, a0, a_total, packet_s)):
            stored = Runs()
            stored.ranges = [list(r) for r in runs_obj.ranges[start:]]
            got = stored.sorted_ranges()
            key = "pictures" if kind == "picture_ranges" else "sound"
            if not got:
                rr[key] = None
                continue
            first, last = got[0][0], got[-1][1]
            conn = log.connection_for(kind, first, last)
            d = {"first": first, "last": last, "stored": sum(b - x + 1 for x, b in got), "stored_ranges": got[:KEEP]}
            if conn is None:
                d["connection"] = None
                total["not_sent"] += d["stored"]
            else:
                sent = conn[kind]
                not_stored = minus(clip(sent, first, last), got)
                not_sent = minus(got, sent)
                d.update(connection=conn["c"], connection_closed=conn["closed"], connection_end=conn.get("why"),
                         start_loss=count_in(sent, -1, first - 1), end_loss=count_in(sent, last + 1, 1 << 62),
                         sent_not_stored=sum(b - x + 1 for x, b in not_stored), sent_not_stored_ranges=not_stored[:KEEP],
                         stored_not_sent=sum(b - x + 1 for x, b in not_sent), stored_not_sent_ranges=not_sent[:KEEP])
                d["start_loss_s"], d["end_loss_s"] = round(d["start_loss"] * unit_s, 3), round(d["end_loss"] * unit_s, 3)
                total["start_loss"].append(d["start_loss_s"])
                total["end_loss"].append(d["end_loss_s"])
                total["not_stored"] += d["sent_not_stored"]
                total["not_sent"] += d["stored_not_sent"]
            rr[key] = d
        report_runs.append(rr)

    cut = sum(1 for f in vc.files if f["last_picture_differs"] and f.get("state") not in (None, "FINALIZED"))
    different = vc.different - cut
    v_stored, a_stored = vc.equal + vc.different + vc.unknown, sc.bytes
    crit = []

    def criterion(cid: str, text: str, ok: bool, measured: object) -> None:
        crit.append({"id": cid, "criterion": text, "pass": bool(ok), "measured": measured})

    if v_stored:
        criterion("REF-V1", "every stored picture has the coded bytes that were sent for its number (the picture "
                  "being written when a file was cut off is set aside)", different == 0 and vc.unknown == 0,
                  {"stored": v_stored, "equal": vc.equal, "different": different, "cut_off_last_pictures": cut,
                   "not_of_the_data_set": vc.unknown, "without_counter": vc.no_counter})
        criterion("REF-V2", "within each run the stored pictures are the pictures sent on its connection between "
                  "the first and the last stored one: none missing, none that was not sent, none twice or out of order",
                  v_total["not_stored"] == 0 and v_total["not_sent"] == 0 and vc.runs.backwards == 0,
                  {"sent_not_stored": v_total["not_stored"], "stored_not_sent": v_total["not_sent"],
                   "twice_or_out_of_order": vc.runs.backwards})
        criterion("REF-V3", f"start loss at most {a.start_loss_seconds} s; in flight at the end of a run at most "
                  f"{a.end_loss_seconds} s (a run ended by a fault of the reference camera: reported, not judged)",
                  all(x <= a.start_loss_seconds for x in v_total["start_loss"])
                  and all((r["pictures"] or {}).get("end_loss_s", 0) <= a.end_loss_seconds for r in report_runs
                          if not str((r["pictures"] or {}).get("connection_end", "")).startswith("fault")),
                  {"start_loss_s": v_total["start_loss"], "end_loss_s": v_total["end_loss"]})
        criterion("REF-V4", "each stored picture's time stamp is exactly its number's distance after the one before",
                  vc.pts_off == 0 and vc.no_pts == 0,
                  {"off": vc.pts_off, "of_these_among_the_first_two_pictures_of_a_run": vc.pts_off_at_start,
                   "worst_ticks_of_90kHz": vc.pts_worst, "without_time_stamp": vc.no_pts})
    if a_stored:
        criterion("REF-S1", "every stored sound byte equals the reference sound at its place, in whole packets",
                  sc.different_bytes == 0 and sc.unplaced_bytes == 0 and sc.not_whole_packets == 0,
                  {"stored_bytes": a_stored, "equal": sc.equal_bytes, "different": sc.different_bytes,
                   "not_placed": sc.unplaced_bytes, "blocks_not_whole_packets": sc.not_whole_packets,
                   "formats": sc.formats})
        criterion("REF-S2", "within each run the stored sound packets are the packets sent on its connection "
                  "between the first and the last stored one: none missing, none that was not sent, none twice or "
                  "out of order", a_total["not_stored"] == 0 and a_total["not_sent"] == 0 and sc.runs.backwards == 0,
                  {"sent_not_stored": a_total["not_stored"], "stored_not_sent": a_total["not_sent"],
                   "twice_or_out_of_order": sc.runs.backwards})
        criterion("REF-S3", f"start loss at most {a.start_loss_seconds} s; in flight at the end of a run at most "
                  f"{a.end_loss_seconds} s (a run ended by a fault of the reference camera: reported, not judged)",
                  all(x <= a.start_loss_seconds for x in a_total["start_loss"])
                  and all((r["sound"] or {}).get("end_loss_s", 0) <= a.end_loss_seconds for r in report_runs
                          if not str((r["sound"] or {}).get("connection_end", "")).startswith("fault")),
                  {"start_loss_s": a_total["start_loss"], "end_loss_s": a_total["end_loss"]})
        criterion("REF-S4", "each sound block's time stamp is within 1 ms of the end of the block before it, except "
                  "where the reference camera left sound out",
                  sc.ts_off == 0,
                  {"off": sc.ts_off, "worst_ms": round(sc.ts_worst, 3),
                   "places_where_sound_was_left_out": sc.left_out_places,
                   "of_these_the_time_stamp_steps_by_what_was_left_out": sc.left_out_exact})
    if missing_files:
        criterion("REF-F1", "every file the recording log lists for these runs is in the recording folder",
                  False, {"missing": missing_files[:KEEP], "count": len(missing_files)})

    holes = []
    tol = a.clock_tolerance_seconds
    for b in vc.runs.breaks:
        if b["step"] <= 1:
            continue
        t0, t1 = log.wall((b["after"] + 1) / fps), log.wall(b["next"] / fps)    # first and last+1 picture not stored
        before, after = stated.get(b.get("where_before") or "", {}), stated.get(b["where"], {})
        if before.get("run_id") != after.get("run_id"):
            place = "between two runs"
        elif b.get("where_before") != b["where"]:
            place = "between two files of one run"
        else:
            place = "inside a file"
        listed = [g for g in gaps if (utc(g["start_utc"]) or 0) <= t1 + tol
                  and (utc(g["end_utc"]) if g["end_utc"] else float("inf")) >= t0 - tol]
        holes.append({"pictures_not_stored": [b["after"] + 1, b["next"] - 1], "seconds": round((b["step"] - 1) / fps, 3),
                      "from_utc": iso(t0), "to_utc": iso(t1), "place": place,
                      "file_before": b.get("where_before"), "file_after": b["where"],
                      "stated_end_of_the_file_before": before.get("end_utc"),
                      "stated_start_of_the_file_after": after.get("start_utc"),
                      "listed_as_a_gap": bool(listed), "gaps": listed})
    faults = []
    for f in log.faults:
        near = [g for g in gaps if abs((utc(g["start_utc"]) or 0) - f["t"]) <= 60]
        faults.append({"what": f["e"] + (":" + f["kind"] if "kind" in f else ""), "utc": iso(f["t"]),
                       "seconds": f.get("seconds"), "picture": f.get("picture"), "sound_packet": f.get("sound_packet"),
                       "gaps_in_the_recording_log_within_60_s": near})
    report = {
        "what": "comparison of a recording with what the reference camera sent (validation/tests/reference)",
        "made_utc": iso(datetime.now(timezone.utc).timestamp()),
        "dataset": {"video_sha256": ref.truth["video_sha256"], "width": ref.truth["width"],
                    "height": ref.truth["height"], "pictures_per_second": fps, "loop_pictures": ref.loop},
        "reference_camera": {"started_utc": iso(log.start["t"]), "host": log.start["host"], "port": log.start["port"],
                             "counter": log.start["counter"], "login": log.start["login"],
                             "connections": len(log.conns), "stopped_normally": log.stopped,
                             "log_covers_s": round(log.clock[-1][0], 1)},
        "criteria": crit,
        "times": {"note": "Sentinel's stated start of a file minus the reference computer's clock when that file's "
                          "first picture or sound packet was due (seconds; includes the delay through the network and "
                          "the recorder, and the difference between the two computers' clocks)",
                  "video_file_start_minus_reference_s": summarize(v_start),
                  "sound_file_start_minus_reference_s": summarize(a_start),
                  "sound_minus_video_s": summarize(av),
                  "first_sound_in_a_file_after_its_stated_start_s": summarize(a_late),
                  "first_sound_in_a_file_by_its_own_time_stamps_minus_reference_s": summarize(a_first)},
        "pictures": {"stored": v_stored, "breaks": vc.runs.breaks[:KEEP], "examples_of_differences": vc.examples,
                     "time_stamp_examples": vc.pts_examples,
                     "nal_types_stored_but_not_sent": vc.extra_nal_types},
        "sound": {"stored_bytes": a_stored, "seconds": round(a_stored / refsignal.BYTES_PER_SECOND, 3),
                  "breaks": sc.runs.breaks[:KEEP], "examples_of_differences": sc.examples},
        "holes_in_the_stored_pictures": holes,
        "faults": faults, "gaps_in_the_recording_log": gaps, "runs": report_runs,
    }
    ok = all(c["pass"] for c in crit)
    lines = [f"Reference comparison: {a.name}",
             f"data set {ref.truth['width']}x{ref.truth['height']} at {fps} pictures a second, "
             f"SHA-256 {ref.truth['video_sha256'][:16]}...",
             f"reference camera started {iso(log.start['t'])}, log covers {log.clock[-1][0]:.0f} s, "
             f"{len(log.conns)} connections, {len(log.faults)} fault records",
             f"recording: {len(runs)} runs, {len(vc.files)} video files, {len(sc.files)} sound files, "
             f"{v_stored} pictures, {a_stored / refsignal.BYTES_PER_SECOND:.1f} s of sound", ""]
    for c in crit:
        lines.append(f"{'PASS' if c['pass'] else 'FAIL'}  {c['id']}  {c['criterion']}")
        lines.append(f"      {json.dumps(c['measured'])}")
    if holes:
        lines += ["", "Holes in the stored pictures (reported, not judged; a hole is pictures the reference camera "
                  "did not send, or sent while nothing was recording):"]
        for h in holes:
            lines.append(f"  {h['seconds']:8.3f} s  {h['from_utc']}  {h['place']:<29} "
                         f"{'listed as a gap' if h['listed_as_a_gap'] else 'NOT LISTED AS A GAP in the recording log'}")
    lines += ["", "Times (reported, not judged): " + json.dumps(report["times"], indent=1), "",
              f"RESULT: {'PASS' if ok else 'FAIL'} ({sum(c['pass'] for c in crit)} of {len(crit)} criteria)"]
    text = "\n".join(lines)
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / f"{a.name}.json").write_text(json.dumps(report, indent=1, default=str), "utf-8")
        (a.out / f"{a.name}.txt").write_text(text + "\n", "utf-8")
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
