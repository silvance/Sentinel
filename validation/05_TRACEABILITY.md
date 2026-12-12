# Sentinel 0.3.33: requirements traceability matrix

Each assertion of 04_REQUIREMENTS_AND_ASSERTIONS.md is mapped to:
* its justification (claim and reference);
* the code;
* the test cases;
* the expected and actual results;
* the artifacts;
* the limits;
* a status.

Statuses:
* **PASS:** all runs met the criterion fixed beforehand.
* **FAIL:** at least one run did not.
* **PARTIAL:** passes with a stated exception or only in part of the conditions.
* **UNTESTED:** written or inspected, not run.
* **N/A:** not applicable to this version.

Results are from 2026-12-11/12, on the development PC, run by the developer's assistant. Failures marked
**reproduced** were run a second time by the assistant coordinating the work, with the same outcome.

Artifact paths are relative to `validation/`.

## Acquisition

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-ACQ-01 stored picture decodes to the source picture | CL-01; STD-SWGDE-V-08 | recorder/ffmpeg_cmd.py | TC-VID-01, TC-VID-02 | every stored picture identical to the reference | coded bytes identical to those sent in 18/18 runs (TC-VID-02). Decoded pictures identical except 2 per freeze (3/3 freeze runs): predicted pictures whose references were never sent decode to concealed content (**reproduced**) | **PARTIAL** | results/video/ | TCP MPEG-TS source, not RTSP; lossless 320x240 test stream |
| A-ACQ-02 no missing picture inside a run | CL-01, CL-05; STD-CFTT-08 | recorder/supervisor.py | TC-VID-04, -05 | none missing between first and last stored picture of a run | PASS in 16/18 runs. Stall with shipped timeouts (2/3): a working connection ended by the recorder, 46–47 pictures lost (**reproduced**). Stall with test timeouts (3/3): 70–72 delivered pictures discarded (F-VID-3) | **FAIL** | results/video/ | as above |
| A-ACQ-03 nothing lost or repeated at file boundaries | CL-05 | recorder/supervisor.py | TC-VID-04, TC-AUD-06 | contiguous within 1 ms | pictures: PASS except stall_defaults r2/r3, where two files of one run overlap by 1.21 s. Sound: 0 lost or repeated at 132 boundaries | **FAIL** (pictures) / PASS (sound) | results/video/, results/audio/ | — |
| A-ACQ-04 no picture stored twice | CL-05 | — | TC-VID-05 | no duplicates | 0 duplicates in 18 runs | PASS | results/video/ | — |
| A-ACQ-05 audio fidelity reported; conversion said wherever audio is presented | CL-11; STD-SWGDE-A-01/02, Q-04 | recorder/audio.py, export/manifest.py | TC-AUD-01..13 | measured and reported; every presentation says "converted" | measured: L16 16 kHz to AAC 16 kHz, SNR 49.6–51.6 dB steady, flat to 7.8 kHz, ~192 ms degraded after each (re)connection. Labelling: the window says "converted by the recorder"; the recording log does not record the source format, and the export calls the sound "copied unchanged" with no mention of conversion (F-AUD-3/4) | **PARTIAL** (measured) / **FAIL** (labelling) | results/audio/ | test cameras, not the real SentinelCam |
| A-ACQ-06 no camera configuration is changed | CL-04; STD-CFTT-14, STD-SWGDE-V-06 | onvif.py | tests/acquisition | only ONVIF Get requests, only on request | static check: 10 Get requests, no others, no other module speaks HTTP or ONVIF | PASS (static) | tests/acquisition/ | proves what can be sent, not what a camera does |

## Integrity

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-INT-01 logged SHA-256 = independent implementation | CL-02; STD-SWGDE-Q-03, STD-CFTT-15 | hashing.py, recorder/finalizer.py | TC-INT-01..04 | 100 % equal | 16/16 sealed files and 40/40 drive copies equal to Get-FileHash and certutil; FIPS 180-4 vectors correct | PASS | results/integrity/ | files ≤ 0.35 MB; certutil cannot hash a 0-byte file |
| A-INT-02 one-bit and same-size changes reported | CL-02; STD-CFTT-11 | ledgerchain.py, recorder/integrity.py | TC-INT-05/06, self-test | 100 % detected | 64/64 and 8/8 detected; the built program's self-test detects a changed bit | PASS | results/integrity/, results/selftest/ | — |
| A-INT-03 per-picture hashes = independent reference | CL-03; STD-CFTT-12 | media/videohash.py | TC-VID-03 | equal for every picture | equal for every picture except the concealed ones after a freeze (the seal is correct for FFmpeg's output; that output is not the source picture). Nothing flags them (F-VID-2, **reproduced**) | **PARTIAL** | results/video/ | — |
| A-INT-04 a changed picture localised | CL-03; STD-NIST-03 | media/videohash.py | TC-EXP-05/07 | the changed pictures reported | 54 of 106 and 21 pictures reported by index | PASS | results/integrity/ | same decoder family on both sides |
| A-INT-05 wrong implementations fail their known-answer tests | CL-14; STD-SWGDE-Q-12 | selftest.py | test_selftest.py, built-program self-test | fail, and no recording | each broken implementation fails; the recorder refuses (C-001); the built program passes 21/21 | PASS | results/selftest/, tests/unit/test_selftest.py | proves wrong answers are caught, not correctness for all inputs |

## Time

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-TIME-01 assigned time within ±0.5 s of send time, or flagged | CL-04; STD-CFTT-13 | recorder/timebase.py | TC-TIME-01, TC-AUD-14 | within ±0.5 s or flagged | 16/18 runs: +0.068 to +0.127 s (mean +0.086). Stall with shipped timeouts (2/3): 60 pictures +1.27 s off, flagged only `time_from_file_mtime`, not in the agreed flag list (**reproduced**). With sound on, later files of a connection start one AAC frame late (+70–114 ms) | **FAIL** (under a fault) / PASS (otherwise) | results/video/, results/audio/ | same clock for sender and recorder; loopback |
| A-TIME-02 clock step flagged | CL-04 | recorder/timebase.py | existing test_recorder_faults.py::test_wall_clock_step_flags_run_and_segments | flagged | passes in the suite | PASS (self-consistency check) | results/baseline/ | test compares the log with itself |
| A-TIME-03 clock state truthfully recorded | CL-04 | timesync.py | existing unit tests (test_w32tm.py) | a local clock is "not synchronised" | passes | PASS (unit) | results/baseline/ | the air-gapped deployment computer not tested |

## Completeness and continuity

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-CONT-01 outage covered by a non-planned gap | CL-05; STD-CFTT-09 | db.py, recorder/supervisor.py | TC-VID-06, TC-AUD-07, self-test | covered | outage: a 9.14–9.17 s gap for 8.0 s, nothing delivered was lost. Stall: the gap blames the camera (`source_ended`) for 16.1 s when it was frozen 10.0 s (F-VID-3) | **PARTIAL** | results/video/ | — |
| A-CONT-02 no gap over footage > 0.5 s | CL-05; STD-CFTT-08 | db.py | TC-VID-06, self-test | none | none in 16/18 runs and the self-test. Stall with shipped timeouts: 1.277 s and 1.270 s over stored footage (**reproduced**) | **FAIL** | results/video/ | — |
| A-CONT-03 pictures plus gaps account for the interval | CL-05 | — | TC-VID-04..06 | accounted | accounted in 16/18 runs | **FAIL** (2 runs) | results/video/ | — |

## Recording log

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-LOG-01 tampering cases give the documented verdict (Sentinel and verifier) | CL-06; STD-CFTT-11, STD-NIST-02 | ledgerchain.py, tools/sentinel_verify.py | TC-LOG-01..28 | as documented in docs/12 | Sentinel: as documented in 28/28. Verifier: CONSISTENT in 6 cases docs/12 makes ALTERED (TC-LOG-22..27), including a changed gap detail (F-LOG-1, **reproduced**) | PASS (Sentinel) / **FAIL** (verifier) | results/integrity/ | one 65-entry synthetic log |
| A-LOG-02 rebuild without external fingerprint verifies INTACT (stated limit) | CL-06 | — | TC-LOG-14 | INTACT | INTACT ×3 | PASS (limit demonstrated) | results/integrity/ | — |
| A-LOG-03 rebuild after a fingerprint left verifies ALTERED or NOT CONFIRMED | CL-06; STD-NIST-01 | ledgerchain.py | TC-LOG-15..17, upgrade test | never INTACT | never INTACT, in Sentinel and the verifier | PASS | results/integrity/, tests/upgrade/ | — |
| A-LOG-04 entry hashes recomputed with standard tools | CL-06; STD-SWGDE-V-02 | — | TC-LOG std procedure | equal | 65/65 entries equal (.NET SHA256 and Get-FileHash) | PASS | tests/integrity/std_chain_check.ps1 | SQLite read through Python's module (no sqlite3 shell); kinds and change rules need a program |

## Archive copies and retention

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-COPY-01 corrupted copy never VERIFIED | CL-07; STD-SWGDE-V-03 | archive/worker.py | existing archive tests (FaultyIO) | never | passes in the suite | PASS (simulated drive) | results/baseline/ | no real USB drive |
| A-COPY-02 drive manipulations reported; genuine drive consistent | CL-07 | tools/sentinel_verify.py | TC-EXP-20..30 | per manipulation | as expected in all cases. Consistent rewrites are seen only against the log (documented). Sentinel's own re-attach compares sizes only, so a same-size change stays VERIFIED in the log (F-EXP-4) | PASS / limits | results/integrity/ | — |
| A-COPY-03 no removal in the missed-scan scenario | CL-12 | retention/manager.py, archive/worker.py | tests/unit/test_hardening_2026_12_11_archive.py | none | passes | PASS (unit, simulated) | — | no real dock, no real "not ready" volume |

## Review export and custody

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-EXP-01 single-file manipulations reported | CL-08 | export/, tools/sentinel_verify.py | TC-EXP-02..08 | all reported | all reported by the verifier and by SHA256SUMS. Sentinel's own `verify-content` re-checks nothing on a finished drive (F-EXP-3) | PASS (verifier, standard tools) | results/integrity/ | one export |
| A-EXP-02 consistent rewrite detected against the log and the custody form | CL-08, CL-09; STD-NIST-01 | export/manifest.py | TC-EXP-09..11 | detected | detected against the log's `export_complete` hashes; against the form only while the form is unchanged (documented) | PASS (limit) | results/integrity/ | — |
| A-EXP-03 a form that disagrees is reported | CL-09 | tools/sentinel_verify.py | TC-EXP-12/14, verifier test | reported | reported; an edited operator name, a forged copy or a deleted form is not (documented: the form is not protected) | PASS (limit) | results/integrity/ | — |

## Provenance

| Assertion | Claim / reference | Code | Test cases | Expected | Actual | Status | Artifacts | Limits |
|---|---|---|---|---|---|---|---|---|
| A-PROV-01 logged binary hashes = Get-FileHash | CL-10; STD-SWGDE-V-11 | selftest.py, service.py | TC-PROV-01, built-program self-test | equal | FFmpeg and FFprobe equal, "matches" the build manifest. **Sentinel's own build is recorded only by its version string** (F-PROV-1) | **PARTIAL** | results/integrity/, results/inventory/ | — |
| A-PROV-02 `about --verify` reports a changed file | CL-10 | launcher/cli.py | TC-PROV-03..08 | reported | changed and missing files reported; an added file, or a file changed with the manifest rewritten, is not (F-PROV-2) | PASS / limits | results/integrity/ | — |
| A-PROV-03 changed update refused; RFC 8032 vector verifies | CL-13; STD-CRYPTO-02/03 | update/ | test_update_*.py, self-test ed25519 | refused / verifies | passes | PASS (unit) | results/baseline/ | installation with administrator rights not tested |

## Disclosures

| Item | Status |
|---|---|
| FR-DISC-01 not described as validated or compliant | PASS by review of the package documents |
| FR-DISC-02 limitations listed with claims | done in 03 and 10 |
| FR-DISC-03 historical findings listed | done in 09 |

## Supported only by developer assumption or incomplete testing

These are claims or behaviours with no test against independent ground truth in this package:
* **The RTSP path from the real camera.** Video was tested over TCP MPEG-TS only. The L16 audio over RTSP used a test camera, not the SentinelCam.
* **Long recordings.** No 72-hour run, and no one-hour files.
* **Everything that needs administrator rights:** services, ACLs, owners, `update recover`.
* **Real USB drives**, unplugging, power loss.
* **The air-gapped clock.**
* **Retention, the motion detector and the schedule:** tested only by the project's own unit and integration tests (self-consistency).
* **The independent verifier on Python 3.8.**
