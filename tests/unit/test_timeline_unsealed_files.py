"""Field report 2026-12-15: the Recordings page showed time as not recorded while the recorder was recording.

The page reads a copy of the recording log written every five minutes. After a restart (every saved settings tab is
one) the file that was open when the copy was made had no end in it, so its time came out as "no information" until
the next copy. The page now says that such a file is still being checked, and only for time the log has evidence of:
the run's last stored progress, or the restart when that followed within a few minutes. A gap in the log always wins."""

from __future__ import annotations

from pathlib import Path

import pytest

from sentinel.clock import iso_utc
from sentinel.db import Ledger
from sentinel.gui.ledger_view import SpanKind, Timeline, load_timeline
from sentinel.models import SegmentState

T0 = 1_797_300_000.0            # the first run's first picture
H = 3600.0


def _run(led: Ledger, run_id: str, start: float, progress_s: float | None, ended: float | None = None) -> None:
    led.create_run(run_id=run_id, camera_id="CAM01", directory=run_id, launched_utc=iso_utc(start), launch_mono=0.0,
                   display_timezone="UTC", app_version="test", anchor_utc=iso_utc(start))
    led.update_run(run_id, last_stream_time_s=progress_s, ended_utc=iso_utc(ended) if ended else None)


def _file(led: Ledger, run_id: str, seq: int, a: float, b: float | None, state: SegmentState = SegmentState.FINALIZED,
          **cols: object) -> str:
    """``b`` None: the file is open (no times in the log yet, only when it was first seen)."""
    times = {"observed_first_utc": iso_utc(a + 1)} if b is None else \
        {"start_utc": iso_utc(a), "end_utc": iso_utc(b), "duration_s": b - a}
    return led.insert_segment(camera_id="CAM01", run_id=run_id, seq=seq, rel_path=f"{run_id}/seg_{seq:06d}.ts",
                              state=SegmentState.ACTIVE if b is None else state, **{**times, **cols})


def _gap(led: Ledger, a: float, b: float, reason: str) -> None:
    with led.tx() as c:
        c.execute("INSERT INTO recording_gaps(camera_id, kind, start_utc, end_utc, duration_s, reason, opened_utc, "
                  "closed_utc) VALUES ('CAM01','between_runs',?,?,?,?,?,?)",
                  (iso_utc(a), iso_utc(b), b - a, reason, iso_utc(a), iso_utc(b)))


def _view(db: Path, now: float, live_since: float | None, live: bool = True) -> Timeline:
    return load_timeline(db, "CAM01", now, hours=(now - T0) / H, live=live, live_slack_s=6000.0, live_since=live_since)


def _spans(tl: Timeline) -> list[tuple[SpanKind, int, int]]:
    """(kind, start, end) in whole seconds after T0."""
    return [(s.kind, round(s.start - T0), round(s.end - T0)) for s in tl.spans]


@pytest.fixture
def led(tmp_path: Path):  # noqa: ANN201
    ledger = Ledger(tmp_path / "sentinel.db")
    yield ledger
    ledger.close()


def test_the_file_open_at_a_restart_is_still_being_checked_not_missing(led: Ledger, tmp_path: Path) -> None:
    """The report: files to 17:13, a restart at 18:00, and the page said nothing was recorded from 17:13 to 18:00."""
    _run(led, "r1", T0, progress_s=2 * H + 2700)               # the copy was made 2 min before the restart
    _file(led, "r1", 0, T0, T0 + H)
    _file(led, "r1", 1, T0 + H, T0 + 2 * H)
    _file(led, "r1", 2, T0 + 2 * H, None)
    restart = T0 + 2 * H + 2820
    tl = _view(tmp_path / "sentinel.db", restart + 120, restart)
    assert _spans(tl) == [(SpanKind.RECORDED, 0, 7200), (SpanKind.PENDING, 7200, 10020), (SpanKind.LIVE, 10020, 10140)]
    assert tl.missing_s == 0 and not tl.interruptions
    assert tl.pending_s == pytest.approx(2820) and tl.recorded_s == pytest.approx(7200 + 120)   # not counted as recorded


def test_a_long_outage_after_an_open_file_is_never_called_being_checked(led: Ledger, tmp_path: Path) -> None:
    _run(led, "r1", T0, progress_s=H + 600)
    _file(led, "r1", 0, T0, T0 + H)
    _file(led, "r1", 1, T0 + H, None)
    restart = T0 + 5 * H                                        # the computer was off for hours
    tl = _view(tmp_path / "sentinel.db", restart + 60, restart)
    assert (SpanKind.PENDING, 3600, 4200) in _spans(tl)
    assert (SpanKind.NO_INFO, 4200, 18000) in _spans(tl)


def test_the_file_being_recorded_now_stays_recording_now(led: Ledger, tmp_path: Path) -> None:
    _run(led, "r1", T0, progress_s=H + 600)
    _file(led, "r1", 0, T0, T0 + H)
    _file(led, "r1", 1, T0 + H, None)
    db, now = tmp_path / "sentinel.db", T0 + H + 800
    for since in (T0, None):                                    # None: the status gives no start of the run
        assert _spans(_view(db, now, since)) == [(SpanKind.RECORDED, 0, 3600), (SpanKind.LIVE, 3600, 4400)]


def test_a_gap_in_the_log_wins_over_an_open_file(led: Ledger, tmp_path: Path) -> None:
    _run(led, "r1", T0, progress_s=H + 600, ended=T0 + H + 600)
    _file(led, "r1", 0, T0, T0 + H)
    _file(led, "r1", 1, T0 + H, None)
    _gap(led, T0 + H + 300, T0 + H + 900, "ffmpeg_error")
    _run(led, "r2", T0 + H + 900, progress_s=H)
    _file(led, "r2", 0, T0 + H + 900, T0 + 2 * H + 900)
    tl = _view(tmp_path / "sentinel.db", T0 + 2 * H + 900, T0 + H + 900)
    assert _spans(tl) == [(SpanKind.RECORDED, 0, 3600), (SpanKind.PENDING, 3600, 3900), (SpanKind.GAP, 3900, 4500),
                          (SpanKind.RECORDED, 4500, 8100)]
    assert tl.missing_s == pytest.approx(600)


def test_a_closed_file_waiting_to_be_sealed_is_not_yet_called_recorded(led: Ledger, tmp_path: Path) -> None:
    """Until now it was plain green, also when Sentinel had given up checking it (V-001)."""
    _run(led, "r1", T0, progress_s=3 * H, ended=T0 + 3 * H)
    _file(led, "r1", 0, T0, T0 + H)
    _file(led, "r1", 1, T0 + H, T0 + 2 * H, SegmentState.CLOSED)
    _file(led, "r1", 2, T0 + 2 * H, T0 + 3 * H, SegmentState.CLOSED, finalize_attempts=5)
    tl = _view(tmp_path / "sentinel.db", T0 + 3 * H, None, live=False)
    assert _spans(tl) == [(SpanKind.RECORDED, 0, 3600), (SpanKind.PENDING, 3600, 7200), (SpanKind.PENDING, 7200, 10800)]
    assert "once it is checked" in tl.spans[1].reason
    assert "V-001" in tl.spans[2].reason and "technical support" in tl.spans[2].reason


def test_an_interrupted_file_before_a_later_run_ends_where_its_run_ended(led: Ledger, tmp_path: Path) -> None:
    """A file of an ended run that start-up has registered only now: 'first seen' is later than the run."""
    _run(led, "r1", T0, progress_s=H + 600, ended=T0 + H + 605)
    _file(led, "r1", 0, T0, T0 + H)
    led.insert_segment(camera_id="CAM01", run_id="r1", seq=1, rel_path="r1/seg_000001.ts",
                       observed_first_utc=iso_utc(T0 + 3 * H))
    _run(led, "r2", T0 + 2 * H, progress_s=H)
    _file(led, "r2", 0, T0 + 2 * H, T0 + 3 * H)
    got = _spans(_view(tmp_path / "sentinel.db", T0 + 3 * H, T0 + 2 * H))
    assert got == [(SpanKind.RECORDED, 0, 3600), (SpanKind.PENDING, 3600, 4200), (SpanKind.NO_INFO, 4200, 7200),
                   (SpanKind.RECORDED, 7200, 10800)]


def test_sealed_files_show_exactly_as_before(led: Ledger, tmp_path: Path) -> None:
    _run(led, "r1", T0, progress_s=2 * H, ended=T0 + 2 * H)
    _file(led, "r1", 0, T0, T0 + H)
    _file(led, "r1", 1, T0 + H, T0 + 2 * H, SegmentState.CORRUPT)
    tl = _view(tmp_path / "sentinel.db", T0 + 2 * H, None, live=False)
    assert _spans(tl) == [(SpanKind.RECORDED, 0, 3600), (SpanKind.DAMAGED, 3600, 7200)] and tl.pending_s == 0
