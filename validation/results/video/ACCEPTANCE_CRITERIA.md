# TC-VID / TC-TIME: acceptance criteria (written before any recording run)

Written 2026-12-11, before the first run of `validation/tests/video/run_video_validation.py`, and committed
before results were produced, so that the git history shows the criteria were fixed first. They are taken from
`validation/03_FORENSIC_CLAIMS.md` (CL-01, CL-03, CL-04, CL-05) and docs/03 §4.2/§4.5 as written. Where a claim
gives no number, the interpretation used is stated here, before running, and marked **[interpretation]**.

Ground truth: `refstream.py` generates every picture in Python and computes SHA-256 of its raw yuv420p bytes
(Y, U, V planes, no padding) before FFmpeg encodes it; the frame index is in the picture (barcode). The
reference is lossless H.264 (verified: decoding it gives exactly Python's bytes, else the run stops). The
emission (send) time of every picture is logged by the test camera process on the PC's wall clock
(`time.time()` after `sendall()` returned).

Cases (each run 3 times): `clean4` (4 s files, ~40 s), `clean10` (10 s files, ~45 s), `outage` (camera
offline 8 s: clients dropped and connections refused, then back; 4 s files), `freeze` (connection kept, no
data for 8 s, recorder timeouts long enough that FFmpeg keeps the connection: stall 15 s, I/O 30 s; 4 s files),
`stall` (connection kept, no data for 10 s, harness default timeouts: stall 6 s, I/O 4 s, so FFmpeg times out;
4 s files).

"Planned" gap reasons are `sentinel.db.PLANNED_GAP_REASONS` = {scheduled_pause, motion_idle}.

| ID | Claim, citation | Assertion (PASS only if all hold) |
|---|---|---|
| TC-VID-01 | CL-01 Accept ("every stored picture decodes to exactly the reference picture (per-picture SHA-256 equal)") | For every stored file of every run: every decoded picture's barcode is valid, and SHA-256 of its decoded raw bytes equals Python's ground truth for that index. Every stored index was sent by the test camera. Any difference: FAIL, with file and index. |
| TC-VID-02 | CL-01 Expected ("every coded picture received is written unchanged") | For every stored file, the bytes of every coded picture (video PES payload, extracted by the stdlib demuxer `tsparse.py`, no FFmpeg) have the same SHA-256 as the coded picture of the same index in the reference stream. Any difference: FAIL. |
| TC-VID-03 | CL-03 Accept ("the per-picture hashes equal hashes computed from the known reference pictures ... for every picture") | For every stored file: a per-picture sidecar exists (after the deferred work is completed by Sentinel's own `IntegrityWorker.hash_segment`, as the service does at its next start); its number of lines equals the number of pictures decoded; line k's SHA-256 equals Python's ground truth for the index of decoded picture k. Any mismatch: FAIL. A file left without sidecar: PARTIAL for that run. |
| TC-VID-04 | CL-05 Expected ("consecutive files of a run are contiguous"), CL-01 Accept ("for all pictures between the first and last stored picture of each run") | Within each recording run, the frame indices across its files in order are strictly consecutive (+1 each step): no duplicate, no reordering, no missing index, including across every file boundary. Ledger times: start_utc(N+1) = end_utc(N) within 1 ms **[interpretation of docs/03 §4.2 "exactly"; 1 ms allows for microsecond ISO rounding]**. |
| TC-VID-05 | CL-05 Accept ("no stored picture is duplicated"); completeness definition in 03_FORENSIC_CLAIMS §1 | Across all runs of a case, no index is stored twice. Counts are reported: pictures sent to the recorder, stored, lost at start-up (sent on a connection before that run's first stored picture), lost inside runs, lost between runs (split into not sent by the camera, and sent but not stored), lost at stop (sent after the last stored picture). Lost inside a run must be 0 (= TC-VID-04). Start-up and stop losses have no threshold in the claims: they are measured and reported, and each picture lost at stop must lie in the gap opened at stop (as TC-VID-06). |
| TC-VID-06 | CL-05 Accept (all four bullets) | (a) every index missing between the first and last stored picture of the case has its due time (camera schedule, wall clock) inside a recorded gap [start_utc − 0.5 s, end_utc + 0.5 s] whose reason is not planned **[interpretation: ±0.5 s tolerance, the CL-04/CL-05 tolerance]**; (b) no gap overlaps stored footage by more than 0.5 s, checked twice: Sentinel's own segment intervals against its gap intervals, and the measured send time of every stored picture against the gap intervals; (c) segments plus gaps cover [first segment start_utc, last segment end_utc] with no uncovered interval longer than 0.5 s **[interpretation: CL-05 gives no number]**; (d) for outage/freeze/stall, at least one gap with a non-planned reason covers the outage. For clean cases (a), (d) are vacuous. |
| TC-TIME-01 | CL-04 Accept ("within ±0.5 s of its emission time ... every exceedance is either flagged on the file or is a FAIL"), docs/03 §4.5 step 5 | For every stored picture, assigned time = file `start_utc` + (picture PTS − first PTS in the file)/90 000, plus the run's `timeline_shift_s` for pictures after `timeline_break_stream_s` in the file that contains the break. error = assigned − send time (t_after of that picture's send on the recorder's connection). PASS if \|error\| ≤ 0.5 s for every picture, or if every picture exceeding it is in a file flagged with `clock_anomaly = 1` or a warning in {time_correction_limited, time_correction_held, lead_in_unverified} (docs/03 §4.5 step 3). Report min, max, mean, per file; each case 3 runs, all reported. |

Verdict per test case = PASS if every run passes, FAIL if any run fails (with that run's measurements), and the
runs are listed individually. A timing failure is repeated (VBRIEF rule 9) and all repetitions are reported;
a later passing repetition does not remove an earlier failure.

## Clarification added before the outage, freeze and stall cases were first run

Added after one smoke run of `clean4` only (run `clean4_r0`, kept out of the results; it passed every check), and
before any outage, freeze or stall case had been run. It does not loosen any criterion:

* TC-VID-06 (b) is evaluated three ways and each is reported: (1) ledger segment spans against gap intervals,
  (2) Sentinel's assigned time of every stored picture (TC-TIME-01 formula) against gap intervals, (3) the
  measured send time of every stored picture against gap intervals. "Stored footage" in CL-05 means pictures;
  a file's span legitimately contains a `within_segment` gap that lies between two of its pictures, so for a
  `within_segment` gap, overlap (1) with the file that holds it is reported but not counted as a failure;
  (2) and (3) apply to every gap without exception, and (1) applies to every other gap and file.

## Case added after the first matrix (2026-12-12, before it was run)

`stall_defaults`: like `stall`, but with the shipped recording timeouts (`config.py` defaults: connect 20 s,
stall 15 s, I/O 10 s, stop grace 8 s, back-off 1-30 s) and a 25 s freeze. Added because the `stall` case
(harness test timeouts) showed pictures delivered to a connection attempt that was then abandoned
(`connect_timeout`); this case measures whether that happens with the shipped settings. Same criteria
(TC-VID-01..06, TC-TIME-01), unchanged. Three runs.
