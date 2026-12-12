# Integrity, recording log, exports, custody and provenance: test report (TC-INT, TC-LOG, TC-EXP, TC-PROV)

Sentinel 0.3.33 validation candidate, source commit dc33229. Tests run 2026-12-12 UTC on one PC.

Environment:
- Windows 11 10.0.26300, Python 3.14.3, hashlib on OpenSSL 3.0.18, SQLite library 3.50.4, PowerShell 7.6.11.
- Recorder FFmpeg: the bundled LGPL build of the 0.3.32 program folder, n9.0.2-48-gd4070a14ce-20261110.
  - ffmpeg.exe SHA-256 4acaa47f44cb0a153504561f47b6a1cbaabf9170113ced06e28f02a824b3f169
  - ffprobe.exe SHA-256 91dd7d83009a9f2245b72084b69988637869e4b02cc2b8e3377d75e27209a301
- The simulated camera and the reference re-encodes used FFmpeg 9.0.1 from PATH (SHA-256 57c56e36…2d8a).
- Every `*_results.json` holds the full environment record.

This report records tests and their results. It does not validate, certify or approve Sentinel. Nothing is described as run that was not run. No administrator rights, real camera or real drive were used.

## 1. Reproduction
From the repository root, with `PYTHONPATH="src;tests;tests/unit;tests/integration"` (add `validation/tests/integrity` for tc_exp.py):

```
python validation/tests/integrity/make_site.py <empty work folder>
python validation/tests/integrity/tc_int.py  <work>
python validation/tests/integrity/tc_log.py  <work>
python validation/tests/integrity/tc_exp.py  <work>
python validation/tests/integrity/tc_prov.py <work>          # copies dist/Sentinel; never changes it
git worktree add --detach <old> ecc67cb; (cd <old>; python <repo>/tests/upgrade/phase1_old_version.py <old_site>)
python validation/tests/integrity/tc_old_drive.py <old_site>
pwsh -NoProfile -File validation/tests/integrity/std_chain_check.ps1 -Database <copy of sentinel.db> [-AnchorsFrom "<drive>;<drive>"] [-Spool <folder>] [-Python <python.exe>]
```

`make_site.py` uses the real Sentinel code to make the evidence:
- The RecorderService records the simulated camera on loopback, using the bundled FFmpeg: 2 runs with a gap between them, 8 sealed files.
- The IntegrityWorker adds the per-picture lists.
- The ArchiveWorker writes an archive drive and swaps it.
- The ReviewExporter writes a review drive: 2 MP4s, 8 originals, 8 lists, manifests, SHA256SUMS.txt and a custody form.

No media are committed. `site.json` in the work folder holds the SHA-256 of all 69 files made.

**Criteria before results.** Each script's expected values were committed before its first run:

| Area | Criteria commit | Results commit |
|---|---|---|
| TC-LOG | dd590e0 | committed with TC-INT's results |
| TC-INT | 4613bb5 | c71f88d |
| TC-EXP | 0929a44 | fc577b4 |
| TC-PROV | 217df8c | 86a7c62 |
| TC-EXP-28..30 | 396ef54 | 3507c39 |
| Independence | 5e52345, cd9d4fc | 2cb33cc, 259ec4c |

**Defects in the test scripts** were fixed without changing any criterion; each fix is noted in the script:
1. `std_chain_check.ps1`: the `-Db` parameter collided with PowerShell's `-Debug` alias and was renamed `-Database`. Drives are passed as one `;`-separated argument. This failed before any result was produced.
2. `tc_int.py`: copies of two runs' `seg_000000.ts` had the same name, so TC-INT-05/06 compared the wrong files. Copies are now indexed, and the whole script was run again.
3. `tc_exp.py` (archive cases): a drive taken out with Swap is not re-attached until the operator chooses "Continue" (`ArchiveWorker.resume`). The first run never reconciled and recorded "reconcile did not run" (FAIL) in all 8 archive cases. The script now does that operator step and was run again.
4. `tc_exp.py` (FRAMES column): FFmpeg 9 framehash lines were parsed with the wrong pattern, so 0 pictures were read. Fixed, and run again.

## 2. Results at a glance
| ID | What | Sentinel | Verifier | Standard tools | Verdict |
|---|---|---|---|---|---|
| TC-INT-01 | Get-FileHash and certutil against FIPS 180-4 vectors | – | – | 3/3 (certutil refuses a 0-byte file) | PASS |
| TC-INT-02 | Sentinel's 4 MiB-chunk file hashing vs Windows CNG at chunk edges | 6/6 | – | 6/6 | PASS |
| TC-INT-03 | 16 sealed files: log = Get-FileHash = certutil | – | – | 16/16 | PASS |
| TC-INT-04 | 40 verified archive copies and export items: log = Get-FileHash | – | – | 40/40 | PASS |
| TC-INT-05/06 | One-bit / same-size change detected | – | – | 64/64, 8/8 | PASS |
| TC-LOG-01..21, 28 | Chain, rows, heads, truncation, rebuild | as documented | as documented | as expected | PASS |
| TC-LOG-22..27 | Appended entries that docs/12 makes ALTERED | 6/6 ALTERED | **6/6 CONSISTENT** | INTACT (outside the procedure's scope) | **FAIL (verifier)** |
| TC-EXP-01..16, 20..30 | Review drives, custody form, archive drives, 0.3.28 drive | as expected | as expected | as expected | PASS |
| TC-PROV-01..08 | FFmpeg identity, versions, `about --verify` | as expected | – | as expected | PASS |

"PASS (limit)" below means the documented limitation was observed. It is not a detection.

## 3. TC-INT (CL-02; STD-SWGDE-Q-03, Q-12, STD-CRYPTO-01, STD-CFTT-15, STD-SWGDE-V-02)

Accept criterion (CL-02): the logged SHA-256 equals the hash from an independent implementation for 100 % of sealed files, and a one-bit change is detected 100 % of the time. Sentinel hashes with hashlib on OpenSSL. The references are Get-FileHash (.NET on Windows CNG, bcrypt.dll) and `certutil -hashfile`: a different vendor's implementation.

Results:
- FIPS 180-4 vectors: both Windows tools correct. certutil fails on an empty file (0x800703ee, ERROR_FILE_INVALID).
- `sentinel.hashing.sha256_file` equals both tools at 0, 1, 4 MiB−1, 4 MiB, 4 MiB+1 and 3×4 MiB+7 bytes.
- 16/16 sealed recordings and lists match, with the logged sizes. 40/40 archive and export items match.
- 64/64 one-bit changes and 8/8 same-size changes detected.

Limits:
- Small files (46–346 KB).
- The gap between FFmpeg closing a file and Sentinel hashing it is untestable by any hash.
- A matching hash shows only agreement with the logged value; the logged value itself is the subject of TC-LOG.

## 4. TC-LOG (CL-06; docs/12 §4, 8, 9, 10; STD-NIST-01/02, STD-SWGDE-V-04, STD-CFTT-13)

Three checkers ran, each in its own process on its own copy of the site:
- **Sentinel:** `python -m sentinel.ledgerchain verify` (the code of `Sentinel.exe ledger verify`).
- **Verifier:** `python -I tools/sentinel_verify.py ledger`.
- **std:** `std_chain_check.ps1`.

The tampering used no code from Sentinel or the verifier: records were edited as canonical-JSON text, and hashes recomputed with hashlib.

### 4.1 Examiner's standard-tools procedure
Written out in the header of `std_chain_check.ps1`:
1. Work on a copy of the database.
2. Extract the chain:
   `sqlite3 -readonly sentinel.db ".mode tabs" ".headers off" ".output chain.tsv" "SELECT seq, prev_hash, entry_hash, record FROM ledger_chain ORDER BY seq;"`
   and the same for `segments`.
   - No sqlite3 shell is installed on this PC, so Python's sqlite3 module (the SQLite library) did the read-only extraction instead.
   - Use `.output` rather than a PowerShell `>` redirect, which can re-encode the text.
3. For each n:
   - seq must equal n;
   - prev_hash must be 64 zeros for n = 0, otherwise the hash computed for n−1;
   - entry_hash = SHA-256(ASCII(prev_hash) ‖ UTF-8(record)), computed with .NET `SHA256.HashData` and with Get-FileHash on a file of those bytes.
4. Compare the saved heads: `INDEX\chain_heads.log`, the manifest's `recording_log_head`, and the fingerprint on the custody form.
   - A saved seq past the end means truncation.
   - A different `chain=` value means another log.
5. For each sealed segment:
   - its latest entry's sha256, size_bytes and rel_path must equal the row;
   - Get-FileHash of the file must equal them.

On the genuine log, .NET and Get-FileHash agreed on 65/65 entries, and the head equalled Sentinel's.

**Not covered by the procedure:** record canonical form, kinds, §7 transition rules, the other eight tables, and the other-log rules of §9.4.

### 4.2 Cases
S = Sentinel, V = verifier, std = standard tools. "@n" is the position of the first problem.

| # | Tampering | Heads | Expected S / V / std | Actual | Verdict |
|---|---|---|---|---|---|
| 01–03 | none | none / local / drives | INTACT / CONSISTENT / INTACT | same | PASS |
| 04 | segments.sha256 edited | none | ALTERED ×3 | record_altered @11 (S and V); std: row ≠ chain | PASS |
| 05 | uncovered `last_audit_utc` edited | none | INTACT ×3 | INTACT ×3 | PASS (limit) |
| 06 | entry edited, hashes left | none | ALTERED ×3 | entry_altered @8 | PASS |
| 07 | entry edited, own hash recomputed | none | ALTERED ×3 | link_broken @8 | PASS |
| 08 | entry 30 deleted | none | ALTERED ×3 | entry_missing @30 | PASS |
| 09 | entries 20 and 21 swapped | none | ALTERED ×3 | entry_out_of_place @20 (std: link_broken) | PASS |
| 10 | entries 60.. deleted, rows left | none | A / A / INTACT | record_unlogged @60 | PASS |
| 11 | same as 10 | drives | ALTERED ×3 | log_truncated @60 | PASS |
| 12 | clean truncation (entries and their rows deleted) | none | INTACT ×3 | INTACT ×3 | PASS (limit) |
| 13 | same as 12 | drives | ALTERED ×3 | log_truncated @62 | PASS |
| 14 | row changed and whole chain rebuilt | none | INTACT ×3 | INTACT ×3 | PASS (limit: key-less chain) |
| 15 | same as 14 | local heads | A / A / INTACT | anchor_mismatch @41 | PASS |
| 16 | same as 14 | drives | ALTERED ×3 | anchor_mismatch @44 | PASS |
| 17 | rebuilt from a new entry 0 | drives | NC / NC / ALTERED | anchor_other_log + drive_not_compared; std: the custody form's head mismatches | PASS |
| 18 | edit laundered by a well-formed appended entry | none | ALTERED ×3 | illegal_change @65; std: file ≠ chain | PASS |
| 19 | event row inserted | none | A / A / INTACT | record_unlogged | PASS |
| 20 | event row deleted | none | A / A / INTACT | record_deleted | PASS |
| 21 | ref_key look-up column edited | none | A / A / INTACT | entry_index_altered @8 | PASS |
| 22 | appended entry for the uncovered table `exports` (8.2) | none | A / A / INTACT | A / **CONSISTENT** / INTACT | **FAIL (V)** |
| 23 | `run_started` entry for `segments` (8.2) | none | A / A / INTACT | A / **CONSISTENT** / INTACT | **FAIL (V)** |
| 24 | `protection_gap` with data null (8.4) | none | A / A / INTACT | A / **CONSISTENT** / INTACT | **FAIL (V)** |
| 25 | open gap attempts 1 → true → 1 (§7) | none | A / A / INTACT | A / **CONSISTENT** / INTACT | **FAIL (V)** |
| 26 | gap detail member 0 → false plus a note, and the row changed to match (§7) | none | A / A / INTACT | A / **CONSISTENT** / INTACT | **FAIL (V)** |
| 27 | entry with an extra data member, then the true snapshot (8.10) | none | A / A / INTACT | A / **CONSISTENT** / INTACT | **FAIL (V)** |
| 28 | one bit in a spool file, `--check-files` | none | A / CONSISTENT / A | file_altered; the verifier does not check the spool (docs/13 §4) | PASS |

Notes:
- Where both programs said ALTERED, they gave the same first position.
- The verifier's code names differ from Sentinel's: head_mismatch for anchor_mismatch, head_other_log for anchor_other_log (as docs/13 §5 says).

### 4.3 Findings
**F-LOG-1. The verifier lacks six rules of the normative spec (TC-LOG-22..27).**
- Missing: 8.2 kind-for-table; 8.4 structural entries must hold data; 8.10 exact snapshot shape; §7 true/false are not 1/0; §7 gap-detail members equal as canonical JSON.
- All six were added to Sentinel in the hardening of 2026-12-11 and are tested only against Sentinel.
- Significance:
  - TC-LOG-26 changes a covered evidential value (a gap's `detail`). Sentinel says ALTERED, the verifier CONSISTENT.
  - The other five leave the covered values as the recorder could have written them, but writing outside the recorder goes unreported.
  - docs/13 §6 and docs/12's "reaches the same result" do not hold.

**F-LOG-2. Documented limits confirmed** (TC-LOG-05, 12, 14).
- Whenever a head saved off the computer contradicted the log, the result was never INTACT (cases 11, 13, 15, 16, 17).

**F-LOG-3. The standard-tools procedure reproduces the chain-level checks and the head comparison.**
- It cannot see changes to rows other than segments, or rule violations, without a full implementation.
- In TC-LOG-17 it was stricter than both programs: it compares the custody form's fingerprint, which names no log. That is docs/12 §8.3's rule for heads given by hand. Neither program reads the form when given a drive.

Limits of TC-LOG:
- One 65-entry synthetic log.
- No real disk-fault protection gaps; no `-wal` copies.
- Python's SQLite reader stood in for the sqlite3 shell.

## 5. TC-EXP (CL-07, CL-08, CL-09)

Checkers:
- **V:** `sentinel_verify.py drive`.
- **SUMS:** Get-FileHash of each line in SHA256SUMS.txt, plus a listing of files that no list names.
- **FORM:** Get-FileHash of SHA256SUMS.txt against the value on the custody form.
- **LOG:** the drive against Sentinel's chained log (itself verified INTACT by TC-LOG):
  - review drive: the `export_complete` event's sums_sha256 and manifest_sha256;
  - archive drive: the sha256 of each VERIFIED archive_copies row.
- **FRAMES:** verifier `frames`, plus FFmpeg's own framehash, both against the originals' per-picture lists.
- **SENTINEL:** what Sentinel reports itself:
  - review drive: `export verify-content`;
  - archive drive: the attach reconcile after taking the drive out, putting it back and choosing "Continue".

D = detected, – = not detected. Every value equalled the pre-registered expectation, so every case is a PASS.

| ID | Manipulation | V | SUMS | FORM | LOG | FRAMES | SENTINEL |
|---|---|---|---|---|---|---|---|
| 01 | review, genuine | – | – | – | – | | – |
| 02 | original deleted | D | D | – | – | | – |
| 03 | MP4 duplicated | D | D | – | – | | – |
| 04 | MP4 renamed | D | D | – | – | | – |
| 05 | MP4 truncated to half | D | D | – | – | D (54 of 106 pictures) | – |
| 06 | original, 1 bit | D | D | – | – | | – |
| 07 | MP4, 188 bytes changed, same size | D | D | – | – | D (21 pictures) | – |
| 08 | MP4 planted | D | D | – | – | | – |
| 09 | MP4 re-encoded + JSON, CSV and SUMS rewritten | D (custody_form_mismatch) | – | D | D | D | – |
| 10 | as 09, plus the form's hash rewritten | **–** | – | – | **D** | **D** | – |
| 11 | audio added by remux; lists and form rewritten | **–** | – | – | **D** | **–** | – |
| 12 | form's SHA-256 edited | D | – | D | – | | – |
| 13 | form's operator edited (limit) | – | – | – | – | | – |
| 14 | forged form naming another export | D (custody_form_unmatched) | – | – | – | | – |
| 15 | forged copy of the form, operator and camera changed (limit) | – | – | – | – | | – |
| 16 | form deleted (limit) | – | – | – | – | | – |
| 20 | archive, genuine | – | – | | – | | – |
| 21 | copy deleted | D | D | | D | | D (LOST) |
| 22 | copy duplicated | D | D | | – | | – |
| 23 | copy renamed | D | D | | D | | D (LOST) |
| 24 | copy truncated | D | D | | D | | D (LOST) |
| 25 | copy, 1 bit, same size | D | D | | D | | **–** |
| 26 | file added | D | D | | – | | – |
| 27 | copy changed (same size) + SUMS, index JSON, CSV and journal rewritten | **–** | – | | **D** | | – |
| 28 | 0.3.28 drive (index 0 copies, journal 26 lines), genuine | – | – (against journal) | | | | set-aside log vs drive INTACT; current log NOT CONFIRMED (verifier agrees on both) |
| 29 | same drive, 1 bit in a journal-only copy | D | D | | D (set-aside log) | | |
| 30 | same drive, copy changed + its journal line rewritten | **–** | – | | **D** | | |

**Findings**
- **F-EXP-1. A consistent rewrite is invisible on the drive alone** (10, 11, 27, 30).
  - It is detected only by the log, or by the per-picture check if the pictures changed.
  - The custody form detects a list rewrite only while the form itself is unchanged.
- **F-EXP-2. The content check covers decoded pictures only.**
  - Audio added to an MP4 was found by the log alone; Sentinel, the verifier and FFmpeg's framehash all agree nothing changed (CL-03 says so).
  - Re-timing behaves the same way (independence report, IND-03).
- **F-EXP-3. Sentinel never re-checks a finished review drive.**
  - `verify-content` reported "already checked" in all 16 review cases. Its docstring limits it to videos whose check was deferred.
- **F-EXP-4. The archive reconcile compares sizes only.**
  - A same-size change stays VERIFIED in the log (25, 27).
  - The CL-07 accept criterion therefore holds at the moment of verification only.
- **F-EXP-5. 0.3.28 lagging-index drives behave as documented.**
  - Rewriting the journal hides a change; only the log shows it.

Limits: one export and one archive drive, on the internal SSD; no 0-byte or large files; only Sentinel's own custody form; FFmpeg's framehash shares the decoder.

## 6. TC-PROV (CL-10)
| ID | Expected | Result | Verdict |
|---|---|---|---|
| 01 | `self_test` FFmpeg and FFprobe sha256 = Get-FileHash = certutil; the path is the configured binary; the event is chained; both runs' command lines name that FFmpeg | all equal; 1 event, chained | PASS |
| 02 | app_version 0.3.33; ffmpeg_version = line 1 of `ffmpeg -version`; host = this PC | all as expected (host compared, not recorded) | PASS |
| 03 | `about --verify` on an unchanged copy of dist: exit 0, names itself 0.3.32 | exit 0; "Sentinel 0.3.32"; commit 3af7715; 1171 files listed, Sentinel.exe among them | PASS (**build is 0.3.32**) |
| 04 | one byte of a listed licence file changed | exit 4, "changed" | PASS |
| 05 | a byte appended to ffmpeg.exe; also the 0.3.33 start-up check against this folder | exit 4; start-up check gives "bundled ffmpeg differs from the build manifest" (recorder would refuse) | PASS |
| 06 | a listed file deleted | exit 4, "missing" | PASS |
| 07 | a file added to `_internal` | not reported | PASS (limit) |
| 08 | a file changed and BUILD-MANIFEST.json rewritten to match | not reported | PASS (limit) |

TC-PROV-05 ran the start-up check in-process with its program-folder lookup redirected to the copy. No 0.3.33 built program exists.

### 6.1 What can be established about the software that produced given evidence
| Item | Where recorded | 0.3.33 | Before 0.3.33 |
|---|---|---|---|
| Sentinel version string | `recording_runs.app_version` (chained), manifests, archive index | yes, self-reported | yes |
| FFmpeg version string | `recording_runs.ffmpeg_version`, export manifest | yes, self-reported | yes |
| FFmpeg/FFprobe binary SHA-256, size and path | `self_test` event (chained) | yes (verified = Get-FileHash) | **no** |
| Bundled tools equal the build manifest | `self_test` tools.*.manifest | yes (built program only) | no |
| FFmpeg command line | `command_redacted` (chained) | yes | yes |
| Host name | `recording_runs.host` | yes | yes |
| Known-answer self-tests at start | `self_test` event | yes | no |
| **Sentinel's own program hash, git commit, or manifest hash** | nowhere | **no** | no |
| Configuration | `service_start.config_sha256` | hash only (null in this harness) | varies |

**F-PROV-1.** Only the FFmpeg and FFprobe binaries are identified by hash. The Sentinel build is identified only by its version string.
- Two builds with the same version string cannot be told apart from the evidence.
- The best available link is indirect: the logged FFmpeg hash matches some BUILD-MANIFEST.json, and that manifest names a commit.

**F-PROV-2.** `about --verify` checks only the files it lists, and does not protect the manifest itself. The signed update file was not tested here.

**F-PROV-3.** For evidence made before 0.3.33, these cannot be established:
- which FFmpeg binary made the recordings;
- whether that binary was a released one;
- whether hashing worked at sealing time (re-hashing now shows only agreement with the logged value).

Version strings are self-reported.

Limit: the FFmpeg hash is taken at start, and FFmpeg is launched later by path. Replacing the binary in between was not tested.

## 7. Not tested
- No real camera, network or USB drives.
- No administrator rights.
- No built 0.3.33 program.
- No sqlite3 shell.
- Not tested: the signed update file, real disk-fault protection gaps, `-wal` copies, large or long data.
- Only one PC (STD-CFTT-05 reproducibility is outstanding).

## 8. Artifacts
- `validation/tests/integrity/`: common.py, make_site.py, std_chain_check.ps1, tc_int.py, tc_log.py, tc_exp.py, tc_prov.py, tc_old_drive.py, ind_checks.py, jcs_rfc_kat.py.
- `validation/results/integrity/`: tc_int_results.json, tc_log_results.json, tc_exp_results.json, tc_prov_results.json, tc_old_drive_results.json, and this report.
