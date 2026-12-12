# Historical version impact: what the known defects mean for evidence made with older Sentinel versions

Area: `history`. Candidate under assessment: 0.3.33 (dc33229, branch `hardening/2026-12-11`). Work done 2026-12-11/12 UTC. This assesses the project's own review findings against its git history, with experiments on old versions. **It is not a validation. Nothing here says Sentinel, or any recording made with it, is validated, certified or compliant.**

## 1. Method

**How the old versions were run**
- Each old version was checked out with `git worktree add --detach`: 0.3.12 = 7e7bf24, 0.3.13 = 6f28278, 0.3.27 = c10c2a0, 0.3.28 = ecc67cb, 0.3.31 = 655107a.
- The pytest-based reproductions were run from inside the old tree, so that tree's own `pythonpath` and `src/` were used. `repro_rebuilt_log.py` is a plain script that uses whichever version comes first on PYTHONPATH.
- A first attempt run from this repository silently imported 0.3.33. It was thrown away. Every result file now records `sentinel.__version__`.
- The test harness and the simulated cameras used the system FFmpeg (gyan 9.0.1); its SHA-256 is in `environment.txt`.

**How the acceptance criteria were set**
- They were written before each run and taken from the 0.3.32/0.3.33 regression assertions.
- A reproduction "does not assert that the defect appears". It measures and saves what it found, and keeps the log for the examiner checks.

**What the status labels mean**
- **ESTABLISHED:** reproduced on that version, here or in a cited existing reproduction.
- **HYPOTHETICAL:** the defective code is in that version, but the defect was not demonstrated.
- **UNKNOWN:** depends on facts about the laptop that are not available.

## 2. Facts about the field laptop

- **Versions:**
  - 0.3.27 recorded from the start of the new log on 2026-11-20. 0.3.28 was installed that evening (docs/03 §4.2.1).
  - **0.3.29 was never released.** Its fixes first shipped in 0.3.30.
  - The set-aside earlier log held test recordings (commit 0a85591). Which versions wrote it is not known.
- **Retention:** see the discrepancy above. First-run setup turns it on.
- **Camera:** see the discrepancy above. The two sources disagree.
- **Clock and environment:** the clock is free-running (G1), the laptop is air-gapped, the services were not installed (G3), and 0.3.18-0.3.28 were installed unsigned (G5).

## 3. Findings that reach released versions

### H-01: gap-reason race (REVIEW-2026-12-10 row 3)
- **Introduced / fixed:** 1b03c38 (before 0.3.0); fixed 3af7715 (0.3.32).
- **Defect:** a change of gap reason was written ahead of files still being sealed.
- **What it leaves:**
  - a "planned" gap (`motion_idle`, 14.9 s) over 10.2 s of real footage;
  - a gap of -13.09 s flagged `clock_anomaly`.
  - Both rows are chained and verify INTACT, and they cannot be corrected later.
- **What a court could be misled about:**
  - that nothing was recorded, for a planned reason, while footage exists;
  - that the clock jumped.
- **Needs:** pause or motion schedules, a storage-full stop or a restart, while sealing lags (one-hour files make the lag long).
- **Status:** ESTABLISHED on 0.3.27 and 0.3.28. Laptop UNKNOWN.
- **Check:** X02, X03.

### H-02: rebuilt log reported INTACT (critical, 2026-12-10)
- **Introduced / fixed:** **db2441e (0.3.13)**, the fix that set aside "another log's" drive fingerprints; fixed 3af7715 (0.3.32).
- **Significance:** an INTACT result from 0.3.13-0.3.31 whose notes say fingerprints "belong to another recording log … earlier installation" is **not a confirmation**. A genuine new log and a log that was altered and rebuilt give identical output.
- **Laptop:** its log really was restarted on 2026-11-20, and drive A holds the earlier log's heads. So any 0.3.27/0.3.28 check of the current log against drive A prints exactly that note, whether or not anything was rebuilt.
- **Status:** ESTABLISHED on 0.3.13, 0.3.27, 0.3.28 and 0.3.31.
- **Check:** re-verify with 0.3.33 and `tools/sentinel_verify.py`; X10, X13.

### H-03: forged entries accepted by verification
- **Introduced / fixed:** present since chain verification began (before 0.3.0); fixed only in 5315fbf (0.3.33 candidate). **No released build has the fix.**
- **Significance:** an INTACT result from 0.3.0-0.3.32 does not exclude six kinds of appended forged entry. Without the services (G3), the signed-in user can write them.
- **Status:** ESTABLISHED on 0.3.28.
- **Check:** re-verify with 0.3.33.

### H-04: false "changed outside the recorder" when two programs write at once
- **Introduced / fixed:** the exact introducing commit was not determined; fixed in 5315fbf (0.3.33 candidate).
- **Significance:** **a genuine log can carry a permanent, chained alteration record**, and every later check reports ALTERED. Without services, the recorder, the archive copier and the window are separate processes writing one log, which raises the exposure.
- **Status:** ESTABLISHED on 0.3.28. Laptop UNKNOWN.
- **Check:** X10 (`discrepancy` entries).

### H-05: camera time-label leap
- **Introduced / fixed:** the run anchor dates from 563ba51 (before 0.3.0); fixed in ecc67cb (0.3.28) for one leap of 60 s or more per run. A leap under 60 s, or a second leap in one run, is not handled in any version.
- **Significance:**
  - The first file of a run is timed and named hours too early, and a gap that never happened is logged inside it.
  - 0.3.28 does not correct rows that 0.3.27 sealed.
- **Laptop:** its 0.3.27 runs are exposed if the KTNC camera was used. docs/03 reports that 11 of 17 KTNC runs from 18 Nov leapt.
- **Status:** ESTABLISHED on 0.3.27. Laptop UNKNOWN.
- **Check:** X04.

### H-06: unmarked missing pictures
- **Fixed:** 0c7f8a2 (0.3.29), first released in 0.3.30.
- **Significance:** files with holes of up to 2 s are presented as complete.
- **Laptop:** all of its recordings (0.3.27 and 0.3.28, `packets` level) are exposed.
- **Status:** ESTABLISHED on 0.3.28 (5 of 5). On 0.3.27, by the project's own run in commit 9e9ded2.
- **Check:** X05, then ffprobe each flagged file.

### H-07: the new-log step empties whole archive drives
- **Introduced / fixed:** 0a85591 (0.3.27); fixed 3af7715 (0.3.32).
- **Laptop:** drive B was plugged in on 2026-11-20, so its copies of the earlier (test) log were deleted as designed. They survive on drive A. newlog.py is the same in 0.3.27 and 0.3.28.
- **Shared drives:** another camera's archive copies would have been deleted too. UNKNOWN for the laptop.
- **Status:** emptying drive B is ESTABLISHED by the project's upgrade test (56a048b).
- **Check:** X13.

### Other rows

| ID | Finding | Fixed in | Significance | Status | Check |
|---|---|---|---|---|---|
| H-08 | An interrupted new-log step leaves the log ALTERED for good | 2e9f385 (0.3.33) | A genuine log reported altered. The laptop's first run of the step did nothing; the second worked | HYPOTHETICAL | Verify the log |
| H-09 | An archive drive's index lags its files | 75c5901 (0.3.33); the two-drive Swap case is still not fixed | The drive's SHA256SUMS does not cover every copy; the manual office check flags them | ESTABLISHED for 0.3.28 (upgrade test) | X12; `sentinel_verify.py drive` |
| H-10 | Retention deletes originals while the only copy is on a drive still in the dock | 75c5901 (0.3.33) | Originals deleted while the only copy was still beside the laptop | HYPOTHETICAL; laptop UNKNOWN | X09 |
| H-11 | Export summary: negative gap shown as "-1 h 59 min"; overlapping recordings counted twice | 5315fbf (0.3.33) | Recorded time overstated; a clock problem described as a gap | HYPOTHETICAL | X14, X03, X06 |
| H-12 | docs/07's chain description does not match the code | docs/12 (0.3.33) | An examiner following docs/07 would call a genuine log altered | ESTABLISHED by the project's own finding | Use docs/12 |
| H-13 | Motion defects fixed in 0.3.31 (restart drops the keep-recording timer; fail-safe stops early; a failing detection stream looks healthy; 7.6 s decoder delay; dead detector reported only in motion periods) | 655107a (0.3.31) | Starts of events unrecorded. With markers on and a dead detector, there is no trace in the log | ESTABLISHED on 0.3.30 by the 2026-12-07 reviewers; motion.py, supervisor.py and service.py are identical to 0.3.28. Laptop UNKNOWN | X02, X11 |
| H-14 | Motion items still open (lighting option, export "—" for short motion, Motion page rewrites values, clock-step marker) | Not fixed | Markers are a reviewer aid; their absence is not proof of no motion | HYPOTHETICAL | — |
| H-15 | Detector log entries without damping | 3d25d4f (0.3.33); only in 0.3.31-0.3.32 | Log volume only; not on the laptop | HYPOTHETICAL | — |
| H-16 | A clock correction keeps the rest of the run on the old time; an outage across a shutdown keeps the camera reason | Not fixed | Setting the laptop's clock by hand mis-times the rest of that run | HYPOTHETICAL; laptop UNKNOWN | X07 |
| H-17 | A recorder stop during a pause is labelled "planned" (`previous_instance_last_event` uses any process's events) | Not fixed (db.py:972) | A stop is presented as a planned pause | HYPOTHETICAL | X11 |
| H-18 | A file created just before an internal error is never registered, sealed or archived | Not fixed | Footage with no hash, no copy and no mention in the log | HYPOTHETICAL | X15 |
| H-19 | Export completeness residuals (2026-11-12 low findings L23, L26, L28, L66, L67, L68, L69) | Not fixed | An export can look complete or claim checks it did not make | HYPOTHETICAL | X14 |
| H-20 | Verification wording and robustness (L10, L55, L56, L57) | Not fixed | Exit status 1 can mean an error, not alteration; a live check can call a genuine log ALTERED; an edit can be called a truncation; a protection gap is always called legitimate | HYPOTHETICAL | Read the finding codes |

**Older reviews (appendices A and B):**
- None of the original 2026-11-10 defects reached a release. Its residuals lasted to 0.3.12/0.3.13.
- The 2026-11-12 critical and high findings are in 0.3.0-0.3.11, and the medium ones in 0.3.0-0.3.12.
- **None of them is in 0.3.27/0.3.28.** They matter for the set-aside earlier log, if older versions wrote it, and for other evidence made with 0.3.0-0.3.12.
- A later fix never corrects rows already written.

## 4. The topics you asked about

### G3: recordings made without the services
- The signed-in user has Full Control of the recordings, `sentinel.db` and `chain_heads.log`.
- That account can therefore change recordings and rebuild the log without administrator rights.
- Only fingerprints that left the laptop can reveal it: archive drives at the office, export manifests, custody forms, diagnostic reports.
- This combines with H-02 and H-03: the laptop's own INTACT results are uninformative.
- **What to do:** re-verify copies with 0.3.33 and the independent verifier, against every drive that left the laptop, and compare each original's SHA-256 with its archive copy.

### G5: unsigned installs
- The log records only `app_version`, `ffmpeg_version`, `host` and the command line. There is no build hash before 0.3.33.
- **Check:** `build_identity_check.py <program folder copy> releases/0.3.28/release.json releases/0.3.27/release.json`.
- **Limit:** `release.json` is the developer's own record, so a match shows identity with that record, not who made the build.

### G2: sound (AAC only)
- Since 0.3.20 (a1cb330), sound that is switched on is converted by default to AAC at 96 kbit/s, and the camera's own stream is discarded.
- **If the source was 16 kHz L16 (your statement), a lossless original was replaced by a lossy copy made by the recorder.**
- The file SHA-256 covers the converted sound from sealing on. The picture hashes do not cover sound.
- The log does not record the camera's original codec. The export does not say the sound was converted by the recorder.
- **If sound was off:** there is no sound evidence at all.
- **If sound was on:** every sound track must be labelled as a converted copy with no original to compare against.
- **Check:** X08 and `ffprobe -show_streams`.
- **Status:** the conversion is known from the code. Whether sound was on: UNKNOWN.

### G1: the unsynchronised clock
- Every timestamp can only be stated as "PC time, offset unknown". H-16 and L26 (one future-stamped recording pins later export intervals) add to this.
- **Before anyone corrects the clock:** measure and photograph its offset against a trusted reference, and keep that record. Correcting it first destroys the only drift measurement that applies to the existing evidence.

### Drives whose index lags
See H-09. Use `tools/sentinel_verify.py drive`. Checking SHA256SUMS alone is not enough for drives written by 0.3.32 or earlier.

### The 0.3.31 motion changes
- H-13 lists the defects that were in 0.3.30 and earlier, which includes the laptop's 0.3.28.
- H-15 is new in 0.3.31 and 0.3.32, and H-14 is still open.
- The changes add recording. They do not recover what 0.3.28 failed to record or log.

### The critical finding: what it means for verification results
1. **INTACT from 0.3.13-0.3.31 with the "another recording log / earlier installation" note:** not a confirmation; re-verify. A NOT CONFIRMED for drive A on the laptop is then expected and is not a sign of tampering. After that, rely on the chained `recording_log_started` link, drive B, and exports made after the new log began.
2. **INTACT from 0.3.13-0.3.31 without that note:** H-03 still applies.
3. **INTACT from 0.3.0-0.3.12:** H-02 does not apply, but finding R1112-B-C67 does (no saved fingerprint was compared unless the text says so), and H-03 applies.
4. **ALTERED from 0.3.32 or earlier:** it may be H-04, C65, L55 or L11. It is a lead, not proof of tampering.

## 5. Examiner procedure (on copies only)
1. Copy `sentinel.db` (with its `-wal`/`-shm` files), the spool folder and each drive, and hash each copy.
2. Run `python examiner_checks.py <db> --spool <spool copy> --json out.json`. It needs Python 3.8+ with the standard library only and opens the log read-only. Exit status 0 means nothing flagged, 1 means flagged (a lead, not a verdict), 3 means the file could not be read.
3. Re-verify with 0.3.33 `ledger verify --anchors-from` and with `tools/sentinel_verify.py ledger --anchors-from <drive> --no-local-anchors <db>`, then run `tools/sentinel_verify.py drive` on each drive.
4. Run `build_identity_check.py`.
5. Run ffprobe on every file X05 flags.
6. Measure the clock offset (G1).

The core SQL equivalents of X01-X05 and X10 are written out in REPORT.md's draft. For example:
- **X03:** `SELECT gap_id, reason, start_utc, end_utc, duration_s FROM recording_gaps WHERE clock_anomaly != 0 OR duration_s < 0 OR (end_utc IS NOT NULL AND end_utc < start_utc);`
- **X04:** segments whose `start_utc` is more than 60 s before their run's `launched_utc`.
- **X10:** `SELECT seq, record FROM ledger_chain WHERE kind IN ('discrepancy','protection_gap');` and the genesis `adopted_rows`.

## 6. Files
- **Tests:** `validation/tests/history/` holds `repro_gap_race.py`, `repro_camera_leap.py`, `repro_pictures_missing.py` and `repro_rebuilt_log.py`. Each docstring says how to run it in an old worktree.
  - The examiner tools are `examiner_checks.py` (checks X01-X15) and `build_identity_check.py`.
  - Their tests are `test_examiner_checks.py` and `test_build_identity_check.py`. Part 2 needs `HISTORY_OUT_ROOT`; the real-build test needs `SENTINEL_BUILD_DIR` and `SENTINEL_RELEASES`.
- **Results:** `validation/results/history/` holds:
  - `repro/` and `examiner_checks/`, the per-run outputs;
  - `environment.txt` and `test_run_examiner_and_build_checks.txt`;
  - `generated_files_sha256.txt`;
  - `appendix-A-review-2026-11-10.md` and `appendix-B-review-2026-11-12.md`.
- The generated logs and media are not committed; their SHA-256 hashes are. The files themselves are in the session scratchpad under `history/out`, which a cleanup may remove; the tests that read them need `HISTORY_OUT_ROOT` pointed at that folder.
- **Privacy:** no user name, PC name or home path in the committed files. Paths are replaced with `<home>`, `<scratch>` and `<pc>`.
- The temporary old-version worktrees have been removed.
