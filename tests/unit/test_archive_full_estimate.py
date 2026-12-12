"""How long the archive drive in use lasts (owner request 2026-12-12): measured, published, shown."""

from __future__ import annotations

import time
from pathlib import Path
from zoneinfo import ZoneInfo

from archive_helpers import SwitchLocator, drain, make_drive
from conftest import make_config
from tools.archive_bench import add_synthetic_run

from sentinel.archive.ledger import ArchiveLedger
from sentinel.archive.status import read_archive_status, STATUS_FILE
from sentinel.archive.worker import ArchiveWorker
from sentinel.db import Ledger
from sentinel.gui import textfmt as tf

KIB = 1024


def _cfg(tmp: Path):  # noqa: ANN202
    return make_config(tmp, archive={"enabled": True, "drive_path": str(tmp / "unused"), "require_drive_marker": False,
                                     "reserve_free_mb": 0.0, "poll_interval_s": 0.05, "chunk_mib": 1,
                                     "fsync_every_mib": 2, "max_rate_mb_s": 1000.0, "resume_policy": "any_drive"})


def test_the_fill_rate_counts_real_time_not_only_footage(tmp_path: Path) -> None:
    """Two hours of real time, of which one hour was recorded (a pause by the schedule): footage 1 MB per
    footage hour, but the drive fills at half that per real hour."""
    cfg = _cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    now = time.time()
    add_synthetic_run(led, cfg, 6, 100 * KIB, seconds_each=600.0, start_epoch=now - 7200)   # recorded 2 h ago, 1 h
    al = ArchiveLedger(led, cfg.camera.id)
    footage = al.recording_rate()
    fill, span = al.fill_rate()
    assert abs(footage - 100 * KIB / 600.0) < 1e-6
    assert 7150 < span < 7250 and abs(fill - 6 * 100 * KIB / span) < 1e-6
    assert fill < footage * 0.55
    led.close()


def test_under_an_hour_of_recording_gives_no_real_time_rate(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    add_synthetic_run(led, cfg, 2, 10 * KIB, seconds_each=60.0)
    assert ArchiveLedger(led, cfg.camera.id).fill_rate() is None
    led.close()


def test_the_copier_publishes_how_long_the_drive_lasts(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    add_synthetic_run(led, cfg, 6, 100 * KIB, seconds_each=600.0, start_epoch=time.time() - 7200)
    drive = make_drive(tmp_path, "A", marker=True)
    w = ArchiveWorker(cfg, ledger=led, locator=SwitchLocator(drive), allow_same_volume=True, lower_own_priority=False)
    assert drain(w)[-1] == "idle"
    w._capacity_cache = None
    w._publish(force=True)
    cap = read_archive_status(cfg.data_path / STATUS_FILE)["capacity"]
    assert cap["drive_label"] == "ARCHIVE_A" and cap["free_bytes"] > 0 and cap["to_copy_bytes"] == 0
    assert cap["basis"] == "real_time" and cap["seconds_until_full"] > 0
    assert abs(cap["seconds_until_full"] - cap["free_bytes"] / cap["fill_rate_bytes_per_s"]) < 1.0
    led.close()


def test_the_storage_page_text() -> None:
    tz = ZoneInfo("UTC")
    now = 1_800_000_000.0
    assert "nothing to estimate" in tf.archive_capacity(None, tz, now)
    base = {"drive_label": "SSD_1", "free_bytes": 400e9, "to_copy_bytes": 0}
    assert "once the recorder has been recording for an hour" in tf.archive_capacity({**base, "seconds_until_full": None},
                                                                                      tz, now)
    text = tf.archive_capacity({**base, "seconds_until_full": 30 * 86400, "basis": "real_time",
                                "fill_rate_bytes_per_s": 400e9 / (30 * 86400), "fill_rate_measured_over_s": 86400},
                               tz, now)
    assert text.startswith("SSD_1: 400 GB free") and "about 30 days" in text and "over the last day" in text
    assert "13.3 GB a day" in text and "An estimate" in text
    text = tf.archive_capacity({**base, "to_copy_bytes": 5e9, "seconds_until_full": 86400 * 3, "basis": "footage",
                                "footage_rate_bytes_per_s": 1e5}, tz, now)
    assert "5.0 GB will be taken by recordings still to be copied" in text and "if it records all the time" in text
    assert "swap it now" in tf.archive_capacity({**base, "seconds_until_full": 0.0, "basis": "footage",
                                                 "footage_rate_bytes_per_s": 1e5}, tz, now)


def test_the_camera_sound_files_count_in_the_fill_rate_and_the_backlog(tmp_path: Path) -> None:
    """Native sound (0.3.34): its .mka files are archived with their video, so they fill the drive too."""
    from sentinel.clock import iso_utc

    cfg = _cfg(tmp_path)
    led = Ledger(cfg.data_path / "sentinel.db")
    now = time.time()
    add_synthetic_run(led, cfg, 6, 100 * KIB, seconds_each=600.0, start_epoch=now - 7200)
    al = ArchiveLedger(led, cfg.camera.id)
    video_only, _ = al.fill_rate()
    seg = led.query("SELECT segment_id, run_id, end_utc FROM segments ORDER BY start_utc LIMIT 1")[0]
    led.seal_audio({"camera_id": cfg.camera.id, "run_id": seg["run_id"], "seq": 0, "segment_id": seg["segment_id"],
                    "rel_path": f"{cfg.camera.id}/x/aud_000000.mka", "state": "FINALIZED", "codec": "pcm_s16be",
                    "sample_rate": 16000, "channels": 1, "start_utc": iso_utc(now - 7200), "end_utc": seg["end_utc"],
                    "size_bytes": 300 * KIB, "sha256": "b" * 64, "sealed_utc": iso_utc(now)}, [])
    with_sound, span = al.fill_rate()
    assert abs((with_sound - video_only) * span - 300 * KIB) < 1.0
    q = al.backlog(None)
    assert q.audio_files == 1 and q.audio_bytes == 300 * KIB
    led.close()
