# F-VID-1 re-run: the connect timeout no longer ends a connection that is recording

Branch `fix/vid1-connect-timeout`, on `validation/0.3.33` (0cb3d91). Run 2026-12-12 by the developer's assistant.
Not an independent evaluation. The validation scripts (`validation/tests/video/*.py`) and the acceptance criteria
(`validation/results/video/ACCEPTANCE_CRITERIA.md`) were used unchanged. Recorder FFmpeg: the bundled n9.0.2
(`SENTINEL_TEST_TOOLS_DIR=<repo>/dist/Sentinel/ffmpeg`); check decoder: the system FFmpeg 9.0.1, as before.

## Root cause (evidence in `root_cause/`)

* FFmpeg holds a new connection's first 5 s of media in memory while it analyses the stream. Until then it writes
  nothing and reports nothing. The debug log shows `max_analyze_duration 5000000 reached` 5.4 s after the first
  data. It then writes the held media in one burst (segment 0 complete at once), and its first `-progress` report
  (`out_time_us=6200000`) comes about 1 s after that.
* This happens on every connection, frozen or not (`normal_connect_debug.log`: first report 6.5 s after launch).
* The supervisor counted media only from progress reports. It ended an attempt as `connect_timeout` if none had
  come within `connect_timeout_s` of the launch. A camera that began sending less than about 6.4 s before that
  deadline was therefore ended while it was being recorded.
* In stall_defaults the second attempt connects about 11 s into the 25 s freeze. The camera resumes 13.7 s after
  the connect, so the first report is due at about 20.1 s, against a 20 s deadline. That is why some runs failed
  and others passed.
* The killed attempt had already written 89 pictures, but no report had been read. The run had no anchor, so its
  files were timed from the file date: seg 0 was written in the burst, so its date is late.
* The test agent's guess (stream time never above 0) was not the cause: no progress report arrived at all.
* Windows process I/O counters do not count FFmpeg's socket reads (`iocounters_probe.py`: ReadTransferCount
  stays 0), so they cannot show reception during the analysis.

## Fix

* `recorder/supervisor.py`:
  * bytes written to the run's files count as media for the connect timeout (`flush_packets=1` writes each packet
    through);
  * an attempt ends as `connect_timeout` only when nothing has been written by `connect_timeout_s` + 10 s
    (`STREAM_ANALYSIS_ALLOWANCE_S`), so media received within `connect_timeout_s` is written and seen first;
  * written output that stops growing without any progress report ends as a stall.
* `recorder/finalizer.py`: a file timed from the file date (no stream timing at all) also gets
  `clock_anomaly = 1`. The export says so, with a text that does not claim a clock change.

## Before (unchanged 0.3.33 code, `before/`)

`record_cases.py WORK --cases stall_defaults,stall --reps 1,2,3`, then `analyze.py WORK before`:

| Run | TC-VID-04 | TC-VID-05 | TC-VID-06 | TC-TIME-01 | Runs (end reasons) | Gap after the first run | Delivered, not stored |
|---|---|---|---|---|---|---|---|
| stall_defaults r1 | **FAIL** | PASS | **FAIL** | **FAIL** (60 pictures +1.27 s, `time_from_file_mtime`) | source_ended, **connect_timeout**, graceful_stop | 26.31 s (camera frozen 25.0 s) + a 2.87 s connect_timeout gap | 3 |
| stall_defaults r2 | PASS | PASS | PASS | PASS | source_ended, graceful_stop | 25.13 s | 1 |
| stall_defaults r3 | PASS | PASS | PASS | PASS | source_ended, graceful_stop | 25.13 s | 1 |
| stall r1 | PASS | PASS | PASS | PASS | source_ended, **connect_timeout**, graceful_stop | **16.11 s** (frozen 10.0 s) | **71** |
| stall r2 | PASS | PASS | PASS | PASS | same | **16.12 s** | **73** |
| stall r3 | PASS | PASS | PASS | PASS | same | **16.13 s** | **73** |

Finding 1 was reproduced in 1 of 3 runs (r1: a 1.27 s gap over footage, two files overlapping, 60 pictures
+1.27 s off). Finding 3 was reproduced in 3 of 3 runs.

## After (fixed code, `after/`)

`record_cases.py WORK --cases stall_defaults,stall,outage,freeze --reps 1,2,3`, then `analyze.py WORK after`:

| Run | TC-VID-01 | TC-VID-03 | TC-VID-04 | TC-VID-05 | TC-VID-06 | TC-TIME-01 | Runs (end reasons) | Gap after the first run | Delivered, not stored |
|---|---|---|---|---|---|---|---|---|---|
| stall_defaults r1 | PASS | PASS | PASS | PASS | PASS | PASS | source_ended, graceful_stop | 25.10 s (frozen 25.0 s) | 1 |
| stall_defaults r2 | PASS | PASS | PASS | PASS | PASS | PASS | same | 25.12 s | 1 |
| stall_defaults r3 | PASS | PASS | PASS | PASS | PASS | PASS | same | 25.13 s | 1 |
| stall r1 | PASS | PASS | PASS | PASS | PASS | PASS | source_ended, graceful_stop | 10.11 s (frozen 10.0 s) | 1 |
| stall r2 | PASS | PASS | PASS | PASS | PASS | PASS | same | 10.11 s | 1 |
| stall r3 | PASS | PASS | PASS | PASS | PASS | PASS | same | 10.12 s | 1 |
| outage r1-r3 | PASS | PASS | PASS | PASS | PASS | PASS | source_ended, ffmpeg_error, graceful_stop | 9.14 / 8.15 / 9.16 s (offline 8.0 s) | 0 |
| freeze r1-r3 | FAIL | FAIL | **FAIL** | PASS | PASS | PASS | graceful_stop | (within-file gap) | 0 |

* stall_defaults and stall: every criterion passes in all six runs.
  * No attempt was ended as `connect_timeout`. The attempt made during the freeze recorded.
  * No file was timed from the file date.
  * No gap overlaps footage: the worst send-time overlap was 0.081 s.
  * The stall gap is 10.1 s for a 10.0 s freeze, against 16.1 s before.
  * Picture time error: +0.068 to +0.124 s, none above 0.5 s.
* The one picture delivered but not stored in these runs went to the first connection after FFmpeg had already
  given it up (index 403 and 628, `lost_after_last` of the first run). The camera sent it to a closed connection,
  so the recorder could not have stored it. The original report records the same thing (1-3 pictures).
* freeze: the result is the same as in `validation/results/video/REPORT.md`, and the fix does not touch it.
  * TC-VID-04 fails only because of the criterion's wording (finding 4). The 120 missing pictures were never sent
    by the camera, and they lie in the recorded within-file gap. No delivered picture was lost.
  * TC-VID-01/03 fail on pictures 373/374, which decode to concealed content (finding 2, a separate finding).
* outage: passes, as before.

## Regression tests (in `tests/`)

* `tests/unit/test_connect_timeout_analysis.py`. A stand-in for FFmpeg with exact timing, driven by the real
  supervisor loop. The first test fails on the old code (`CONNECT_TIMEOUT is not GRACEFUL_STOP`).
  * Media written after `connect_timeout_s` keeps the attempt.
  * Written output counts before the first progress report.
  * A camera that never sends is still a `connect_timeout`.
  * Output that stops growing without progress is a stall.
  * A file timed from its date has `clock_anomaly = 1`; this fails on the old finaliser.
* `tests/integration/test_connect_during_freeze.py` uses real FFmpeg. The recorder connects while the camera is
  frozen, and the camera resumes 2.5 s later with a 4 s connect timeout. On the old code it fails: in 40 s nothing
  is recorded, because each retry is also ended before FFmpeg finishes its 5 s analysis.

## Residual

* A camera that starts sending only after a connection has been silent for `connect_timeout_s`, and within the
  last ~6 s before `connect_timeout_s` + 10 s, is still ended as `connect_timeout`. The media FFmpeg held is lost.
  * FFmpeg gives no sign of reception while it analyses, so this window cannot be closed from outside.
  * Observed but not measured further: during the analysis, FFmpeg's first read timeout (`-rw_timeout`, 10 s) is
    not fatal (`Could not detect TS packet size`), and FFmpeg goes on waiting.
* A camera that accepts the connection and never sends is detected 10 s later than before (30 s instead of 20 s
  with the shipped settings).

## Other tests run (fixed code, bundled FFmpeg as the recorder's)

* `tests/integration/test_recorder_faults.py`, `tests/integration/test_unattended.py`,
  `tests/integration/test_connect_during_freeze.py` and `tests/unit/test_connect_timeout_analysis.py`, together:
  25 passed, 1 failed.
  * The failure was `test_unattended.py::test_camera_never_reachable_is_r001`. It slept 3 s and then expected 3
    attempts at a refused port with a 2 s connect timeout. On the old code those attempts were killed at 2 s. Now
    each one lasts until FFmpeg itself fails to connect, about 5.5 s on Windows loopback.
  * The test now waits up to 40 s for the 3 attempts. After that change, `test_unattended.py` alone: 7 passed.
  * With the shipped settings nothing changes here: FFmpeg's connect failure comes well before 20 s.
* Unit tests of the modules touched (recorder, finaliser, export, archive, time; 26 files): 408 passed, 1 skipped
  (symbolic links need a privilege).
