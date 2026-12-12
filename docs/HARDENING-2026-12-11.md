# Hardening for tool validation, 2026-12-11 (after 0.3.32)

The owner asked for the tool to be hardened as if it were about to be sent to NIST (CFTT) or DC3 for forensic
tool validation. That means fixing what a validator would find, without making the operators' work harder. The
open findings of the 2026-12-10 code review (docs/REVIEW-2026-12-10.md) were the starting point. New
safeguards were added where a validator would ask "how do you know?".

The work was split into six packages, each on its own branch. Every fix started with a test that failed on the
0.3.32 code; the exceptions are noted.

This is hardening by the developer. It is not a validation, and nothing here makes Sentinel "validated" or
"compliant".

**Status (2026-12-11):**
* All six packages are finished, and their tests pass on their own branches; I re-ran each set myself.
* They are merged into one branch, `hardening/2026-12-11`. That is not `main` yet. One conflict was resolved: B
  and C had fixed the set-camera save order in two ways, and the two were combined.
* The upgrade test from the laptop's version 0.3.28 passes (see "Upgrade from 0.3.28" below).
* **First full suite on the merged code: 2012 passed, 4 failed.** None was a timing failure, and all four were
  real:
  * Three tests of the independent verifier. Package D's chain-of-custody form met package E's verifier for the
    first time and was reported as an unlisted file. The verifier now checks what the form states, and reports a
    form that disagrees with the drive.
  * One recorder test. With the system's temporary folder missing, the new start-up self-test failed and the
    recorder refused to record. Its scratch files now go in the recorder's own data folder.
  Both fixes have tests. The full suite is run again on the version-0.3.33 commit.
* Version 0.3.33 with its user-guide entry; no build yet.

| Package | Area | Branch | Tests re-run on the branch |
|---|---|---|---|
| A | Archive drives, local retention, office check | `worktree-agent-a640c0adb78964b95` | 115 passed, 1 skipped |
| B | Updates, service install, new recording log, settings | `worktree-agent-aaca9ca6a34882678` | 193 passed |
| C | The window, unlock and lock, check after saving settings | `worktree-agent-a77884f7c1745803b` | 412 passed |
| D | Recording-log specification, review export, chain-of-custody form | `worktree-agent-abfec7ff5382b64c1` | 143 passed |
| E | Independent verifier for examiners | `worktree-agent-a8e7adcae72e62efb` | 30 passed |
| F | Start-up self-tests, `self-test` command, detector log, a flaky test | `hardening/self-tests` | 67 unit + 3 integration passed |

## What the people using it notice

* **Operators:** no new screens and no new questions. Two things are different:
  * a review drive now also holds a `Chain_of_Custody_….txt` form;
  * the laptop's disk is much quieter, because the rolling audit reads far less.
* **Administrators:**
  * administrator mode ends by itself: after 15 minutes unused, when Windows is locked, or with the new
    **Lock settings** button;
  * saving settings while the camera is already offline no longer undoes the change three minutes later;
  * a new command, `Sentinel.exe self-test`;
  * a new command, `update recover`;
  * stricter refusals for unsafe folders and settings;
  * Return to service also clears files left by an earlier installation;
  * a new setting, `[service] audit_period_hours`.
* **The office:**
  * the recording-log check is stricter about forged entries;
  * a second, independent checking tool;
  * a complete written specification of the recording log.

## A. Archive drives, local retention and the office check

| Problem | Fix | Effect |
|---|---|---|
| Retention could delete laptop copies whose only archive copy was on a standby or full drive still in the dock. One missed scan of that drive counted it as taken out. | A drive counts as gone only after 3 missed scans spread over at least 5 minutes. Scans that could not read the drive list do not count. Retention also looks for the drives itself before relying on one; if it cannot tell, it removes nothing that depends on a drive. | A drive really taken out counts as gone about 5 minutes later. |
| After Return to service, files of an earlier recording log (a reinstalled laptop) stayed on the drive, unlisted. Every later office check failed. | Return now deletes them too, inside the same administrator step that already deletes this log's copies, with its refusals. Only if the index on the drive is exactly the one Sentinel last wrote (the one the office copied), and only this camera's recording files. They are listed in the recording log before anything is deleted. If the index was changed, nothing of the earlier log is deleted and a warning is logged. | Drives returned under 0.3.32 or earlier still carry such files; those need support. |
| Safely remove while copying was stopped left an out-of-date index, so the office check failed. | Safely remove brings the index up to date first, only while holding the copier's lock. The copier also writes the index when it stops. | A message only if that fails. |
| A journal line cut off by an unplug hid the next entry. | A new line starts on a line of its own, and a line glued onto a torn one is read back. Tested at every possible cut point. | — |
| The rolling audit re-read 12 one-hour files every 10 minutes: about 35–70 MB/s of constant reading. | Every 10 minutes, a quick check of every original (present, read-only, size). On top of that, re-hashing of the least recently checked originals, so that each is re-hashed at least once per `audit_period_hours` (default 24). | About 4 MB/s for 330 GB of footage. A missing or resized file is still found within 10 minutes. |
| The drive waiting to be taken out was forgotten after two scans that could not read the drive list. | Kept until the scans are certain. | — |

Also added: a test that every copy recorded as verified was read back from the drive after it was written. It
passed on the existing code; it closes a gap in the tests, not in the program.

Not fixed: a two-drive Swap does not rewrite the full drive's index. It fails safe: the office check reports a
problem.

## B. Updates, service install, new recording log, settings

| Problem | Fix |
|---|---|
| Update work folders took the permissions of the folder above the program. Outside `C:\Program Files`, an ordinary user could change files that then ran as administrator. | The update folders are created private to administrators (SYSTEM and Administrators full control, Users read and execute). Updates, going back and folder installs are refused when the program folder, or the folder above it, can be changed by ordinary users. `--unprotected-folder-ok` exists for test benches; the window never uses it. |
| Code files planted in the program folder (an extra `.dll`, a `.pth`) were accepted. | The check after an update refuses code files that are not in the build manifest. |
| After *Install / repair service*, files made earlier kept their owner, who could give themselves write access back. | The owner of every file and folder in the protected trees is set to Administrators and then checked. Install stops if a folder contains a link to another folder. |
| *Start a new recording log*, cut off at the wrong moment, left a log reported as altered for good. | The old log is copied and checked before anything is emptied. A run that was cut off is finished by the next run, and the new log's first entry says so. A fingerprint file that cannot be moved now stops the step. |
| A hand-edited setting with the data folder the same as the recordings folder made the new-log step delete the set-aside log. | Such settings are refused, by the configuration check and by the new-log step. |
| A power cut in the middle of an update swap left no program folder. | `"<program>.previous\Sentinel.exe" update recover` (administrator; asks for the word RECOVER) puts the previous version back and starts recording. Manual steps are in docs/08 §10. |
| Smaller items. | set-camera writes the settings before the camera sign-in, and undoes the settings if the sign-in fails. Empty folder names and `nan`/`inf` numbers are refused. An `rtsps` camera address stays `rtsps`. The archive service refuses program files that others can change, as the recorder already did. |

None of this was run with real administrator rights here: setting owners, `update recover` against real
services, and an update in a protected folder. They need a bench test on a real install.

## C. The window, unlock and lock, the check after saving settings

| Problem | Fix |
|---|---|
| Administrator mode never ended: after **Unlock settings** the window stayed elevated until closed, and **Lock this computer** only minimised it. | It ends in four cases: after 15 minutes without a key, click or mouse movement (warning in the status bar 1 minute before); when Windows is locked or the user is switched; with a new **Lock settings** button; with **Lock this computer**. Work under way finishes first. Open dialogs are closed. The read-only window comes back. Unsaved changes: Lock settings and Lock this computer ask once; when it ends by itself they are discarded, and the next unlock names the pages (never the values). Operators see nothing new. |
| The check after saving settings could not pass while the camera was offline or storage full. Three minutes later it put the old settings back and restarted the recorder, although the change had not caused the problem. | The state just before the save is recorded. A problem that was already there is not held against the change. The settings file loading and the recorder answering are always judged. Settings that pass only because of such a problem are kept but never saved as "known good"; the status bar says so. The message boxes on the undo path no longer block it (in the old code the undo test hung on one). |
| A malformed status file froze the headline. | It shows "System error" (X-001). A recorder whose status stopped updating is noticed on every refresh. |
| Restart in detached mode could report success when it could not see the recorder. | "Access denied" counts as a running recorder; a restart that did not happen says so; the check after a save stops instead of marking settings known good. |
| The last-minute or picture-and-sound clip could be made and opened after the Camera page was left. | A clip belongs to one visit of the page; one that finishes later is deleted unplayed. |
| The Drives page and Status details kept old values while the recorder did not answer. | The Drives page hides its last report and the drive buttons, and says not to take a drive out until it shows what to do again. Status details shows "unknown (status not updating)". |
| Smaller items. | Each background task names itself (closing the window no longer says "starting the recorder" while it is saving a report). set-camera puts the old camera account back if the configuration cannot be written. |

Not tried: a real Windows UAC prompt and hand-over, a real Windows lock with a visible window, and the built
program. Bench test step 1.7b covers them.

## D. Recording-log specification, review export, chain-of-custody form

* **A complete, normative specification of the recording log**: `docs/12_LEDGER_CHAIN_SPEC.md`. The old text
  described the first version (4 of the 9 protected tables, kinds missing, wrong change rules), so an examiner
  re-implementing it would have called a genuine log altered. The new one covers:
  * the record format and canonical JSON, with a worked example;
  * every protected table and column, every entry kind, and the allowed changes per table;
  * the saved fingerprints and the rules for fingerprints on drives;
  * the verification steps, and what each result means.
  It also covers all twelve differences that the independent verifier (E) found between the old text and the
  code.
* **A conformance test** (19 checks) reads the tables in docs/12 and compares them with the code. Any drift
  between the two now fails the tests.
* **Stricter verification of forged entries.** Entries the recorder never writes are now refused: a kind that
  does not fit its table, row data that is not exactly the protected columns, true/false used for numbers.
  This only affects altered logs.
* **Export summary:**
  * a gap that ends before it starts is described as a clock problem, not as "-1 h 59 min";
  * recorded time no longer counts overlapping recordings twice, or damaged recordings at all;
  * overlaps are reported.
* **False "altered" when two programs wrote to the log at the same moment**: fixed. An entry left waiting by one
  program is now repaired by the next write of any program.
* **Chain-of-custody form** (docs/11 gap G7). Every review export writes a printable form at the top of the
  drive.
  * It is pre-filled with the batch, camera, operator, time span, file count, the SHA-256 of `SHA256SUMS.txt`
    and the recording-log fingerprint.
  * Below that are six blank hand-over blocks.
  * It says it is not in the checksum list, and that an agency may use its own form (for example DA Form 4137).
  * The operator does nothing new.

## E. Independent verifier for examiners

`tools\sentinel_verify.py` is a second, independent implementation of Sentinel's checks:
* one file, about 1,400 lines;
* Python standard library only;
* nothing imported from Sentinel;
* written from the specification.

It goes into the program folder and is listed in the build manifest. docs/13 explains it.

* `drive <path>`:
  * every file on a review or archive drive is checked against its lists;
  * the lists are checked against each other;
  * missing, changed and unlisted files are reported;
  * the recording-log fingerprints found are shown.
* `frames <video> <list>`: re-hashes every decoded picture with FFmpeg and compares it with Sentinel's
  per-picture list.
* `ledger <sentinel.db>`: recomputes the recording log's chain, all its rules, every row, and the saved
  fingerprints.

Thirty tests make real Sentinel data and run the verifier as an examiner would. On genuine data, and on every
kind of tampering tried, both tools give the same result. For the recording log they also name the same first
entry. The kinds of tampering tried:
* a changed byte;
* a deleted or added file;
* an edited row;
* an edited or reordered entry;
* a shortened log;
* a rebuilt log;
* a forged appended entry.

Not done:
* it is not yet written onto review drives (that touches the export code);
* it was checked against Python 3.8 by grammar only, not run on 3.8.

## F. Start-up self-tests and the `self-test` command

* **Known-answer self-tests at every recorder start.** Each is checked against published or independently
  computed answers:
  * SHA-256, with the FIPS 180-4 vectors, also through the file-hashing path that seals recordings;
  * canonical JSON (RFC 8785);
  * the recording-log entry hash;
  * Ed25519 (RFC 8032), which checks update signatures;
  * FFmpeg's picture hash of a black test picture.
  A failure stops the recorder before it records (C-001), as a FIPS module does after a failed power-on test.
  The checks take about 0.6 s.
* **The tool is named in the evidence.** The SHA-256 of the FFmpeg and FFprobe that make the recordings is
  written into the recording log at every start (event `self_test`). A bundled copy that differs from the build
  manifest stops the recorder.
* **`Sentinel.exe self-test`** (technician; about two minutes; can run while recording). The bundled FFmpeg
  makes a moving test picture, offered on 127.0.0.1 only and only while the command runs. The real recorder code
  records it into a temporary folder, with the test camera switched off for 8 s half way. Then the command
  checks:
  * the known answers, the tools and the program files;
  * that every file is sealed, its SHA-256 and picture hashes recompute equal, and it is read-only;
  * that the files follow each other and lie within the test;
  * that the camera-off time is a gap with the right kind of reason, and no gap covers footage;
  * that the recording log is INTACT;
  * that a changed bit, a changed log entry and a shortened log are each detected.
  It writes a PASS/FAIL report (text and JSON). On this PC: 21 of 21 checks passed. A test also confirms that a
  defeated check makes the report say FAIL. Bench test 1.10 asks for it on the deployment computer.
* **Motion-detector log entries are damped** (review 2026-12-10). "Working again" is written only after a
  minute without a stop, with the number of stops in between. A detector that flaps now writes one pair of
  entries instead of one every few seconds.
* **A flaky test.** A full-suite failure was a simulated camera starved of processor time. It really
  delivered late, and the recorder rightly flagged the file. The test now allows that one honest flag, and every
  other warning still fails it.

## Upgrade from 0.3.28 (the laptop's version)

`tests/upgrade/` holds a repeatable upgrade test in two halves.
* **The old half** runs with 0.3.28's own code. It records from a simulated camera and copies to archive drive A.
  It starts a new recording log with only drive B plugged in, as on the laptop on 2026-11-20. It then records
  again and copies to drive B.
* **The new half** runs with the merged code on the same folders.

Result: **PASS, 11 of 11.**
* The log written by 0.3.28 verifies INTACT against drive B, with Sentinel and with the independent verifier.
* The set-aside test log verifies INTACT against drive A. Drive A rightly gives NOT CONFIRMED for the current
  log, because it holds nothing of it.
* Both drives pass the independent drive check.
* The new version passes its start-up self-test and records on, with no alert but the test camera's.
* After the new version copied to drive B, the log is still INTACT.

It also showed that an archive drive used with 0.3.28 and never swapped can have an index that lists none of
its recordings. Package A fixed that for the future: the copier now writes the index when it stops. The
journal on the drive lists them, and both checkers accept that. The manual office check of docs/10, which
reads `SHA256SUMS.txt`, would flag them.

## Risks and what is still open

* **Full suite:** the first run found four real defects, all fixed (see Status); the run on 0.3.33 is the record.
* **Updates in unsafe folders.** An install outside `C:\Program Files` in a folder ordinary users can change
  will have its updates after the next one refused, until an administrator fixes the folder permissions.
  Installing the next version itself still works.
* **Not run with administrator rights.** Setting owners, `update recover`, and protected-folder updates need a
  bench test on a real install.
* **Retention timing.** Retention waits about 5 minutes after a drive is really taken out. A drive left in the
  dock but invisible to the computer for 5 minutes or more still counts as gone.
* **Earlier returns.** Drives returned under 0.3.32 or earlier with unlisted files of an earlier log still fail
  the office check.
* **Junction race.** Between Install / repair service's link check and its permission steps there is a window
  of seconds. The second check detects a link planted in that window but cannot undo it (docs/07).
* **Still open from the 2026-12-10 review:**
  * a clock correction during a run;
  * a camera outage spanning a recorder shutdown keeping the camera reason;
  * the two-drive Swap index;
  * the window's database reads on its own thread;
  * set-camera accepting only `rtsp://` addresses.

## Next steps

1. The full suite on the merged code; the result reported as it comes out.
2. Merge `hardening/2026-12-11` into `main`.
3. User-guide "What changed" (including **Lock settings** and the 15-minute limit), version 0.3.33, a build from
   the commit, the signed update file, and the validation package brought up to date (self-test report, upgrade
   test, independent verifier, docs/12 and 13).
4. Push only when asked.
