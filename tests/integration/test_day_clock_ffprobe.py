"""The date and time while a day is played from the archive drive, with a real FFmpeg and FFprobe (0.3.30):
the archive worker reads real recordings cut the way the recorder cuts them, the pieces the day files list
really begin at key pictures and at the time stamps the captions are tied to, and the recordings stay as they
were. Whether a player then shows the caption is not something a test here can see: that was looked at in VLC
3.0.23 on 2026-12-02 (docs/branches/design-archive-drive.md)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from archive_helpers import SwitchLocator, check_drive, drain, make_drive, sha_file
from conftest import make_config, requires_ffmpeg
from sentinel.archive import dayclock, layout
from sentinel.archive.io import ArchiveIO
from sentinel.archive.worker import ArchiveWorker
from sentinel.clock import iso_utc
from sentinel.db import Ledger
from sentinel.models import SegmentState

EACH, FILES, RATE = 12.0, 2, 15
START = datetime(2026, 12, 2, 19, 3, 27, tzinfo=UTC).timestamp()      # 14:03:27 EST
RUN = "20261202T190327Z-dayclock"


def _recordings(led: Ledger, cfg: Any, tmp: Path) -> list[str]:
    """One run of the recorder: files cut by FFmpeg's segment muxer with time stamps that run on, a key picture
    every second, in the recording log as the recorder would leave them."""
    made = tmp / "made"
    made.mkdir()
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=size=640x360:rate={RATE}", "-t", str(EACH * FILES), "-c:v", "libx264", "-g", str(RATE),
                    "-bf", "0", "-pix_fmt", "yuv420p", "-f", "segment", "-segment_time", str(EACH), "-segment_format",
                    "mpegts", "-reset_timestamps", "0", str(made / "seg_%06d.ts")], check=True, timeout=180)
    files = sorted(made.glob("seg_*.ts"))
    assert len(files) == FILES
    rel_dir = f"{cfg.camera.id}/{RUN}"
    d = cfg.spool_path / rel_dir
    d.mkdir(parents=True)
    led.create_run(run_id=RUN, camera_id=cfg.camera.id, directory=rel_dir, launched_utc=iso_utc(START),
                   launch_mono=0.0, display_timezone=cfg.recording.display_timezone, app_version="test",
                   ended_utc=iso_utc(START + EACH * FILES), end_reason="graceful_stop", gap_recorded=1)
    ids = []
    for i, f in enumerate(files):
        data = f.read_bytes()
        (d / f.name).write_bytes(data)
        os.chmod(d / f.name, stat.S_IREAD)
        ids.append(led.insert_segment(
            camera_id=cfg.camera.id, run_id=RUN, seq=i, rel_path=f"{rel_dir}/{f.name}", state=SegmentState.FINALIZED,
            start_utc=iso_utc(START + i * EACH), end_utc=iso_utc(START + (i + 1) * EACH), duration_s=EACH,
            size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), sealed_utc=iso_utc(START + 60),
            time_source="test", content_hash_attempts=99, last_audit_utc=iso_utc(START + 60), audit_status="ok",
            width=640, height=360))
    return ids


def _packets(ffprobe: str, video: Path) -> list[dict[str, str]]:
    out = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags",
                          "-of", "json", str(video)], check=True, capture_output=True, timeout=120).stdout
    return json.loads(out)["packets"]


@requires_ffmpeg
def test_real_recordings_are_listed_in_pieces_that_begin_at_key_pictures(tmp_path: Path) -> None:
    cfg = make_config(tmp_path, recording={"display_timezone": "America/New_York"}, archive={
        "enabled": True, "drive_path": str(tmp_path / "unused"), "require_drive_marker": False,
        "reserve_free_mb": 0.0, "poll_interval_s": 0.05, "resume_policy": "this_drive", "day_clock": True,
        "day_clock_piece_s": 4.0})
    led = Ledger(cfg.data_path / "sentinel.db")
    try:
        ids = _recordings(led, cfg, tmp_path)
        segs = [led.query("SELECT * FROM segments WHERE segment_id=?", (i,))[0] for i in ids]
        a = make_drive(tmp_path, "A")
        w = ArchiveWorker(cfg, ledger=led, locator=SwitchLocator(a), io=ArchiveIO(read_chunk=1024 * 1024),
                          allow_same_volume=True, lower_own_priority=False)
        assert drain(w)[-1] == "idle"
        failed = led.query("SELECT detail FROM events WHERE code='day_clock_failed'")
        assert not failed, failed[0]["detail"]
        assert not list((cfg.data_path / "clock_tmp").iterdir())                 # FFprobe's output is gone

        # The recordings: unchanged on this computer and on the drive, and the only things the index lists.
        rels = [layout.media_rel_path(s) for s in segs]
        for s, rel in zip(segs, rels, strict=True):
            assert sha_file(cfg.spool_path / s["rel_path"]) == s["sha256"] == sha_file(a.root / rel)
            assert not os.stat(a.root / rel).st_mode & stat.S_IWRITE
        drive_id = led.query("SELECT drive_id FROM archive_copies")[0]["drive_id"]
        w.request_swap()
        assert w.step() == "swapped"
        doc = check_drive(a.root, led, drive_id, complete=True)
        assert sorted(c["path"] for c in doc["copies"]) == sorted(rels)

        infos = []
        for i, (s, rel) in enumerate(zip(segs, rels, strict=True)):
            info = dayclock.ClockInfo.from_bytes((a.root / layout.clock_rel_for(rel, layout.CLOCK_INFO)).read_bytes())
            assert info is not None and (info.segment_id, info.seq, info.size) == (s["segment_id"], i, s["size_bytes"])
            assert abs(info.duration_s - EACH) < 0.2 and not info.approximate
            assert len(info.pieces) == 3 and all(abs(p.duration_s - 4.0) < 0.2 for p in info.pieces)
            infos.append(info)
            # Each piece, taken out of the recording by its byte range alone, is something a player can start
            # on: it begins with the programme table (or is the start of the file), its first picture is a key picture, and that picture's
            # time stamp is where the list says the piece begins.
            data = (a.root / rel).read_bytes()
            at = info.first_pts_s
            for n, p in enumerate(info.pieces):
                if n == 0:
                    assert p.offset == 0                    # the first piece is the start of the file
                else:
                    assert data[p.offset] == 0x47 and data[p.offset + 1] & 0x5F == 0x40 and data[p.offset + 2] == 0
                piece = tmp_path / f"piece_{i}_{n}.ts"
                piece.write_bytes(data[p.offset:p.offset + p.length])
                pk = _packets(cfg.tools.ffprobe, piece)
                assert pk[0]["flags"].startswith("K"), (i, n, pk[0])
                assert float(pk[0]["pts_time"]) == pytest.approx(at, abs=0.01)
                assert len(pk) == pytest.approx(p.duration_s * RATE, abs=1)
                at += p.duration_s
            # The captions: tied to the recording's first time stamp, one for each second of the log's times.
            vtt = (a.root / layout.clock_rel_for(rel, layout.CLOCK_VTT)).read_text("ascii").split("\n")
            assert vtt[1] == f"X-TIMESTAMP-MAP=MPEGTS:{round(info.first_pts_s * 90000)},LOCAL:00:00:00.000"
            stamps = [vtt[k + 1] for k, ln in enumerate(vtt) if " --> " in ln]
            assert len(stamps) == 12 and stamps[0] == dayclock.stamp_text(START + i * EACH, cfg_tz(cfg))
        assert dayclock.follows(infos[0], infos[1])                              # the time stamps run on

        # The day file: one line for the two recordings, with the caption switched on, through the lists.
        (pl,) = (a.root / layout.WATCH_DIR).glob("*.m3u")
        name = Path(rels[0]).stem
        assert pl.read_text("ascii").splitlines()[2:] == [
            "#EXTINF:24,CAM01 2026-12-02 14:03:27-14:03:51 EST", "#EXTVLCOPT:sub-track=0",
            f"Date and time (used by the day files)/CAM01/2026-12-02/{name}.m3u8"]
        master = a.root / layout.clock_rel_for(rels[0], layout.CLOCK_MASTER)
        video = a.root / layout.clock_rel_for(rels[0], layout.CLOCK_VIDEO)
        assert master.is_file() and not list(master.parent.glob("*.vtt"))
        listed = [ln for ln in video.read_text("ascii").splitlines() if ln and not ln.startswith("#")]
        assert [(video.parent / ln).resolve() for ln in listed] == \
            [(a.root / rel).resolve() for rel in rels for _ in range(3)]
        detail = json.loads(led.query("SELECT detail FROM events WHERE code='day_clock_written'")[0]["detail"])
        assert detail["display_timezone"] == "America/New_York" and detail["piece_s"] == 4.0
    finally:
        led.close()


def cfg_tz(cfg: Any) -> Any:
    from zoneinfo import ZoneInfo

    return ZoneInfo(cfg.recording.display_timezone)


@requires_ffmpeg
def test_a_file_that_is_no_recording_is_refused_and_reading_can_be_stopped(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    junk = tmp_path / "junk.ts"
    junk.write_bytes(os.urandom(200_000))
    with pytest.raises(dayclock.ClockError):
        dayclock.scan_recording(ffprobe=cfg.tools.ffprobe, src=junk, work_dir=tmp_path / "work",
                                should_abort=lambda: False)
    with pytest.raises(dayclock.ClockError, match="FFprobe ended with"):
        dayclock.scan_recording(ffprobe=cfg.tools.ffprobe, src=tmp_path / "not-there.ts", work_dir=tmp_path / "work",
                                should_abort=lambda: False)
    assert not list((tmp_path / "work").iterdir())
