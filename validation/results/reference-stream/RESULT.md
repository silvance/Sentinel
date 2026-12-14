# Reference stream: first results (2026-12-14)

**What this is.** The reference kit (`validation/tests/reference`) was built and tried on the development
computer. Two trials recorded the reference camera with Sentinel's recorder. Both ends ran on one computer over
the loopback address, with the recorder started from the source tree by the test harness. **These are
development trials of the kit. They are not the real-camera campaign, not a test on a real network, and not a
test of the installed program.** The criteria were written before the first run with Sentinel
(`ACCEPTANCE_CRITERIA.md`) and have not been changed.

| | |
|---|---|
| Sentinel | 0.3.37 source (`src/` as at commit `9e7b5ab`), service started by `tests/integration/harness.py` |
| FFmpeg (recorder) | the bundled `ffmpeg-n9.0.2-48-gd4070a14ce-win64-lgpl-9.0` |
| Settings | sound on, the camera's own sound kept (native sound), 60-second and 30-second files |
| Data set | 1920x1080, 30 pictures a second, key picture every 30, 60 s loop, 4963 kbit/s, H.264 Baseline, SHA-256 `b0173d1a…3324`; `dataset-sentinelcam-1080p30.truth.json` |
| Reference sound | L16, 16 kHz, mono, 20 ms packets (`refsignal.py`, byte for byte Sentinel's test signal) |

## 1. Result against the criteria

| Criterion | `clean-1` (330 s, no faults) | `faults-1` (400 s, six faults) |
|---|---|---|
| REF-V1 every stored picture has the bytes that were sent | PASS, 9,863 of 9,863 | PASS, 10,461 of 10,461 |
| REF-V2 none missing, none extra, none twice or out of order | PASS | PASS |
| REF-V3 start loss 0; at most 0.5 s in flight at a normal stop | PASS, 0 and 0.067 s | PASS, 0 on five connections; 0.067 s |
| **REF-V4 every picture's time stamp is exactly its number's distance after the one before** | **FAIL, 2 off** | **FAIL, 9 off** |
| REF-S1 every stored sound byte equals the reference | PASS, 10,518,400 bytes | PASS, 11,299,200 bytes |
| REF-S2 none missing, none extra, none twice or out of order | PASS | PASS |
| REF-S3 start loss 0; at most 0.5 s in flight at a normal stop | PASS, 0 and 0.04 s | PASS, 0 and 0.02 s |
| REF-S4 sound time stamps continuous except where sound was left out | PASS | PASS, 1 place left out, stepped by exactly the 0.32 s |
| REF-L1 Sentinel's own check of the recording log | PASS, INTACT, 12 of 12 files | PASS, INTACT, 28 of 28 files |
| **Trial** | **FAIL (8 of 9)** | **FAIL (8 of 9)** |

Reports: `runs/clean-1.*`, `runs/faults-1.*` (`.sent.jsonl` is the reference camera's own log). An earlier
70-second shake-down gave the same picture (REF-V4 the only failure); its report was not kept.

Both trials fail, on one criterion, for the reason in 2.1. The criterion stays as written.

## 2. What the trials showed

### 2.1 The first picture of every connection is stored with a time stamp one picture too late (REF-V4)

Every off time stamp is at the start of a connection. FFmpeg gives the first picture of a connection no time
stamp and stores it at the very start of its timeline:

* where the pictures begin first (five of the six connections that recorded), the first picture is stored one
  tick (1/90000 s) before the second, where it should be 3000 ticks before it: two off steps, 1 and 2999;
* where the sound begins first (one connection, by 20 ms), the first picture is stored at the first sound's
  time, 20 ms early: one off step, 4800.

That is 2 off steps in `clean-1` and 9 in `faults-1`. FFmpeg says so itself at each start: "Timestamps are
unset in a packet for stream 0" and "Non-monotonic DTS; previous: 0, current: 0; changing to 1".

It is not caused by the reference camera or by its picture counter:

* the same happens with the counter switched off (`--no-counter`);
* the same happens when FFmpeg records from the camera firmware's own RTSP server built for a PC
  (`host/camsim` of the firmware source 0.19.0, playing the same pictures): stored time stamps 126000, 126001,
  129000, 132000.

So it is how FFmpeg 9.0.2 reads this stream format, and the real camera can be expected to show it. Effect: one
picture per connection is timed wrongly by up to one picture period (33 ms at 30 a second), and where the
pictures begin first, the time Sentinel states for the start of a run's first file is the time of its second
picture. The bytes of the picture are not affected (REF-V1).

### 2.2 A picture freeze that ended on a file boundary is not listed as a gap

In `faults-1` the reference camera sent no pictures for 6.0 s (pictures 1800 to 1979) while the sound went on,
and resumed with a key picture. The freeze spanned a cut time, so FFmpeg ended one file before it and began
the next after it. Sentinel's recording log:

* states the end of the file before as 16:45:53.516 and the start of the file after as 16:45:59.516, both
  right to 0.06 s; the 6 s are visible to someone who compares the two;
* has **no entry in its list of gaps** for these 6 s and no event; the file before carries only the warning
  `duration_mismatch` (its sound copy ran on through the freeze).

Sentinel looks for a hole inside a file, and between two runs; it does not compare the listed end of one file
with the listed start of the next within a run (it does for the sound files). The other four holes of the
trial, all between two runs, are listed as gaps with the right times (table in 2.5).

Whether the real camera can produce this depends on how its pictures resume after a freeze. The firmware's PC
build resumed with a picture that was not a key picture (one run, `--freeze 12,4`); FFmpeg then keeps writing
the same file, the hole is inside it, and Sentinel's check inside a file applies. A camera whose coder restarts
would resume with a key picture, as the reference camera does.

### 2.3 The first sound file of a run is stated to start when the run starts, not when its sound starts

A new viewer of the camera gets the stored pictures since the last key picture at once (up to one second of
them at these settings) and the sound from now on. FFmpeg places both correctly on one timeline, so the first
sound in the file is later than the first picture by that much. The file's own time stamps say so. Sentinel's
log states the start of the first sound file of a run as the start of the run:

| Connection began | First sound in the file, after the stated start |
|---|---|
| at a key picture (`clean-1`; first run of `faults-1`) | 0.027 s; 0.007 s |
| 0.1 s after a key picture | 0.087 s |
| about 0.5 s after a key picture (two runs) | 0.467 s; 0.527 s |

For every later sound file of a run the stated start is the time of its first sound. With the file's own time
stamps taken into account, the first sound of every one of the 20 sound files is within 0.003 to 0.007 s of
the reference (`first_sound_in_a_file_by_its_own_time_stamps_minus_reference_s`), on one computer.

### 2.4 Time stamps in the video file against the native sound file: up to 64 ms apart (the cause of F-AUD-8)

The video files also hold Sentinel's AAC copy of the sound. The AAC coder's first packet is timed 64 ms before
the first sound (1024 samples at 16 kHz). When the sound begins less than 64 ms after the timeline's zero, that
packet would be before zero, and FFmpeg moves **everything in the video file** later by the difference. The
native sound file is not moved. Measured: 37.3 ms, 57.3 ms and 64.0 ms in the three runs whose sound began
within 64 ms; 0 in the three runs whose sound began later.

Effects, all of at most 64 ms:

* the time stamps of the pictures and of the native sound of one run differ by that amount;
* the time Sentinel states for the start of every video file after the first of that run is late by it (+39 to
  +70 ms against the reference in these runs, against +3 to +7 ms in runs without the shift).

Inside the video file, pictures and AAC sound keep their relation. This explains finding F-AUD-8 of
`10_LIMITATIONS_AND_FINDINGS.md` ("with sound on, every file after the first in a connection has a start time
about one AAC frame late") and shows when it happens: only when a connection begins within about two pictures
after a key picture.

### 2.5 What the fault trial showed besides

| Fault of the reference camera | Pictures not stored | In Sentinel's recording log |
|---|---|---|
| pictures frozen 5 s, sound goes on | 6.000 s | **not listed as a gap** (2.2); the same run goes on |
| 0.3 s of sound left out | none (16 sound packets not sent) | warning: 0.32 s of sound missing inside the file, at the right place |
| nothing sent for 8 s, connection kept | 9.000 s | run ended, gap of 8.922 s |
| connection dropped | 1.000 s | run ended, gap of 0.968 s |
| camera not reachable for 12 s | 17.000 s | run ended, one failed attempt, gap of 17.032 s |
| camera restart, 10 s | 17.000 s | run ended, one failed attempt, gap of 17.032 s |

* Every picture and every sound packet the reference camera sent on a connection, up to the fault that ended
  it, is in the files (start loss 0, end loss 0 on the four connections ended by a fault). No file was cut off
  or unreadable.
* The stated starts and ends of the four listed gaps are within 0.07 s of the reference.
* At a normal stop, 2 pictures (0.067 s) and 1 or 2 sound packets (0.02, 0.04 s) that had been sent were not
  stored.
* After "not reachable" and "restart" the recorder was connected again 5.5 s and 7.6 s after the reference
  camera was back.

## 3. Is the reference camera's format the camera's format?

`format_probe.py` described the reference camera and the firmware's own RTSP server (`host/camsim`, firmware
source 0.19.0 at its commit `b1cd2f3`, run in WSL, playing the same pictures). `format/comparison.txt`: **53
properties the same, 4 different**:

| Different | Firmware's server | Reference camera | |
|---|---|---|---|
| server name, SDP session name | `SentinelCam-sim` | `SentinelRefCam` | on purpose; `--server-name` |
| picture counter | none | present | on purpose; `--no-counter` |
| time stamp steps seen in 14 s | 2 | 1 | the PC build's pictures are timed by its clock; the reference's are exact |

The same: every reply and status code tried (including the refusals of a UDP transport and of an unknown
method), the SDP, payload types, packet sizes, FU-A fragments of 1398 bytes, no access unit delimiters, the
marker bit, the pictures sent at once to a new viewer, the sender reports and their interval, 640-byte sound
packets every 20 ms.

**Limit.** The firmware's PC build is the firmware's network code on a PC. It is not the camera: no sensor, no
hardware coder, no microphone. The probe of the real camera (README, step 3) is still to do and decides this
question.

## 4. Changes to the checker after the first reports

The first reports of both trials are in this folder's history (`clean-1` in commit `8526a1e`, `faults-1` in
`ac60c2d`). `refcheck.py` was then changed, and both recordings were checked again without recording anything
(`trial_local.py --recheck`); the reports here are the second check. The verdicts are the same.

* REF-S4's exception ("except where the reference camera left sound out") was applied by counting such
  places; it is now applied at the place itself, and whether the time stamp steps by exactly what was left out
  is reported. This is stricter. The first `faults-1` report showed "off: 1" with a pass; that one step is the
  place where sound was left out.
* New reported sections, not judged: every hole in the stored pictures with whether the recording log lists a
  gap for it (2.2), and when the first sound of each file is by the file's own time stamps (2.3).
* `make_reference.py` no longer writes this computer's folder names into `truth.json`.

The kit's own tests: `test_reference_kit.py`, 11 passed.

## 5. Not done

* The reference camera on a second computer over a real network, recorded by the installed program.
* The probe of the real camera's format, and a data set made from the real camera's own coded pictures.
* A long run: one-hour files, 72 hours.
* A trial with the login switched on (the Digest login is covered only by the kit's own tests).
* A freeze that ends inside a file; a fault while a file is being finished; loss of power.
* A clock on the reference device that differs from the recorder's (two computers).

## 6. For the findings register

Observations 2.1 to 2.4 are about Sentinel 0.3.37 with FFmpeg 9.0.2 and are not in
`10_LIMITATIONS_AND_FINDINGS.md`, which is the record of the assessment of 0.3.33 and is not rewritten here.
They are listed in `14_PLAN_TO_SUBMISSION.md`, Phase 3, for the next issue of the register:

| ID | Observation | Section |
|---|---|---|
| F-REF-1 | The first picture of every connection has no time stamp of its own and is stored up to 33 ms off | 2.1 |
| F-REF-2 | A picture hole that falls between two files of one run is not listed as a gap | 2.2 |
| F-REF-3 | The first sound file of a run is stated to start up to one key-picture interval before its sound | 2.3 |
| F-REF-4 | Video-file time stamps are up to 64 ms later than the native sound file's (cause of F-AUD-8) | 2.4 |

One-computer development trials established them; each needs to be seen again on the test network before it
is stated about the installed program with the real camera.

## 7. After the changes for F-REF-2 and F-REF-3 (2026-12-14, development of 0.3.38)

Two short trials of the same kind (one computer, loopback, recorder from the source tree, bundled FFmpeg) were
run against the changed recorder, branch `work/findings-0.3.38`, commit `c86723e` (the version number in the
reports is still 0.3.37: it has not been raised). They show the two changes end to end. They do not replace
the trials above, and nothing here was tried on a network or with the real camera.

| Trial | Script | Criteria | What it shows |
|---|---|---|---|
| `freeze-boundary-2` (110 s, 30-second files) | `scripts/freeze-boundary.txt`: pictures frozen for 5 s from second 60, across a cut time | 9 of 9 pass | **F-REF-2:** the 6.000 s hole between `seg_000001.ts` and `seg_000002.ts` of one run is now listed: a `within_segment` gap of 6.000 s, reason `timestamp_discontinuity_at_boundary`, and `seg_000002.ts` carries the warning `timestamp_gap_before_segment_start`. The gap's times are 0.070 s later than the reference camera's, as the other gaps' are |
| `reconnect-2` (130 s, 30-second files) | `scripts/reconnect.txt`: connection dropped at second 40, camera offline 2 s at second 80 | 8 of 9 pass; REF-V4 fails as before (F-REF-1: 4 time stamps off, all among the first two pictures of a connection) | **F-REF-3:** the first sound file of the second and third run is stated to start 0.687 s and 0.127 s after the run's start, where its sound starts. The first sound in each of the 6 sound files is 0.000 s after the file's stated start (before: 0.087, 0.467 and 0.527 s), and each file's stated start is 0.003 to 0.008 s from the reference camera's time for that sound |

* In `freeze-boundary-2` REF-V4 passed: the first picture of its one connection was stored at the right distance
  from the second. FFmpeg printed the same message about a missing time stamp. So F-REF-1 does not show on every
  connection. (The other three trials had 15 such time stamps over 11 connections; which connections had none
  was not counted.) It is not fixed.
* Unit tests: `tests/unit/test_time_review_findings.py` (a hole between two files is a gap; files that follow
  each other have none; a run's first file has no file before it) and `tests/unit/test_native_audio.py` (a run's
  first sound file starts when its sound starts; the listed start stays where the file's own time stamps do not
  account for the difference).
* F-REF-1 and F-REF-4 are unchanged.
