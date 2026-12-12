# TC-VID / TC-TIME: video fidelity, completeness and time against ground truth

Sentinel 0.3.33 (dc33229). Run 2026-12-11 by the developer's assistant, for the developer. Not an independent
evaluation. The criteria, procedure and expected results per test case are in `ACCEPTANCE_CRITERIA.md`,
committed before any recording run (commit 2221c5b). The artifacts per run are `runs/<run>.json` and
`pictures/<run>.csv`; `summary.json` and `time_per_file.csv` hold the aggregates, and `environment.json` the
binaries' SHA-256.

**Headline.** Sentinel stored every coded picture it received byte for byte, in all 18 runs. There are three
real problems, all in fault cases:
* With the shipped timeouts, the recorder ended a connection that was in fact recording (2 of 3 runs). Those
  files were then timed 1.28 s wrong and overlap each other, and a gap row covers stored footage.
* Two pictures after every freeze decode to wrong content, and nothing in Sentinel marks them.
* In the stall case with the test timeouts, 4.7 s of pictures that reached the PC were thrown away, and the gap
  blames the camera for that time.

## Method

**Ground truth**
* Python (standard library only) generated 1,500 pictures: 320x240, yuv420p, 15 per second. Each carries a
  32-bit barcode with its index and check bits, plus a noise patch that differs in every picture.
* Python computed the SHA-256 of each picture's raw bytes before FFmpeg saw it. The SHA-256 of the whole list is
  `e4a0d0da…0390fb`.
* The system FFmpeg 9.0.1 encoded them losslessly (libx264 `-qp 0`, High 4:4:4 Predictive, a key picture every
  second, no B pictures) into `ref.ts`, SHA-256 `b1756665…2ee0b6`.
* Losslessness was checked first, and passed: both the system 9.0.1 decoder and the bundled n9.0.2 decoder
  returned all 1,500 pictures equal to Python's bytes.

**Test camera**
* A separate Python process sends each picture's chunk over TCP on loopback, paced at 15 per second.
* The send time is `time.time()` right after `sendall()` returns, on the same clock the recorder reads. The write
  took 25 µs to 2.7 ms (typically about 60 µs), so the send time is accurate to about 3 ms.
* A new connection starts at the next key picture. During faults the schedule keeps running, and the skipped
  pictures are logged as not sent.

**Recorder**
* The real `RecorderService`, run through the integration harness, using the bundled FFmpeg n9.0.2 as delivered.
* Deferred picture hashes not finished at stop were completed with Sentinel's own `IntegrityWorker.hash_segment`.
* The recording log verified intact after every run.

**Checks**
* The stored files were demuxed by a Python parser (no FFmpeg) and decoded by the system FFmpeg, a different
  build from the recorder's.
* Each decoded picture was hashed in Python and identified by its barcode.

**Cases, 3 runs each, 18 runs in all:**
* clean with 4 s files;
* clean with 10 s files;
* camera offline 8 s;
* freeze 8 s with long timeouts;
* stall 10 s with the harness's test timeouts;
* `stall_defaults`: a 25 s freeze with the shipped timeouts.

CPU load during the runs was 1–42 %, with other test agents running.

## Verdicts

| ID | Claim | Verdict | Detail |
|---|---|---|---|
| TC-VID-01: decoded picture equals ground truth | CL-01 | **FAIL** | freeze, 3 of 3 runs: pictures 373 and 374 decode to concealed (wrong) content. 16,026 of 16,032 stored pictures are exact; the other 15 runs pass. |
| TC-VID-02: stored coded bytes equal sent coded bytes (no FFmpeg) | CL-01 | PASS | 18 of 18 runs, every picture |
| TC-VID-03: Sentinel's per-picture hash equals ground truth | CL-03 | **FAIL** | the same 6 freeze pictures. Sentinel's hashes match the check decoder for every picture. |
| TC-VID-04: indices consecutive inside a run; files contiguous within 1 ms | CL-05 / CL-01 | **FAIL** | freeze, 3 runs: fails only because of the criterion's wording (120 pictures the camera never sent). stall_defaults r2/r3: real failures, two files of one run overlap by 1.21 s. |
| TC-VID-05: no duplicates; nothing lost inside a run | CL-05 | PASS | all 18 runs |
| TC-VID-06: missing pictures inside a non-planned gap; no gap over footage > 0.5 s | CL-05 | **FAIL** | stall_defaults r2 and r3: a gap covers stored footage by 1.277 s and 1.270 s. The other 16 runs pass. |
| TC-TIME-01: assigned time within ±0.5 s of send time, or file flagged | CL-04 | **FAIL** | stall_defaults r2 and r3: 60 pictures each are +1.27 s off. Their files carry only `time_from_file_mtime`, which is not in the pre-set flag list. The other 16 runs pass. |

**Time across the 15 runs of the first five cases (9,469 pictures):**
* the error was between +0.068 s and +0.127 s, mean +0.086 s, never negative;
* per-file means ranged from +0.068 to +0.127 s, and no picture exceeded 0.5 s;
* the three repetitions of each case differ by at most 0.02 s in the mean.

**Picture counts per run:**

| Case | Sent | Stored | Lost at start-up | Lost at stop | Missing in between |
|---|---|---|---|---|---|
| clean, 4 s files | 612–613 | 608–609 | 0 | 4 | 0 |
| clean, 10 s files | 688 | 684 | 0 | 4 | 0 |
| outage | 623–624 | 619–620 | 0 | 4 | 137, none ever delivered |
| freeze | 704–706 | 700–702 | 0 | 4 | 120, none ever delivered |
| stall | 618–621 | 543–544 | 0 | 4 | 170 never sent, plus 71–73 delivered but not stored |
| stall_defaults | 806–852 | 799–847 | 0 | 4 | 377–423 |

The 4 pictures lost at stop (about 0.27 s) are always inside the gap opened at stop. In stall_defaults, 1–3
delivered pictures were not stored. In r2/r3 the killed attempt also lost 46–47 more pictures after it (see
finding 1).

## Failures and their evidentiary significance

1. **With the shipped timeouts, the recorder ends a connection that is recording** (stall_defaults r2 and r3;
   r1 was fine).
   * A connection attempt made during the camera freeze did receive and store 89 pictures after the camera
     resumed. The recorder still ended it as `connect_timeout`, 20 s after it started. The agent's unconfirmed
     guess is that FFmpeg's progress output never showed a stream time above 0.
   * Its two files were then timed from the file's modification time (warning `time_from_file_mtime`):
     * 60 pictures are +1.277 s off;
     * file 0 ends 1.21 s after file 1 starts, inside the same run;
     * the preceding `source_ended` gap covers 1.28 s of stored footage.
   * The forced end opened a further 3.1 s `connect_timeout` gap. In it, 46–47 pictures were lost: some were
     already delivered, some were sent after the camera came back, and some waited for the next key picture.
   * **Significance:** recorder-caused loss, wrong times and a gap over footage, all with the shipped settings.
     CL-04 and CL-05 are not met in these runs.
   * Reproduce with `record_cases.py WORK --cases stall_defaults`.
2. **Pictures after a freeze that ends mid-group decode to wrong content, unflagged** (freeze, 3 of 3).
   * The camera resumed with pictures 373 and 374, which are predicted pictures whose reference pictures were
     never sent.
   * Sentinel stored them byte for byte. Both FFmpeg builds decode them to concealed pictures (about 80 % of
     bytes wrong, barcode unreadable), and Sentinel's per-picture hashes seal that concealed output.
   * No warning or event marks them. The decoder is silent even at warning level, and the decoded-picture count
     equals the packet count, so the 0.3.29 check cannot see it.
   * CL-03 says it does not hold for damaged streams, but nothing tells the examiner this exclusion applies;
     only the adjacent within-file gap row hints at it.
   * A real camera that sends a key picture every 2–4 s could have many such pictures after each interruption.
3. **Delivered pictures discarded; the gap blames the camera** (stall, harness test timeouts, 3 of 3).
   * An attempt connected during the freeze, received 4.7 s (70–72 pictures) after the camera resumed, wrote
     nothing, and was ended at the 10 s connect timeout.
   * The log shows one 16.1 s gap with reason `source_ended`, but the camera was frozen for only 10.0 s.
   * CL-05's acceptance bullets pass. Its completeness definition ("every unit the source delivered while
     recording is stored") does not, if a connection attempt counts as recording.
4. **Freeze: TC-VID-04 fails because of the criterion's wording, not a recorder loss.** All 120 missing
   pictures were never sent and lie inside a recorded 8.067 s within-file gap. CL-01's acceptance text should
   allow for camera-side loss while a file is open. The criterion stays as written; this is recorded as a
   wording issue.
5. **Timing bias and a noisy flag.**
   * Assigned times are consistently 68–127 ms late against the send time on loopback. The documents quote
     ≤ 0.04 s from simulation.
   * `time_correction_limited` was set on 25 of 198 files on a healthy loopback stream with no drift, so it does
     not single out genuine timing problems.
6. **Outage: covered correctly.** The gap is 9.14–9.17 s for an 8.0 s outage, and no delivered picture was lost.

## What could not be tested, and why

* **RTSP/RTP input:** no real camera or RTSP server; the harness supports only TCP MPEG-TS
  (`development_source`), a setup CL-01 itself lists as not supported.
* **Camera-typical streams:** only lossless 320x240 H.264 at 15 per second was used. Not covered: Main/High
  profile, H.265, higher resolutions, longer key-picture intervals.
* **Time on separate machines:** sender and recorder share one clock, so clock offset, clock steps, drift and
  network latency were not tested. Runs were at most 86 s.
* **Joining mid-group and corrupted packets:** not tested.
* **The built program:** not tested; the recorder ran from source with the bundled FFmpeg binaries.

## Existing repository tests: consistency, not correctness

| Test | What it compares | Classification |
|---|---|---|
| `test_media_hashing.py` | TS against its MP4 remux, both decoded by FFmpeg | consistency |
| `test_recorder_faults.py`: continuous, disconnect, offline, stall, short_freeze | recording-log rows against each other | self-consistency |
| `test_time_accuracy.py` | `end_utc` against `observed_closed_utc`, which the recorder measures itself | self-consistency |
| `test_first_segment_time_matches_wall_clock` | the test's own clock, 3 s window | independent but coarse |
| `test_absorbed_freeze` | the test's own clock, ±1.5 s | independent but coarse |
| `test_independent_verifier_media` / `sentinel_verify frames` | per-picture hashes recomputed with the same FFmpeg decoder family | consistency |
| `test_hevc_camera` | hash present; export derivative hash | consistency |
| self-test `picture_hash` | one raw black picture against a constant | independent known answer, but no H.264 decoding |

No existing test compared stored pictures, per-picture hashes or picture times against independently generated
ground truth.

## How to reproduce

From the repository root:
1. `python validation/tests/video/refstream.py WORK/ref --seconds 100`
2. With `PYTHONPATH="src;tests;tests/unit;tests/integration"` and
   `SENTINEL_TEST_TOOLS_DIR="<repo>/dist/Sentinel/ffmpeg"`:
   * `python validation/tests/video/record_cases.py WORK --cases clean4,clean10,outage,freeze,stall --reps 1,2,3`
   * `python validation/tests/video/record_cases.py WORK --cases stall_defaults --reps 1,2,3`
3. `python validation/tests/video/analyze.py WORK validation/results/video`
