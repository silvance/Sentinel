"""The date and time while a day is played from the archive drive (0.3.30, sentinel/archive/dayclock.py): the
day files are written so that VLC shows the time as a caption over the unchanged recordings. Off unless
switched on. These tests need no FFmpeg (the read of a recording is replaced); the one that really reads
recordings is tests/integration/test_day_clock_ffprobe.py."""

from __future__ import annotations

import io
import json
import os
import posixpath
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from archive_helpers import FaultyIO, SwitchLocator, check_drive, drain, make_drive
from conftest import make_config
from sentinel.archive import dayclock, layout
from sentinel.archive import index as idx
from sentinel.archive.dayclock import ClockInfo, Piece, Scan
from sentinel.archive.io import ArchiveIO
from sentinel.archive.worker import ArchiveWorker
from sentinel.config import ArchiveConfig, ConfigError
from sentinel.db import Ledger
from test_archive_return import OneBay, _request, _result, _to_office_and_back
from test_archive_units import Env
from tools.archive_bench import add_synthetic_run

NY = ZoneInfo("America/New_York")
T = datetime(2026, 12, 2, 19, 3, 27, tzinfo=UTC).timestamp()          # 14:03:27 EST
T0 = datetime(2026, 12, 2, 14, 0, 0, tzinfo=UTC).timestamp()          # 09:00:00 EST
WRAP = dayclock.PTS_WRAP_S
# The interpreter itself: in a virtual environment on Windows sys.executable is a small starter whose child
# would outlive a kill and keep the output files open.
PYTHON = getattr(sys, "_base_executable", None) or sys.executable
CLOCK_FOLDER = "Date and time (used by the day files)"
UTC_ZONE = ZoneInfo("UTC")                # the worker tests use the test configuration's display time zone


# ------------------------------------------------------------------ the text of a caption
def test_stamp_text_is_date_time_and_zone() -> None:
    assert dayclock.stamp_text(T, NY) == "2026-12-02  14:03:27 EST"
    summer = datetime(2026, 7, 4, 16, 0, 0, tzinfo=UTC).timestamp()
    assert dayclock.stamp_text(summer, NY) == "2026-07-04  12:00:00 EDT"
    assert dayclock.stamp_text(T, ZoneInfo("UTC")) == "2026-12-02  19:03:27 UTC"
    assert dayclock.stamp_text(T + 0.9, NY) == "2026-12-02  14:03:27 EST"          # never rounded up


# ------------------------------------------------------------------ reading FFprobe's packet list
def test_the_packet_list_gives_first_time_length_and_key_pictures() -> None:
    lines = ["pts_time=1.433333|pos=564|flags=K__\n",
             "pts_time=1.500000|pos=9024|flags=___\n",
             "pts_time=N/A|pos=100|flags=K__\n",                 # no time stamp: not a picture to count
             "pts_time=1.466667|pos=5076|flags=___\n",           # pictures are not stored in the order shown
             "pts_time=3.433333|pos=188000|flags=K__\n",
             "pts_time=2.000000|pos=N/A|flags=K__\n",            # a key picture without a position is no cut point
             "\n", "garbage\n"]
    scan = dayclock.parse_packets(lines)
    assert scan.frames == 5 and scan.first_pts_s == 1.433333
    assert scan.duration_s == pytest.approx(2.0 + 2.0 / 4)       # to the end of the last picture
    assert scan.keys == ((1.433333, 564), (3.433333, 188000))


def test_key_pictures_are_in_file_order_and_times_may_be_negative() -> None:
    scan = dayclock.parse_packets(["pts_time=-40.0|pos=9400|flags=K__", "pts_time=-42.0|pos=0|flags=K_",
                                   "pts_time=-41.0|pos=3760|flags=__"])
    assert scan.first_pts_s == -42.0 and scan.keys == ((-42.0, 0), (-40.0, 9400))


@pytest.mark.parametrize("lines", [[], ["pts_time=1.0|pos=0|flags=K__"], ["pts_time=N/A|pos=0|flags=K__"] * 5])
def test_a_file_without_pictures_is_refused(lines: list[str]) -> None:
    with pytest.raises(dayclock.ClockError, match="no pictures"):
        dayclock.parse_packets(lines)


def test_ffprobe_is_asked_for_the_video_packets_only() -> None:
    argv = dayclock.probe_argv("ffprobe.exe", "x.ts")
    assert argv[0] == "ffprobe.exe" and argv[-1] == "x.ts"
    assert argv[argv.index("-select_streams") + 1] == "v:0"
    assert argv[argv.index("-show_entries") + 1] == "packet=pts_time,pos,flags"


def _run_scan(tmp_path: Path, **kw: Any) -> Scan:
    args: dict[str, Any] = dict(ffprobe="ffprobe", src=tmp_path / "x.ts", work_dir=tmp_path / "work",
                                should_abort=lambda: False)
    args.update(kw)
    return dayclock.scan_recording(**args)


def test_reading_a_recording_parses_what_the_tool_prints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code = "print('pts_time=0.5|pos=0|flags=K__'); print('pts_time=1.0|pos=1880|flags=___')"
    monkeypatch.setattr(dayclock, "probe_argv", lambda ffprobe, src: [PYTHON, "-c", code])
    scan = _run_scan(tmp_path)
    assert (scan.first_pts_s, scan.duration_s, scan.frames, scan.keys) == (0.5, 1.0, 2, ((0.5, 0),))
    assert list((tmp_path / "work").iterdir()) == []                    # nothing is left behind


def test_a_tool_that_is_missing_or_fails_is_an_error_with_its_words(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(dayclock.ClockError, match="tool not found"):
        _run_scan(tmp_path, ffprobe=str(tmp_path / "no-such-tool.exe"))
    code = "import sys; sys.stderr.write('Invalid data found when processing input'); sys.exit(3)"
    monkeypatch.setattr(dayclock, "probe_argv", lambda ffprobe, src: [PYTHON, "-c", code])
    with pytest.raises(dayclock.ClockError, match="ended with 3: Invalid data found"):
        _run_scan(tmp_path)
    assert list((tmp_path / "work").iterdir()) == []


def test_reading_stops_at_once_when_asked_and_after_too_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dayclock, "probe_argv", lambda ffprobe, src: [PYTHON, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(dayclock, "POLL_S", 0.05)
    with pytest.raises(dayclock.ClockAborted):
        _run_scan(tmp_path, should_abort=lambda: True)
    ticks = iter(range(0, 100000, 1000))
    with pytest.raises(dayclock.ClockError, match="longer than 1800 s"):
        _run_scan(tmp_path, clock=lambda: float(next(ticks)))
    assert list((tmp_path / "work").iterdir()) == []


# ------------------------------------------------------------------ cutting a recording into pieces
def _ts(packets: int, tables: set[int] | range) -> bytes:
    """An MPEG-TS-shaped file: 188-byte packets, a programme table (PID 0, start of a unit) where asked."""
    tables = set(tables)
    out = bytearray()
    for i in range(packets):
        pid = 0 if i in tables else 0x100
        out += bytes([0x47, 0x40 | pid >> 8, pid & 0xFF, 0x10]) + bytes([1 + i % 200]) * 184
    return bytes(out)


def test_a_piece_begins_at_the_programme_table_before_its_key_picture() -> None:
    fh = io.BytesIO(_ts(9001, {0, 100, 200}))
    assert dayclock.table_before(fh, 205 * 188 + 7) == 200 * 188        # the nearest one before it
    assert dayclock.table_before(fh, 200 * 188) == 200 * 188            # the picture's own packet
    assert dayclock.table_before(fh, 150 * 188) == 100 * 188
    assert dayclock.table_before(fh, 5000 * 188) == 200 * 188           # further back than usual: still found
    assert dayclock.table_before(fh, 9000 * 188 + 20) == 9000 * 188     # none within reach: the picture's packet
    assert dayclock.table_before(io.BytesIO(_ts(60, set())), 50 * 188 + 3) == 50 * 188


def test_a_recording_is_listed_in_pieces_of_about_the_asked_length(tmp_path: Path) -> None:
    src = tmp_path / "x.ts"
    src.write_bytes(_ts(1000, range(0, 1000, 10)))
    keys = tuple((2.0 + 2 * k, (25 * k + 3) * 188) for k in range(20))  # a key picture every 2 s
    scan = Scan(2.0, 40.0, 1000, keys)
    pieces = dayclock.cut_pieces(scan, src, 10.0)
    assert pieces == (Piece(10.0, 0, 120 * 188), Piece(10.0, 120 * 188, 130 * 188), Piece(10.0, 250 * 188, 120 * 188),
                      Piece(10.0, 370 * 188, 630 * 188))
    assert dayclock.pieces_ok(pieces, 1000 * 188)
    data = src.read_bytes()
    for p in pieces:                                                    # every piece starts with a programme table
        assert data[p.offset] == 0x47 and data[p.offset + 1] == 0x40 and data[p.offset + 2] == 0
    assert len(dayclock.cut_pieces(scan, src, 4.0)) == 10
    assert dayclock.cut_pieces(scan, src, 30.0) == (Piece(30.0, 0, 370 * 188), Piece(10.0, 370 * 188, 630 * 188))


def test_key_pictures_too_far_apart_mean_no_clock_for_that_recording(tmp_path: Path) -> None:
    src = tmp_path / "x.ts"
    src.write_bytes(_ts(1000, {0}))
    with pytest.raises(dayclock.ClockError, match="cannot be listed in short pieces"):
        dayclock.cut_pieces(Scan(0.0, 200.0, 5000, ((0.0, 0),)), src, 10.0)
    # ... and a piece of exactly a minute is still accepted
    assert len(dayclock.cut_pieces(Scan(0.0, 60.0, 1500, ((0.0, 0),)), src, 10.0)) == 1


def test_pieces_must_cover_the_file_exactly() -> None:
    ok = (Piece(10.0, 0, 100), Piece(9.5, 100, 50))
    assert dayclock.pieces_ok(ok, 150)
    assert not dayclock.pieces_ok(ok, 151)                              # the end of the file is missing
    assert not dayclock.pieces_ok((Piece(10.0, 0, 100), Piece(9.5, 101, 49)), 150)      # a hole
    assert not dayclock.pieces_ok((Piece(10.0, 0, 100), Piece(0.0, 100, 50)), 150)
    assert not dayclock.pieces_ok((Piece(60.5, 0, 150),), 150)
    assert not dayclock.pieces_ok((), 0)


# ------------------------------------------------------------------ the captions of one recording
def _cues(text: str) -> list[tuple[str, str, str]]:
    lines = text.split("\n")
    return [(ln.split(" --> ")[0], ln.split(" --> ")[1], lines[i + 1]) for i, ln in enumerate(lines) if " --> " in ln]


def _vtt(**kw: Any) -> tuple[str, bool]:
    base: dict[str, Any] = dict(start_epoch=T + 0.4, end_epoch=T + 10.4, first_pts_s=1.4, media_duration_s=10.0, tz=NY)
    base.update(kw)
    return dayclock.build_vtt(**base)


def _seconds(stamp: str) -> float:
    h, m, s = stamp.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def test_one_caption_per_clock_second_covering_the_whole_recording() -> None:
    text, approximate = _vtt()
    assert not approximate
    head = text.split("\n")
    assert head[0] == "WEBVTT" and head[1] == "X-TIMESTAMP-MAP=MPEGTS:126000,LOCAL:00:00:00.000" and head[2] == ""
    assert head[3].startswith("NOTE Written by Sentinel")
    cues = _cues(text)
    assert len(cues) == 11
    assert cues[0] == ("00:00:00.000", "00:00:00.600", "2026-12-02  14:03:27 EST")      # the rest of the first second
    assert cues[1] == ("00:00:00.600", "00:00:01.600", "2026-12-02  14:03:28 EST")
    assert cues[-1] == ("00:00:09.600", "00:00:10.000", "2026-12-02  14:03:37 EST")
    for (_a, end, _t), (start, _b, _u) in zip(cues, cues[1:]):          # no hole and no overlap
        assert end == start
    text.encode("ascii")
    assert text.endswith("\n")


def test_recording_time_and_clock_time_that_differ_slightly_are_spread_evenly() -> None:
    """The recorder corrects the camera's clock drift, so an hour by the clock is not exactly an hour of
    pictures. The captions are spread over the pictures there are."""
    text, approximate = _vtt(start_epoch=T0, end_epoch=T0 + 3600.0, media_duration_s=3599.0)
    cues = _cues(text)
    assert not approximate and len(cues) == 3600
    assert cues[0][0] == "00:00:00.000" and cues[-1][1] == "00:59:59.000"
    assert cues[1800][0] == "00:29:59.500" and cues[1800][2] == "2026-12-02  09:30:00 EST"
    assert cues[-1][2] == "2026-12-02  09:59:59 EST"


def test_a_recording_much_shorter_than_its_times_is_marked_approximate() -> None:
    text, approximate = _vtt(start_epoch=T0, end_epoch=T0 + 3600.0, media_duration_s=3000.0)
    cues = _cues(text)
    assert approximate and len(cues) == 3000
    assert all(c[2].endswith(" (approximate)") for c in cues)
    assert cues[-1][2] == "2026-12-02  09:49:59 EST (approximate)"      # one second of pictures per second shown
    assert _seconds(cues[-1][1]) == 3000.0


def test_times_the_recording_log_marks_uncertain_are_marked_approximate() -> None:
    text, approximate = _vtt(approximate=True)
    assert approximate and all(c[2].endswith(" EST (approximate)") for c in _cues(text))


@pytest.mark.parametrize(("first", "want"), [
    (0.0, 0), (1.4, 126000), (95443.0, 8589870000), (WRAP - 42.3, 8589934592 - 3807000),
    (-42.3, 8589934592 - 3807000),           # FFprobe gives the file that holds the 26.5-hour point a negative start
    (WRAP, 0)])
def test_the_captions_are_tied_to_the_recordings_own_time_stamps(first: float, want: int) -> None:
    text, _ = _vtt(first_pts_s=first)
    line = text.split("\n")[1]
    assert line == f"X-TIMESTAMP-MAP=MPEGTS:{want},LOCAL:00:00:00.000" and 0 <= want < 1 << 33


def test_the_hour_that_comes_twice_in_autumn_is_told_apart_by_the_zone() -> None:
    start = datetime(2026, 11, 1, 5, 59, 58, tzinfo=UTC).timestamp()
    text, _ = _vtt(start_epoch=start, end_epoch=start + 4, media_duration_s=4.0)
    assert [c[2] for c in _cues(text)] == ["2026-11-01  01:59:58 EDT", "2026-11-01  01:59:59 EDT",
                                           "2026-11-01  01:00:00 EST", "2026-11-01  01:00:01 EST"]


def test_missing_or_wrong_lengths_do_not_break_the_captions() -> None:
    text, approximate = _vtt(media_duration_s=0.0)                      # length unknown: the clock length is used
    assert not approximate and len(_cues(text)) == 11
    text, approximate = _vtt(end_epoch=T - 5)                           # the log's end is before its start
    cues = _cues(text)
    assert approximate and len(cues) == 11 and cues[0][2] == "2026-12-02  14:03:27 EST (approximate)"
    text, _ = _vtt(end_epoch=T - 5, media_duration_s=0.0)               # nothing to go by: no captions, no error
    assert _cues(text) == [] and text.startswith("WEBVTT\n")


# ------------------------------------------------------------------ what is kept per recording
def _info(run: str = "r1", seq: int = 0, first: float = 1.4, dur: float = 20.0, size: int = 3760,
          sid: str | None = None, approximate: bool = False) -> ClockInfo:
    half = size // 2
    return ClockInfo(sid or f"{run}-{seq}", run, seq, first, dur, size, approximate,
                     (Piece(dur / 2, 0, half), Piece(dur / 2, half, size - half)))


def test_the_kept_information_reads_back_and_says_what_it_is() -> None:
    info = _info(approximate=True)
    data = info.to_bytes()
    assert ClockInfo.from_bytes(data) == info
    doc = json.loads(data)
    assert doc["format"] == "sentinel-day-clock-1" and "Not evidence" in doc["note"]
    assert doc["pieces"] == [[10.0, 0, 1880], [10.0, 1880, 1880]]


def test_incomplete_or_foreign_information_is_not_used() -> None:
    good = json.loads(_info().to_bytes())
    for change in ({"format": "something-else"}, {"size": 3761}, {"pieces": []}, {"pieces": [[10.0, 0, 1880]]},
                   {"pieces": [[70.0, 0, 3760]]}, {"pieces": "x"}, {"seq": "first"}, {"first_pts_s": None}):
        assert ClockInfo.from_bytes(json.dumps({**good, **change}).encode()) is None, change
    missing = dict(good)
    del missing["run_id"]
    for data in (b"", b"{", b"[]", b"\xff\xfe", json.dumps(missing).encode(), _info().to_bytes()[:-40]):
        assert ClockInfo.from_bytes(data) is None, data


# ------------------------------------------------------------------ which recordings play as one stretch
def test_recordings_follow_on_only_inside_one_run_with_time_stamps_that_carry_on() -> None:
    a = _info("r1", 0, 1.4, 3600.0)
    assert dayclock.follows(a, _info("r1", 1, 3601.4, 3600.0))
    assert dayclock.follows(a, _info("r1", 1, 3602.3, 3600.0))          # within a second
    assert dayclock.follows(a, _info("r1", 1, 3600.6, 3600.0))
    assert not dayclock.follows(a, _info("r1", 1, 3603.0, 3600.0))      # pictures are missing in between
    assert not dayclock.follows(a, _info("r2", 1, 3601.4, 3600.0))      # the recorder was started again
    assert not dayclock.follows(a, _info("r1", 2, 3601.4, 3600.0))      # a recording in between is not here
    assert not dayclock.follows(a, _info("r1", 0, 3601.4, 3600.0))


def test_recordings_follow_on_across_the_point_where_time_stamps_start_again() -> None:
    before = _info("r1", 26, WRAP - 102.3, 60.0)
    holds_it = _info("r1", 27, -42.3, 60.0)                             # as FFprobe reports that file
    after = _info("r1", 28, 17.7, 60.0)
    assert dayclock.follows(before, holds_it) and dayclock.follows(holds_it, after)
    assert dayclock.follows(_info("r1", 27, WRAP - 42.3, 60.0), after)
    assert not dayclock.follows(holds_it, _info("r1", 28, 30.0, 60.0))


def test_a_day_is_split_into_stretches_where_a_recording_does_not_follow_on() -> None:
    a, b = _info("r1", 0, 1.4, 20.0), _info("r1", 1, 21.4, 20.0)
    c, d = _info("r2", 0, 1.4, 20.0), _info("r2", 1, 21.4, 20.0)
    late = _info("r2", 2, 41.4, 20.0)
    groups = dayclock.group_stretches([("a", a), ("b", b), ("x", None), ("c", c), ("d", d), ("y", None), ("e", late)])
    assert [[name for name, _i in g] for g in groups] == [["a", "b"], ["x"], ["c", "d"], ["y"], ["e"]]
    assert dayclock.group_stretches([]) == []


# ------------------------------------------------------------------ where the files go
ORIG = "Sentinel/CAM01/2026-12-02/140000Z_150000Z_ab12cd34.ts"


def test_where_the_date_and_time_files_of_a_recording_go() -> None:
    day = f"1 - Watch the recordings/{CLOCK_FOLDER}/CAM01/2026-12-02"
    name = "140000Z_150000Z_ab12cd34"
    assert layout.clock_rel_for(ORIG, layout.CLOCK_MASTER) == f"{day}/{name}.m3u8"
    assert layout.clock_rel_for(ORIG, layout.CLOCK_VIDEO) == f"{day}/{name}.video.m3u8"
    assert layout.clock_rel_for(ORIG, layout.CLOCK_TIMES) == f"{day}/{name}.times.m3u8"
    assert layout.clock_rel_for(ORIG, layout.CLOCK_VTT) == f"{day}/times/{name}.vtt"
    assert layout.clock_rel_for(ORIG, layout.CLOCK_INFO) == f"{day}/times/{name}.clock.json"
    assert layout.clock_rel_for(ORIG.replace("/", "\\"), layout.CLOCK_VTT) == f"{day}/times/{name}.vtt"
    assert day.startswith(layout.clock_dir("CAM01") + "/")
    for not_an_original in ("Sentinel/CAM01/Quarantine/2026-12-02/140000Z_150000Z_ab12cd34.ts",
                            "Sentinel/CAM01/Fingerprints/2026-12-02/140000Z_150000Z_ab12cd34.framehash.txt",
                            "Sentinel/CAM01/Quarantine/x.ts", "Sentinel/CAM01/INDEX/SHA256SUMS.txt",
                            "Other/CAM01/2026-12-02/x.ts", "x.ts", ""):
        assert layout.clock_rel_for(not_an_original, layout.CLOCK_VTT) is None, not_an_original


def test_no_caption_file_lies_beside_a_list_vlc_plays() -> None:
    """Measured 2026-12-02 with VLC 3.0.23: a .vtt of the same name beside the list it plays is picked up by
    VLC itself as one more caption track, ahead of the real one, and shows nothing; the day file then switches
    that one on. So the caption files are one folder down, in a folder VLC does not search."""
    master = layout.clock_rel_for(ORIG, layout.CLOCK_MASTER)
    vtt = layout.clock_rel_for(ORIG, layout.CLOCK_VTT)
    assert master is not None and vtt is not None
    assert posixpath.dirname(vtt) != posixpath.dirname(master)
    assert posixpath.basename(posixpath.dirname(vtt)).lower() not in ("subtitles", "subs")


def test_the_office_check_does_not_take_these_files_for_recordings() -> None:
    """docs/10 step 5 reports every *.ts and *.framehash.txt that no SHA256SUMS lists as NOT LISTED, and the
    drive is then not returned. These files are listed nowhere, so they must be neither."""
    for suffix in (layout.CLOCK_VTT, layout.CLOCK_INFO, layout.CLOCK_MASTER, layout.CLOCK_VIDEO, layout.CLOCK_TIMES):
        rel = layout.clock_rel_for(ORIG, suffix)
        assert rel is not None and not rel.endswith(".ts") and not rel.endswith(layout.FRAMEHASH_SUFFIX)


# ------------------------------------------------------------------ the lists of one stretch
def test_the_lists_of_a_stretch_point_at_the_unchanged_recordings() -> None:
    p1 = "Sentinel/CAM01/2026-12-02/140000Z_140020Z_aaaaaaaa.ts"
    p2 = "Sentinel/CAM01/2026-12-02/140020Z_140040Z_bbbbbbbb.ts"
    a, b = _info("r1", 0, 1.4, 20.0, size=3760), _info("r1", 1, 21.4, 20.0, size=5640)
    master, files = dayclock.stretch_files([(p1, a), (p2, b)])
    day = f"1 - Watch the recordings/{CLOCK_FOLDER}/CAM01/2026-12-02"
    assert master == f"{day}/140000Z_140020Z_aaaaaaaa.m3u8"             # named after the first recording
    assert sorted(files) == [master, master[:-5] + ".times.m3u8", master[:-5] + ".video.m3u8"]
    m = files[master].decode("ascii").splitlines()
    assert m[0] == "#EXTM3U"
    assert m[1] == ('#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="clock",NAME="Date and time",DEFAULT=YES,AUTOSELECT=YES,'
                    'FORCED=NO,LANGUAGE="en",URI="140000Z_140020Z_aaaaaaaa.times.m3u8"')
    assert m[2] == f'#EXT-X-STREAM-INF:BANDWIDTH={(3760 + 5640) * 8 // 40},SUBTITLES="clock"'
    assert m[3] == "140000Z_140020Z_aaaaaaaa.video.m3u8"
    up = "../../../../Sentinel/CAM01/2026-12-02"
    assert files[master[:-5] + ".video.m3u8"].decode("ascii").splitlines() == [
        "#EXTM3U", "#EXT-X-VERSION:4", "#EXT-X-TARGETDURATION:10", "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD",
        "#EXTINF:10.000,", "#EXT-X-BYTERANGE:1880@0", f"{up}/140000Z_140020Z_aaaaaaaa.ts",
        "#EXTINF:10.000,", "#EXT-X-BYTERANGE:1880@1880", f"{up}/140000Z_140020Z_aaaaaaaa.ts",
        "#EXTINF:10.000,", "#EXT-X-BYTERANGE:2820@0", f"{up}/140020Z_140040Z_bbbbbbbb.ts",
        "#EXTINF:10.000,", "#EXT-X-BYTERANGE:2820@2820", f"{up}/140020Z_140040Z_bbbbbbbb.ts",
        "#EXT-X-ENDLIST"]
    assert files[master[:-5] + ".times.m3u8"].decode("ascii").splitlines() == [
        "#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:20", "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD",
        "#EXTINF:20.000,", "times/140000Z_140020Z_aaaaaaaa.vtt",
        "#EXTINF:20.000,", "times/140020Z_140040Z_bbbbbbbb.vtt", "#EXT-X-ENDLIST"]
    # every path is relative and leads from the list's folder to the file meant
    here = posixpath.dirname(master)
    assert posixpath.normpath(posixpath.join(here, f"{up}/140000Z_140020Z_aaaaaaaa.ts")) == p1
    assert posixpath.normpath(posixpath.join(here, "times/140020Z_140040Z_bbbbbbbb.vtt")) == \
        layout.clock_rel_for(p2, layout.CLOCK_VTT)


# ------------------------------------------------------------------ the day files
def _entry(name: str, start: str, end: str, dur: float = 3600.0) -> dict[str, Any]:
    return {"kind": layout.KIND_ORIGINAL, "path": f"Sentinel/CAM01/2026-12-02/{name}.ts", "start_utc": start,
            "end_utc": end, "duration_s": dur}


def test_a_day_file_plays_a_stretch_through_its_lists_with_the_caption_switched_on() -> None:
    a = _entry("140000Z_150000Z_aaaaaaaa", "2026-12-02T14:00:00.000000Z", "2026-12-02T15:00:00.000000Z")
    b = _entry("150000Z_160000Z_bbbbbbbb", "2026-12-02T15:00:00.000000Z", "2026-12-02T16:00:00.000000Z")
    c = _entry("160500Z_170000Z_cccccccc", "2026-12-02T16:05:00.000000Z", "2026-12-02T17:00:00.000000Z", 3300.0)
    d = _entry("170000Z_180000Z_dddddddd", "2026-12-02T17:00:00.000000Z", "2026-12-02T18:00:00.000000Z")
    pdir = layout.playlist_dir("CAM01")
    plain = idx.build_playlists("CAM01", [a, b, c, d], NY)
    assert len(plain) == 1
    day_file = next(iter(plain))
    text = plain[day_file].decode("ascii")
    assert "EXTVLCOPT" not in text and CLOCK_FOLDER not in text
    assert idx.build_playlists("CAM01", [a, b, c, d], NY, None) == plain

    clock = {a["path"]: _info("r1", 0, 1.4, 3600.0), b["path"]: _info("r1", 1, 3601.4, 3600.0),
             c["path"]: _info("r2", 0, 1.4, 3300.0)}                    # d is not prepared yet
    out = idx.build_playlists("CAM01", [d, c, b, a], NY, clock)
    lines = out[day_file].decode("ascii").split("\r\n")
    first = f"{CLOCK_FOLDER}/CAM01/2026-12-02/140000Z_150000Z_aaaaaaaa.m3u8"
    second = f"{CLOCK_FOLDER}/CAM01/2026-12-02/160500Z_170000Z_cccccccc.m3u8"
    assert lines == [
        "#EXTM3U", "#PLAYLIST:CAM01 2026-12-02 (America/New_York)",
        "#EXTINF:7200,CAM01 2026-12-02 09:00:00-11:00:00 EST", "#EXTVLCOPT:sub-track=0", first,
        "#EXTINF:3300,CAM01 2026-12-02 11:05:00-12:00:00 EST", "#EXTVLCOPT:sub-track=0", second,
        "#EXTINF:3600,CAM01 2026-12-02 12:00:00-13:00:00 EST", posixpath.relpath(d["path"], pdir), ""]
    lists = sorted(k for k in out if k != day_file)
    assert lists == sorted(f"{pdir}/{x[:-5]}{end}" for x in (first, second) for end in (".m3u8", ".times.m3u8",
                                                                                         ".video.m3u8"))
    # Nothing prepared: the day file is the plain one, with no lists.
    assert idx.build_playlists("CAM01", [a, b, c, d], NY, {}) == plain
    # Information about some other recording changes nothing.
    assert idx.build_playlists("CAM01", [a, b, c, d], NY, {"Sentinel/CAM01/2026-12-01/x.ts": _info()}) == plain


def test_the_note_for_people_says_what_the_date_and_time_are() -> None:
    plain = idx.people_files()[layout.WATCH_HOWTO].decode("ascii")
    assert idx.people_files(False)[layout.WATCH_HOWTO].decode("ascii") == plain and "NOT part of" not in plain
    note = idx.people_files(True)[layout.WATCH_HOWTO].decode("ascii")
    assert "\r\n" in note
    text = " ".join(note.split())
    assert "put there by the player" in text and "NOT part of the recording" in text
    assert "Press V to hide" in text and "only in VLC" in text and '"(approximate)"' in text
    assert f'the folder "{CLOCK_FOLDER}"' in text and "are not evidence" in text
    assert idx.people_files(True)[layout.START_HERE] == idx.people_files()[layout.START_HERE]


# ------------------------------------------------------------------ settings
def test_off_unless_switched_on(tmp_path: Path) -> None:
    assert ArchiveConfig().day_clock is False
    assert make_config(tmp_path, archive={"enabled": True}).archive.day_clock is False
    a = make_config(tmp_path, archive={"enabled": True, "day_clock": True}).archive
    assert (a.day_clock, a.day_clock_piece_s) == (True, 10.0)


@pytest.mark.parametrize("bad", [1.0, 31.0, -5.0])
def test_a_piece_length_out_of_range_is_refused(tmp_path: Path, bad: float) -> None:
    with pytest.raises(ConfigError, match="day_clock_piece_s"):
        make_config(tmp_path, archive={"enabled": True, "day_clock_piece_s": bad})


# ------------------------------------------------------------------ the archive worker
class FakeScanner:
    """Stands in for the read of a recording with FFprobe: a key picture every two seconds, time stamps that
    carry on from one recording of a run to the next."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail: set[int] = set()             # sequence numbers that cannot be read
        self.before: Any = None
        self.env: Env | None = None
        self.ledger: Ledger | None = None
        self.spool: Path | None = None

    def _seg(self, src: Path) -> Any:
        ledger = self.ledger if self.ledger is not None else self.env.ledger     # type: ignore[union-attr]
        spool = self.spool if self.spool is not None else self.env.cfg.spool_path  # type: ignore[union-attr]
        for r in ledger.query("SELECT s.*, c.path AS drive_path FROM segments s LEFT JOIN archive_copies c ON "
                              "c.segment_id=s.segment_id AND c.kind='original'"):
            if src == spool / r["rel_path"] or (r["drive_path"] and src.as_posix().endswith("/" + r["drive_path"])):
                return r
        raise AssertionError(f"asked to read something that is not a recording: {src}")

    def __call__(self, **kw: Any) -> Scan:
        seg = self._seg(kw["src"])
        kw["seq"], kw["segment_id"] = seg["seq"], seg["segment_id"]
        self.calls.append(kw)
        if self.before is not None:
            self.before(kw)
        if seg["seq"] in self.fail:
            raise dayclock.ClockError("FFprobe ended with 1: Invalid data found when processing input")
        dur = float(seg["duration_s"])
        first = 1.4 + seg["seq"] * dur
        packets = kw["src"].stat().st_size // 188
        n = int(dur // 2)
        return Scan(first, dur, int(dur * 30), tuple((first + 2 * k, k * packets // n * 188) for k in range(n)))

    @property
    def seqs(self) -> list[int]:
        return [c["seq"] for c in self.calls]

    @property
    def ids(self) -> list[str]:
        return [c["segment_id"] for c in self.calls]


@pytest.fixture()
def scan(monkeypatch: pytest.MonkeyPatch) -> FakeScanner:
    s = FakeScanner()
    monkeypatch.setattr(dayclock, "scan_recording", s)
    return s


@pytest.fixture()
def on(tmp_path: Path, scan: FakeScanner):  # noqa: ANN201
    e = Env(tmp_path, day_clock=True)
    scan.env = e
    yield e
    e.close()


def _clock_files(root: Path, pattern: str = "*") -> list[Path]:
    top = Path(root) / layout.CLOCK_DIR
    return sorted(p for p in top.rglob(pattern) if p.is_file()) if top.is_dir() else []


def _originals(env: Env) -> list[Any]:
    return env.ledger.query("SELECT * FROM archive_copies WHERE kind='original' AND state='VERIFIED' ORDER BY copy_id")


def _events(env: Env, code: str) -> list[Any]:
    return env.ledger.query("SELECT * FROM events WHERE code=?", (code,))


def _day_files(root: Path) -> list[Path]:
    return sorted((Path(root) / layout.WATCH_DIR).glob("*.m3u"))


def _playlist_lines(root: Path) -> list[tuple[Path, str]]:
    out = []
    for pl in _day_files(root):
        out += [(pl, ln) for ln in pl.read_text("ascii").splitlines() if ln and not ln.startswith("#")]
    return out


def _follow(root: Path, pl: Path, line: str) -> tuple[list[Path], list[Path]]:
    """What a line of a day file leads to in the end: (recordings in play order, caption files). Asserts on the
    way that everything named is there, that the pieces of each recording cover it exactly, and that VLC finds
    no caption file beside the list it is given."""
    master = pl.parent / line
    assert master.is_file() and master.suffix == ".m3u8", line
    assert list(master.parent.glob("*.vtt")) == []
    names = [ln for ln in master.read_text("ascii").splitlines() if ln and not ln.startswith("#")]
    uri = master.read_text("ascii").split('URI="')[1].split('"')[0]
    video, times = master.parent / names[0], master.parent / uri
    recordings: list[Path] = []
    at: dict[Path, int] = {}
    rng = None
    for ln in video.read_text("ascii").splitlines():
        if ln.startswith("#EXT-X-BYTERANGE:"):
            length, offset = ln.split(":")[1].split("@")
            rng = (int(length), int(offset))
        elif ln and not ln.startswith("#"):
            p = (video.parent / ln).resolve()
            assert p.is_file() and rng is not None and rng[1] == at.get(p, 0), (ln, rng)
            at[p] = rng[0] + rng[1]
            if p not in recordings:
                recordings.append(p)
            rng = None
    for p in recordings:
        assert at[p] == p.stat().st_size
    captions = [(times.parent / ln).resolve() for ln in times.read_text("ascii").splitlines()
                if ln and not ln.startswith("#")]
    assert all(p.is_file() and p.read_bytes().startswith(b"WEBVTT\n") for p in captions)
    assert [p.stem for p in captions] == [p.stem for p in recordings]
    return recordings, captions


def test_nothing_is_written_while_the_setting_is_off(tmp_path: Path, scan: FakeScanner) -> None:
    env = Env(tmp_path)
    scan.env = env
    try:
        env.segments(3, start_epoch=T0)
        a = make_drive(tmp_path, "A")
        w = env.worker(SwitchLocator(a))
        assert drain(w)[-1] == "idle"
        assert scan.calls == [] and not (a.root / layout.CLOCK_DIR).exists()
        assert env.status()["day_clock"] is None
        w.request_swap()
        assert w.step() == "swapped"
        lines = _playlist_lines(a.root)
        assert len(lines) == 3 and all(ln.endswith(".ts") for _pl, ln in lines)
        assert "EXTVLCOPT" not in _day_files(a.root)[0].read_text("ascii")
        assert (a.root / layout.WATCH_HOWTO).read_bytes() == idx.people_files()[layout.WATCH_HOWTO]
        assert list(Path(a.root).rglob("*.vtt")) == [] and list(Path(a.root).rglob("*.m3u8")) == []
    finally:
        env.close()


def test_the_date_and_time_come_after_every_recording_is_copied_newest_first(on: Env, scan: FakeScanner) -> None:
    ids = on.segments(4, sidecars=True, start_epoch=T0)
    a = make_drive(on.tmp, "A")
    seen = []
    scan.before = lambda kw: seen.append(len(_originals(on)))
    w = on.worker(SwitchLocator(a))
    assert drain(w)[-1] == "idle"
    assert seen == [4, 4, 4, 4]                               # nothing is read before the last recording is checked
    assert scan.ids == list(reversed(ids))                    # the newest day is the one people watch first
    rows = _originals(on)
    for r, call in zip(reversed(rows), scan.calls, strict=True):
        seg = on.ledger.query("SELECT * FROM segments WHERE segment_id=?", (r["segment_id"],))[0]
        assert call["src"] == on.cfg.spool_path / seg["rel_path"]                  # read from this computer
        assert call["ffprobe"] == on.cfg.tools.ffprobe
        assert call["work_dir"] == on.cfg.data_path / "clock_tmp"                  # scratch files stay off the drive
        vtt = (a.root / layout.clock_rel_for(r["path"], layout.CLOCK_VTT)).read_text("ascii")
        cues = _cues(vtt)
        assert len(cues) == 300 and cues[0][2] == dayclock.stamp_text(T0 + 300 * seg["seq"], UTC_ZONE)
        assert f"MPEGTS:{round((1.4 + 300 * seg['seq']) * 90000)}," in vtt
        info = ClockInfo.from_bytes((a.root / layout.clock_rel_for(r["path"], layout.CLOCK_INFO)).read_bytes())
        assert info is not None and (info.segment_id, info.run_id, info.seq) == (seg["segment_id"], seg["run_id"],
                                                                                 seg["seq"])
        assert info.size == seg["size_bytes"] and not info.approximate and len(info.pieces) > 20
    assert len(_clock_files(a.root, "*.vtt")) == len(_clock_files(a.root, "*.clock.json")) == 4
    st = on.status()
    assert st["state"] == "UP_TO_DATE" and st["alerts"] == [] and "Preparing" not in st["message"]
    assert st["day_clock"] == {"ready": 4, "to_go": 0, "failed": 0}
    assert drain(w)[-1] == "idle" and len(scan.calls) == 4    # nothing is prepared twice

    # These files are not evidence: they are in no index, no checksum list and no table of the recording log.
    drive_id = rows[0]["drive_id"]
    assert not on.ledger.query("SELECT 1 FROM archive_copies WHERE path LIKE '%.vtt' OR path LIKE '%.m3u8' OR "
                               "path LIKE '%.json' OR path LIKE '1 - Watch%'")
    w.request_swap()
    assert w.step() == "swapped"
    doc = check_drive(a.root, on.ledger, drive_id, complete=True)
    assert doc["coverage"]["media_files"] == 4
    names = layout.index_files("CAM01")
    for key in ("json", "sums", "csv"):
        assert "Date and time" not in (a.root / names[key]).read_text("utf-8")
    # ... and the recording log says once that this computer wrote day files that show the date and time.
    ev = _events(on, "day_clock_written")
    assert len(ev) == 1 and ev[0]["severity"] == "info" and "recordings are not changed" in ev[0]["message"]
    detail = json.loads(ev[0]["detail"])
    assert detail == {"drive_id": drive_id, "piece_s": 10.0, "display_timezone": "UTC",
                      "first": rows[-1]["path"]}
    assert _events(on, "day_clock_failed") == []

    # The day file: one line for the four recordings, the caption switched on, everything it leads to in place.
    (pl,) = _day_files(a.root)
    text = pl.read_text("ascii").splitlines()
    assert text[2:] == ["#EXTINF:1200,CAM01 2026-12-02 14:00:00-14:20:00 UTC", "#EXTVLCOPT:sub-track=0",
                        f"{CLOCK_FOLDER}/CAM01/2026-12-02/{Path(rows[0]['path']).stem}.m3u8"]
    recordings, captions = _follow(a.root, pl, text[-1])
    assert recordings == [(a.root / r["path"]).resolve() for r in rows] and len(captions) == 4
    assert (a.root / layout.WATCH_HOWTO).read_bytes() == idx.people_files(True)[layout.WATCH_HOWTO]
    assert len(_clock_files(a.root, "*.m3u8")) == 3
    # The recordings are untouched and still sealed read-only.
    for r in rows:
        assert not os.stat(a.root / r["path"]).st_mode & stat.S_IWRITE


def test_a_recording_arriving_later_is_prepared_and_a_new_run_is_its_own_line(on: Env, scan: FakeScanner) -> None:
    first = on.segments(1, start_epoch=T0)
    a = make_drive(on.tmp, "A")
    w = on.worker(SwitchLocator(a))
    assert drain(w)[-1] == "idle" and scan.ids == first
    later = on.segments(2, start_epoch=T0 + 3600)             # the recorder was started again an hour later
    assert drain(w)[-1] == "idle"
    assert scan.ids == first + list(reversed(later)) and len(_clock_files(a.root, "*.vtt")) == 3
    assert len(_events(on, "day_clock_written")) == 1         # once per drive and start, not per recording
    w.request_swap()
    assert w.step() == "swapped"
    (pl,) = _day_files(a.root)
    text = pl.read_text("ascii").splitlines()
    assert [t for t in text if t.startswith("#EXTINF")] == ["#EXTINF:300,CAM01 2026-12-02 14:00:00-14:05:00 UTC",
                                                           "#EXTINF:600,CAM01 2026-12-02 15:00:00-15:10:00 UTC"]
    lines = _playlist_lines(a.root)
    assert [len(_follow(a.root, p, ln)[0]) for p, ln in lines] == [1, 2]


def test_one_that_cannot_be_prepared_is_logged_once_and_is_no_alarm(on: Env, scan: FakeScanner) -> None:
    on.segments(4, start_epoch=T0)
    scan.fail = {1, 2}
    a = make_drive(on.tmp, "A")
    w = on.worker(SwitchLocator(a))
    assert drain(w)[-1] == "idle"
    assert scan.seqs == [3, 2, 1, 0] and len(_clock_files(a.root, "*.vtt")) == 2
    st = on.status()
    assert st["state"] == "UP_TO_DATE" and st["alerts"] == []           # the recordings are all copied and checked
    assert st["day_clock"] == {"ready": 2, "to_go": 0, "failed": 2}
    ev = _events(on, "day_clock_failed")
    assert len(ev) == 1 and ev[0]["severity"] == "warning" and "Invalid data" in ev[0]["detail"]
    assert "plays without them" in ev[0]["message"] and len(_originals(on)) == 4
    assert drain(w)[-1] == "idle" and len(scan.calls) == 4              # not tried again and again
    w.request_swap()
    assert w.step() == "swapped"
    # The day file plays the two that failed as it always did, between the two that show the time.
    lines = _playlist_lines(a.root)
    assert [ln.rsplit(".", 1)[1] for _pl, ln in lines] == ["m3u8", "ts", "ts", "m3u8"]
    for pl, ln in lines:
        assert (pl.parent / ln).is_file()
    assert [len(_follow(a.root, pl, ln)[0]) for pl, ln in lines if ln.endswith(".m3u8")] == [1, 1]
    assert pl.read_text("ascii").count("#EXTVLCOPT:sub-track=0") == 2


def test_times_marked_uncertain_in_the_recording_log_are_shown_as_approximate(on: Env, scan: FakeScanner) -> None:
    ids = on.segments(2, start_epoch=T0)
    on.ledger.update_segment(ids[1], clock_anomaly=1)
    a = make_drive(on.tmp, "A")
    assert drain(on.worker(SwitchLocator(a)))[-1] == "idle"
    by_id = {r["segment_id"]: r["path"] for r in _originals(on)}
    marked = (a.root / layout.clock_rel_for(by_id[ids[1]], layout.CLOCK_VTT)).read_text("ascii")
    plain = (a.root / layout.clock_rel_for(by_id[ids[0]], layout.CLOCK_VTT)).read_text("ascii")
    assert all(c[2].endswith(" UTC (approximate)") for c in _cues(marked)) and "approximate" not in plain
    info = ClockInfo.from_bytes((a.root / layout.clock_rel_for(by_id[ids[1]], layout.CLOCK_INFO)).read_bytes())
    assert info is not None and info.approximate


def test_a_swap_does_not_wait_for_the_date_and_time(on: Env, scan: FakeScanner) -> None:
    on.segments(2, start_epoch=T0)
    a = make_drive(on.tmp, "A")
    w = on.worker(SwitchLocator(a))

    def swap_asked(kw: dict[str, Any]) -> None:
        assert kw["should_abort"]() is False
        w.request_swap()
        assert kw["should_abort"]() is True                             # at once: no waiting for the read
        raise dayclock.ClockAborted()

    scan.before = swap_asked
    assert drain(w)[-1] == "swapped"
    assert len(scan.calls) == 1 and _clock_files(a.root) == []
    assert len(_originals(on)) == 2 and _events(on, "day_clock_failed") == []
    lines = _playlist_lines(a.root)
    assert len(lines) == 2 and all(ln.endswith(".ts") for _pl, ln in lines)


def test_stopping_the_program_ends_the_read_at_once(on: Env, scan: FakeScanner) -> None:
    on.segments(1, start_epoch=T0)
    a = make_drive(on.tmp, "A")
    w = on.worker(SwitchLocator(a))
    w.step()
    assert w._clock_abort() is False
    w._stop.set()
    assert w._clock_abort() is True


def test_nothing_is_written_when_the_drive_is_nearly_full(tmp_path: Path, scan: FakeScanner) -> None:
    env = Env(tmp_path, day_clock=True)
    scan.env = env
    try:
        env.segments(2, start_epoch=T0)
        a = make_drive(tmp_path, "A")
        fio = FaultyIO(free=40_000_000)                                 # the room that is left is for recordings
        w = env.worker(SwitchLocator(a, fio), io=fio)
        assert drain(w)[-1] == "idle"
        assert scan.calls == [] and len(_originals(env)) == 2
        assert env.status()["day_clock"] == {"ready": 0, "to_go": 2, "failed": 0}
        fio.free = 20_000_000_000
        assert drain(w)[-1] == "idle" and len(scan.calls) == 2
    finally:
        env.close()


def _second_worker(tmp_path: Path, env: Env, drive: Any, **archive: Any) -> ArchiveWorker:
    a = {"enabled": True, "drive_path": str(tmp_path / "unused"), "require_drive_marker": False,
         "reserve_free_mb": 0.0, "poll_interval_s": 0.05, "resume_policy": "this_drive", "day_clock": True}
    a.update(archive)
    cfg = make_config(tmp_path, archive=a)
    return ArchiveWorker(cfg, ledger=env.ledger, locator=SwitchLocator(drive), io=ArchiveIO(read_chunk=1024 * 1024),
                         allow_same_volume=True, lower_own_priority=False)


def test_switched_on_later_and_the_recording_no_longer_on_this_computer(tmp_path: Path, scan: FakeScanner) -> None:
    """Recordings already on the drive are prepared when the setting is switched on. Where the recording has
    since been deleted from this computer, the checked copy on the drive is read instead."""
    env = Env(tmp_path)
    scan.env = env
    a = make_drive(tmp_path, "A")
    try:
        env.segments(2, start_epoch=T0)
        assert drain(env.worker(SwitchLocator(a)))[-1] == "idle" and scan.calls == []
        gone = env.cfg.spool_path / env.ledger.query("SELECT rel_path FROM segments ORDER BY seq")[0]["rel_path"]
        os.chmod(gone, stat.S_IWRITE | stat.S_IREAD)
        gone.unlink()
        w = _second_worker(tmp_path, env, a)
        assert drain(w)[-1] == "idle"
        assert len(scan.calls) == 2 and len(_clock_files(a.root, "*.vtt")) == 2
        rows = {r["segment_id"]: r["path"] for r in _originals(env)}
        by_seq = {c["seq"]: c for c in scan.calls}
        assert by_seq[0]["src"] == a.root / rows[by_seq[0]["segment_id"]]            # from the drive
        assert by_seq[1]["src"] == env.cfg.spool_path / "CAM01" / by_seq[1]["src"].parent.name / "seg_000001.ts"
        # ... and the day files that were plain now play through the lists.
        (pl,) = _day_files(a.root)
        assert pl.read_text("ascii").count("#EXTVLCOPT:sub-track=0") == 1
    finally:
        env.close()


def test_switched_off_again_the_day_files_are_plain_again(tmp_path: Path, scan: FakeScanner) -> None:
    env = Env(tmp_path, day_clock=True)
    scan.env = env
    a = make_drive(tmp_path, "A")
    try:
        env.segments(2, start_epoch=T0)
        assert drain(env.worker(SwitchLocator(a)))[-1] == "idle"
        assert drain(_second_worker(tmp_path, env, a))[-1] == "idle"   # the computer starts again: the day files
        assert _day_files(a.root)[0].read_text("ascii").count("#EXTVLCOPT") == 1
        off = _second_worker(tmp_path, env, a, day_clock=False)
        assert drain(off)[-1] == "idle" and len(scan.calls) == 2
        lines = _playlist_lines(a.root)
        assert len(lines) == 2 and all(ln.endswith(".ts") for _pl, ln in lines)
        assert (a.root / layout.WATCH_HOWTO).read_bytes() == idx.people_files()[layout.WATCH_HOWTO]
    finally:
        env.close()


def test_half_written_files_from_a_power_cut_are_made_again(on: Env, scan: FakeScanner) -> None:
    on.segments(3, start_epoch=T0)
    a = make_drive(on.tmp, "A")
    assert drain(on.worker(SwitchLocator(a)))[-1] == "idle" and len(scan.calls) == 3
    paths = [r["path"] for r in _originals(on)]
    for rel, damage in ((layout.clock_rel_for(paths[0], layout.CLOCK_INFO), b'{"format":"sentinel-day-clock-1"'),
                        (layout.clock_rel_for(paths[1], layout.CLOCK_INFO), None),
                        (layout.clock_rel_for(paths[2], layout.CLOCK_VTT), None)):
        p = a.root / rel
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        if damage is None:
            p.unlink()                                                  # one of the two files is missing
        else:
            p.write_bytes(damage)                                       # cut off in the middle
    w = on.worker(SwitchLocator(a))                                     # the computer starts again
    assert drain(w)[-1] == "idle"
    assert len(scan.calls) == 6 and on.status()["day_clock"] == {"ready": 3, "to_go": 0, "failed": 0}
    for p in paths:
        data = (a.root / layout.clock_rel_for(p, layout.CLOCK_INFO)).read_bytes()
        assert ClockInfo.from_bytes(data) is not None
        assert (a.root / layout.clock_rel_for(p, layout.CLOCK_VTT)).is_file()


def test_lists_no_day_file_uses_any_more_are_removed(on: Env, scan: FakeScanner) -> None:
    on.segments(2, start_epoch=T0)
    a = make_drive(on.tmp, "A")
    w = on.worker(SwitchLocator(a))
    assert drain(w)[-1] == "idle"
    day = a.root / layout.clock_dir("CAM01") / "2026-12-02"
    stale = [day / "135500Z_140000Z_00000000.m3u8", day / "135500Z_140000Z_00000000.video.m3u8"]
    for p in stale:
        p.write_bytes(b"#EXTM3U\n")
    other = a.root / layout.CLOCK_DIR / "CAM02" / "2026-12-02" / "x.m3u8"          # another camera's: not ours
    other.parent.mkdir(parents=True)
    other.write_bytes(b"#EXTM3U\n")
    w.request_swap()
    assert w.step() == "swapped"
    assert not any(p.exists() for p in stale) and other.exists()
    assert len(_clock_files(a.root, "*.vtt")) == 2 and len(list(day.glob("*.m3u8"))) == 3


def test_clearing_recordings_from_a_drive_takes_their_date_and_time_files_too(on: Env, scan: FakeScanner) -> None:
    on.segments(3, start_epoch=T0)
    a = make_drive(on.tmp, "A")
    w = on.worker(SwitchLocator(a))
    assert drain(w)[-1] == "idle" and len(_clock_files(a.root, "*.vtt")) == 3
    w.request_swap()
    assert w.step() == "swapped"
    assert len(_clock_files(a.root)) == 3 * 2 + 3
    w = on.worker(SwitchLocator(a))
    w.step()
    paths = [r["path"] for r in _originals(on)]
    deleted, failed = w._clear_drive(a.root, [paths[1]], whole=False)
    assert failed == [] and deleted == 3                                # the recording and its two files
    assert not (a.root / layout.clock_rel_for(paths[1], layout.CLOCK_VTT)).exists()
    assert not (a.root / layout.clock_rel_for(paths[1], layout.CLOCK_INFO)).exists()
    assert len(_clock_files(a.root, "*.vtt")) == 2
    _deleted, failed = w._clear_drive(a.root, paths, whole=True)
    assert failed == [] and _clock_files(a.root) == []
    assert not (a.root / layout.CLOCK_DIR).exists()                     # the emptied folders go
    assert (a.root / layout.WATCH_DIR).is_dir() and (a.root / layout.WATCH_HOWTO).is_file()   # the notes stay


def test_a_drive_returned_from_the_office_starts_without_old_date_and_time_files(tmp_path: Path,
                                                                                 scan: FakeScanner) -> None:
    cfg = make_config(tmp_path, archive={
        "enabled": True, "drive_path": str(tmp_path / "unused"), "require_drive_marker": False,
        "reserve_free_mb": 0.0, "poll_interval_s": 0.05, "chunk_mib": 1, "fsync_every_mib": 2,
        "max_rate_mb_s": 1000.0, "resume_policy": "this_drive", "day_clock": True})
    led = Ledger(cfg.data_path / "sentinel.db")
    scan.ledger, scan.spool = led, cfg.spool_path
    try:
        drive = make_drive(tmp_path, "A", marker=True)
        w = ArchiveWorker(cfg, ledger=led, locator=OneBay(drive), io=ArchiveIO(read_chunk=1024 * 1024),
                          allow_same_volume=True, lower_own_priority=False)
        add_synthetic_run(led, cfg, 3, 200_000, start_epoch=T0)
        drain(w)
        root = Path(drive.root)
        assert len(_clock_files(root, "*.vtt")) == 3
        _to_office_and_back(w, drive)
        add_synthetic_run(led, cfg, 1, 200_000, start_epoch=T0 + 86400)
        _request(cfg, drive)
        assert w.step() == "copied" and _result(cfg)["ok"]
        assert _clock_files(root) == []                                 # went with the recordings they belonged to
        assert drain(w)[-1] == "idle"
        assert len(_clock_files(root, "*.vtt")) == 1 and len(list((root / layout.ROOT).rglob("*.ts"))) == 1
        assert w._write_index("hourly")                                 # the day files follow at the next index
        lines = _playlist_lines(root)
        assert len(lines) == 1
        for pl, ln in lines:
            assert len(_follow(root, pl, ln)[0]) == 1
    finally:
        led.close()
