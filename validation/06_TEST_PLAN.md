# Sentinel 0.3.33: test plan, test design and test procedures

The structure follows the documents NISTIR 7103A (April 2004) uses: test plan, test design specification, test
case specification. The content follows SWGDE 18-Q-001-2.1 §6: purpose and scope, who, when, procedure,
datasets with expected results, results with anomalies and their significance, and limitations.

## 1. Test plan

### 1.1 Purpose and scope
To measure whether Sentinel 0.3.33 does what 03_FORENSIC_CLAIMS.md claims. Each claim's acceptance criteria are
written in that document BEFORE the tests ran, and are not changed after.

Tested here:
* recording;
* sealing;
* time;
* gaps;
* the recording log;
* archive copies;
* review exports and the custody form;
* provenance;
* self-tests;
* the independent verifier;
* the effect of earlier versions on existing evidence.

Not tested here, and why: section 4.

### 1.2 Test items
* Sentinel 0.3.33, source commit dc33229 (`main` and `hardening/2026-12-11`).
* The built program folder from that commit, with its identification in `results/inventory/`.
* `tools/sentinel_verify.py`, version 1, at the same commit.

### 1.3 Who and when
* The developer's tests and the tests in this package were run on 2026-12-11 by the developer's assistant (an AI
  model, Claude), working for the developer.
* Each test agent ran in its own copy of the repository.
* Nobody independent of the developer has run them. That is the purpose of this package.

### 1.4 Approach
* **Ground truth independent of the tool.** Reference data is generated before Sentinel touches it, by Python's
  standard library or by a third-party tool that Sentinel does not use for the same step. Expected values are
  therefore known independently. A check that can only compare two implementations sharing an assumption is
  classified as a **consistency check**, not a correctness check (see `results/independence/REPORT.md`).
* **Adversarial cases.** For each integrity claim, the data is manipulated in each way the claim says it detects,
  and in ways it says it does not detect (to show the stated limits).
* **Repetition.** Timing-sensitive measurements are repeated at least three times, and the spread is reported.
  The machine was also running other tests at the time; that load is recorded.
* **Recorded as run.** A test that was only written, or only read, is marked NOT RUN. A failure stays a failure,
  with its measurements.

### 1.5 Pass and fail
* Per assertion, as stated in 03 and 04: PASS, FAIL, PARTIAL (passes with a stated exception), NOT RUN, or N/A.
* A claim is supported only when all its mandatory assertions PASS.

## 2. Test environment

| Item | Value |
|---|---|
| Computer | development PC, Windows 11 (10.0.26300), x64 |
| Python | 3.14.3 (CPython) |
| FFmpeg for making reference media | system FFmpeg 9.0.1 full build (libx264), SHA-256 in each area's results |
| FFmpeg inside Sentinel | the bundled n9.0.2-48-gd4070a14ce LGPL build, SHA-256 in `results/inventory/` |
| Network | loopback only (127.0.0.1); no camera; no Internet |
| Privileges | an ordinary user account with UAC. No test ran with administrator rights |
| Simulated cameras | `sentinel.sim.camera` (MPEG-TS over TCP); the per-area RTSP test cameras in `tests/` |

## 3. Test design (groups of test cases)

| Group | Claims | What is varied | Ground truth | Procedure and results |
|---|---|---|---|---|
| Regression baseline | all | the whole automated suite (2018 tests) | per test | `results/baseline/` |
| TC-VID | CL-01, CL-03, CL-05 | clean run; outage; file boundaries | Python-generated pictures with frame numbers in the pixels, encoded losslessly | `tests/video/`, `results/video/` |
| TC-TIME | CL-04 | repeated runs | the sender's measured send time of each picture | `tests/video/`, `results/video/` |
| TC-AUD | CL-11 | L16 16 kHz (the deployed format); G.711 µ-law and A-law | Python-generated PCM and G.711 bytes | `tests/audio/`, `results/audio/` |
| TC-INT | CL-02 | genuine; one-bit change; same-size change | Windows `Get-FileHash` / `certutil` | `tests/integrity/`, `results/integrity/` |
| TC-LOG | CL-06 | edits, deletions, reordering, truncation, rebuilds with and without an external fingerprint | the chain recomputed with SQLite and Windows SHA-256 | as above |
| TC-EXP | CL-07, CL-08, CL-09 | missing, added, changed, renamed, duplicated, truncated files; consistent rewrite of the lists; custody form edits | the drive as written, the log's recorded hashes | as above |
| TC-PROV | CL-10 | genuine; a changed program file | `Get-FileHash` of the binaries | as above |
| Self-test | CL-14 | the built program on the test PC | known answers; a test source | `results/selftest/` |
| Upgrade | CL-06 | a 0.3.28 log, drives and set-aside log under 0.3.33 | the log as written by 0.3.28 | `tests/upgrade/` (repository) |
| Acquisition read-only | FR-ACQ-05 | static check of every camera request | the ONVIF specification's Get requests | `tests/acquisition/` |
| History | all | each earlier finding, on the version it affected | reproductions on old versions | `tests/history/`, `results/history/` |

## 4. Not tested here, and what it needs

| What | Why not here | Needs |
|---|---|---|
| The real camera (ESP32-P4 "SentinelCam"), its RTSP, its L16 audio | not connected to this PC | the camera on a closed network |
| Long runs (72 h soak), real one-hour files, real hardware load | time | the deployment computer |
| Windows services, ACLs as SYSTEM/Administrators, `update recover`, owners after install | needs administrator rights | a separate Windows test machine, elevated |
| Real USB archive drives, unplugging, "not ready" volumes, power loss | hardware | the Sabrent dock and drives |
| Clock behaviour of the air-gapped deployment computer | the deployment is elsewhere | reference-clock checks on site (docs/03 §4.5 step 5) |
| Python 3.8 for the independent verifier | only 3.14 is installed | a Python 3.8 environment |
| A second examiner reproducing the procedures | none available | an independent laboratory |

## 5. How to reproduce

From a clone of the repository at commit dc33229:

1. Python 3.14 and the packages in `requirements/dev.txt`; FFmpeg on PATH (a full build with libx264 for the
   reference media).
2. The regression suite:
   `python -m pytest -q -p no:cacheprovider tests --deselect "tests/integration/test_time_accuracy.py::test_absorbed_freeze_is_still_a_gap_under_drift"`
   (about 36 minutes; the one deselected test is timing-sensitive on the development PC).
3. Each area: the commands at the top of `results/<area>/REPORT.md`.
4. The built program: `Sentinel.exe about --verify`, then `Sentinel.exe self-test`, then compare the report with
   `results/selftest/`.
5. The independent verifier, on any drive or log: `python tools/sentinel_verify.py drive|ledger|frames …`
   (docs/13).
