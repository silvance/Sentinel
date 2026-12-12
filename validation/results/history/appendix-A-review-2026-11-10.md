# Appendix A: review of 2026-11-10 (docs/REVIEW-2026-11-10.md) and docs/11 gaps G1-G7, by version

Read-only git archaeology done for this report by a delegated reviewer (same instructions as the main report:
introducing and fixing commits found with `git log -S` / `git show`; "not determined" where it could not be
established). Spot-checked by the author of REPORT.md: the fix commit 1b03c38 is an ancestor of 0.3.0 (d63065c);
first-run setup at ecc67cb writes `[retention] enabled = true` (launcher/setup.py, "Owner decision 2026-11-10").
Status column convention of REPORT.md applies: none of these rows was re-run on an old version here, so every
row is HYPOTHETICAL for the versions it names unless REPORT.md says otherwise.

## Method and general facts

* The fix commit is **1b03c38** (2026-11-10 19:35, "New compact Sentinel window; fix the 2026-11-10 code review findings").
  `git merge-base --is-ancestor 1b03c38 d63065c` succeeds, and there are 7 commits between them. So every fix made in 1b03c38 is
  in every release.
* For each selected finding I checked a fix marker string at d63065c (0.3.0), c10c2a0 (0.3.27) and ecc67cb (0.3.28).
  All were present, and none was reverted.
* First-parent history before 1b03c38:
  * b39fe1b is the baseline (2026-11-09).
  * The 2026-11-10 integration commits came at about 02:50-03:50: 4586e19 export, 3bffdcf drive-prepare,
    227c2e4 windows-service, 4eb1fd2 single-executable, 6e93757 ledger chain, 563ba51 time-accuracy,
    c0525cb local-retention + archive-drive.
  * After them: d377626 (schedule, 07:58) and fd28e53 (motion, 14:02).
* In the "introduced" column, "X via Y" means the defective line was written in branch commit X (found with `git log -S`) and
  reached main in integration commit Y (`git log -m --first-parent -S`).
* **None of the original defects listed in docs/REVIEW-2026-11-10.md is in any released version.** Released versions are affected
  only through:
  * incomplete fixes (residuals), and
  * defects that the 2026-11-10 fixes themselves introduced.
  Both kinds were found by the 2026-11-12 review (docs/REVIEW-2026-11-12.md, docs/review-2026-11-12-findings.json) or later.
  They are listed per finding.
* Fix commits named for residuals:
  * 7e7bf24 = 0.3.12
  * ae54a9c, 7f6cce3 and 709b47f are inside 0.3.13 (6f28278)
  * 75c5901 = hardening 2026-12-11. It is in the 0.3.33 validation candidate only; **no released build contains it**.
* REVIEW-2026-11-12 says its 84 low findings "were not worked on". Several of them are residuals of 2026-11-10 fixes. I checked each
  one at ecc67cb and HEAD.
* Pre-release exposure: evidence made with pre-0.3.0 builds of 2026-11-09/10 (bench or test use) would carry the original
  defects. Whether any such evidence exists was **not determined**.
* Laptop context:
  * docs/11 G3 says the Windows services were not installed on the laptop. Service-only defects (H1, M1, M2-regression, M8, L2)
    therefore would not apply there in any case.
  * The laptop's actual `[schedule]`, motion, `[archive]`, `[retention]` and audio settings were **not determined**.
  * First-run setup in 0.3.x writes `[archive]` and `[retention]` ON (owner decision, `launcher/setup.py:133` at ecc67cb).

## Part A. Findings that touch evidence

**Skipped (no effect on evidence):**
* H2: Linux build licence path.
* M2 original finding: camera-password race. Its fix *regression* is included below.
* M6: LGPL source offer.
* L3: Linux erase helper message.
* L4: doc config path.
* L9: swap_max_wait_s only between segments. Only status and timeout.
* L12: example config FFmpeg path.
* L13: source offer for self-built or GPL FFmpeg.
* L14: Qt source offer.
* L16: bench-test erase gate.
* L17: config validation. Part (a), a short watchdog, was left unfixed by design. The extra gaps it causes are recorded and labelled.
* L20: log hint text.
* L24: motion detector stderr and stall. Fails safe to continuous recording.
* L25: status `next_change_is`.
* L26: 9999-12-31 crash.

| ID | Title (short) | Introduced | Fixed (commit / version) | Released versions affected | Nature | Evidentiary significance | Regression test | Laptop 0.3.27/0.3.28 affected? |
|---|---|---|---|---|---|---|---|---|
| H1 | `setup --force` strips the service account's access to the config folder | d26c67e (2026-11-09) via 4eb1fd2 | 1b03c38 (before 0.3.0) | None (original). See M2 row for a related secret-ACL regression 0.3.0-0.3.11. | Setup re-protects folders one by one and aborts halfway. The service SID loses read access to `sentinel.toml` and `camera.secret`. | Recording stops for good at the next service restart and nothing reports it (see M1). The recording log would show an outage with no recorded cause. A missing period could be read as a camera or operator act rather than a software or configuration failure. | `test_review_drives_service.py::test_setup_force_keeps_the_installed_service_access`, `::test_setup_force_warns_about_new_folders_the_service_cannot_use`, `::test_setup_checks_every_folder_before_changing_any`, `::test_service_managed_sddl_rules` | No (fixed; also services not installed per G3) |
| H3 | Open planned gap (`scheduled_pause` / `motion_idle`) absorbs a later camera outage; export labels it "planned" | `begin_gap` bump: b39fe1b (baseline). The defect became live with the planned reasons: `scheduled_pause` d377626, `motion_idle` fd28e53 (both 2026-11-10). Export wording "(planned)": d377626 and fd28e53. | 1b03c38 (`switch_open_gap`, `resuming`, `recorder_not_running`, split in `begin_gap`) | Original: none. **Residuals:** (a) a storage-critical outage after a pause or motion standby stays labelled planned: 0.3.0-0.3.12, fixed ae54a9c (0.3.13). (b) Recorder downtime during a pause is labelled as the planned pause when another process (archive copier, failed starts) wrote events after the recorder stopped. `Ledger.previous_instance_last_event` takes the newest event of any process. Unchanged at ecc67cb and HEAD: **0.3.0-0.3.32, not fixed**. (c) Related, the opposite direction: an unplanned failure gap that runs into a schedule pause or motion standby is never relabelled. Still the case at HEAD (only planned/resuming gaps are switched): **all releases**. | The gap row keeps its first reason when the cause of not recording changes. | The export and the recording log can state that footage is missing because recording was **paused on purpose**, when the camera or recorder had failed or storage was full. A court could be told an absence of footage was a planned schedule when it was an unplanned outage, or (c) the reverse. That is false labelling of evidence completeness inside the hash-chained log: it chains as written and verifies INTACT. | `test_review_recorder.py::test_outage_after_a_pause_is_not_labelled_planned`, `::test_normal_resume_leaves_only_seconds_of_resuming`, `::test_failure_while_a_planned_gap_is_open_splits_it_at_the_attempt`, `::test_unplanned_gap_is_never_switched`, `::test_recorder_restarted_during_a_pause_records_the_time_it_was_not_running`, `::test_last_sign_of_life_includes_clock_samples`, `::test_log_check_allows_only_the_gap_notes_and_resuming_reason`; `test_review_export_archive.py::test_new_gap_reasons_have_plain_wording`; residual (a): `test_review_2026_11_12_medium.py::test_storage_critical_after_a_pause_ends_the_planned_gap`. Residuals (b) and (c): none. | (a) No. (b) and (c): **yes, the code is present in 0.3.27/0.3.28**. It is triggered only if a schedule or motion mode was used and (b) the recorder was down during a pause or (c) a failure ran into a pause. Laptop settings: not determined. |
| H4 | False CRITICAL R-005 "Recording stopped ... recordings are not being saved" after a reconnect, resume or motion wake | b39fe1b (`since_seal = now - fin.last_good_seal_mono`) | 1b03c38 (`seal_age`) | **Residual:** a false R-005 when video first arrives more than about 91 min after service start, with nothing sealed yet in this process: 0.3.0-0.3.12. Fixed ae54a9c (0.3.13). | Status logic. R-005 also triggers an automatic diagnostic report. | It is not written as a recording-log event. But status files and automatically generated diagnostic reports (kept in `data/diagnostics`, which carry chain heads) state falsely that recordings were not being saved. An examiner reading those reports could conclude that footage from that period was lost or unsaved. | `test_review_recorder.py::test_seal_deadline_counts_from_the_new_runs_first_media`, `::test_no_r005_right_after_media_resumes`; residual: `test_review_2026_11_12_medium.py::test_no_false_r005_when_video_first_arrives_long_after_the_start` | No |
| M1 | Service does not report an unreadable config (OSError): no event-log entry, no C-001, endless restarts | c61af92 (2026-11-09) via 227c2e4 | 1b03c38 | None | Startup failure escapes before logging is set up. | Recording stops with no trace in Sentinel's own records. An absence of footage cannot then be explained from the system's records. The "exit 4" text points the wrong way. | `test_review_drives_service.py::test_recorder_service_reports_an_unreadable_config`, `::test_archive_service_reports_an_unreadable_config`, `::test_exit_4_meaning_points_at_the_logs` | No (fixed; services not installed) |
| M2 (fix regression only) | The M2 fix (private temp secret) left the writing account's Full Control on `camera.secret`, so the installed recorder refused to start (C-001) | **Introduced by 1b03c38** (`credstore.py`: `winacl.write_private_file(tmp, b"")`; `setup.write_secret` also leaves the writer's ACE). The original M2 code is from 3b10026 via 227c2e4. | 7e7bf24 (0.3.12; `winacl.remove_account_aces`) | **0.3.0-0.3.11** on installed services after setup, set-camera or set-camera-credentials | Secret ACL check is fatal. | The recorder records nothing (C-001 loop) after the documented deployment steps. That is total loss of footage, not altered footage. The loss shows as an absence of recordings and runs. | `test_winacl.py::test_a_secret_written_for_the_service_does_not_keep_the_writers_full_control`; original M2: `test_review_drives_service.py::test_credentials_temp_file_is_private_before_icacls` | No (fixed in 0.3.12; services not installed) |
| M3 | Retention deletes local originals of an unfinished review export; every retry fails E-006 ("local recording missing") | Export 3e3fb44 via 4586e19; retention `_eligible` 39bf395 via c0525cb | 1b03c38 (`removed_sources`, `_replan`) | **Residuals:** (a) retention can still delete a source **during a running** export, which fails with critical E-006 "could not be read". Retention never consults `export_items` at ecc67cb or HEAD: **0.3.0-0.3.32, not fixed**. (b) After a replan, MP4s and originals the abandoned batch had already verified stay on the review drive but in **no manifest or SHA256SUMS.txt**. `_replan` is byte-identical at d63065c, ecc67cb and HEAD: **all releases, not fixed**. | Export and retention race. | E-006 and the `export_failed` event read as evidence loss ("local recording missing") although the footage is on archive drives. (b) A review drive can carry overlapping videos, one of which is not listed or hash-covered. An examiner could treat it as unverified or extraneous material, or as tampering. | `test_review_export_archive.py::test_unfinished_export_whose_sources_were_removed_is_planned_again_not_failed_e006`; residuals: none | Original: no. Residuals: **yes in code** if retention is on (setup default) and an export runs while storage is low or a replan occurs. Whether it occurred: not determined. |
| M4 | Review export writes onto an archive drive | 3e3fb44 via 4586e19. The consequence (archive refuses the drive forever) arrived with c0525cb. | 1b03c38 (`archive_drive_reason`, `_archive_in_ledger`) | None | No role check on the export target. | Archive and review evidence mixed on one medium while the archive copier writes it. The archive drive is then refused, so later footage is not archived. | `test_review_export_archive.py::test_review_export_refuses_an_archive_drive`, `::test_review_export_still_accepts_a_review_drive` | No |
| M5 | A locally deleted segment whose only archive copy is LOST loops as A-008 "local recording could not be read" | `_pending_where` 14ac9f2 via c0525cb; retention 39bf395 via c0525cb | 1b03c38 (`local_deleted_utc IS NULL`; the `archive_copy_lost` text says it cannot be copied again) | None | Wrong queue filter and wrong message. | It hides that the footage **no longer exists anywhere**. The message blames a local read fault. The "not yet archived" figure is wrong. | `test_review_export_archive.py::test_removed_segment_is_never_queued_for_archiving_and_lost_copy_says_so` | No |
| M7 | Docs require `python -m sentinel.ledgerchain head/verify` at every drive swap; the deployed build has no such command | Docs cca4e6d via 6e93757; launcher without the command 4eb1fd2 | 1b03c38 (`Sentinel.exe ledger head\|verify`) | None | Missing CLI entry point. | Off-machine anchoring of the log head (custody form at swaps) and `verify` before hand-over could not be done. Log rewrites would then not be detectable against an independent copy. | `test_review_packaging_config.py::test_ledger_command_forwards_and_finds_the_configuration`, `::test_ledger_command_is_in_the_parser_and_the_build` | No (the command exists in 0.3.27/0.3.28). Whether heads were actually written on custody forms: not determined. |
| M8 | A `status_dir` that contains spool/data/logs lets the installer give operators read access to recordings and the live ledger | c61af92 / 8ef5021 (2026-11-09) via 227c2e4 | 1b03c38 (`_validate_status_dir`) | None | Config validation gap plus `icacls /reset /T`. | Operators get read access to service-only evidence (recordings and WAL ledger). Access control stated in docs/07 would not hold. Read only, no write. | `test_review_packaging_config.py::test_status_dir_overlapping_service_only_folders_is_refused`, `::test_separate_status_dir_is_accepted` | No |
| M9 | Failed GapJob never retried at runtime; restart recovery later opens a stale gap that spans recorded footage, or rewrites an unrelated gap | b39fe1b (`runs_needing_gap` used only at startup; `begin_gap` bump) | 1b03c38 (janitor retry, `first_footage_after_run`, `close_gap`) | **Residuals:** (a) "janitor gap-record retry hijacks a later run's open gap": negative duration, false `clock_anomaly=1`, live outage dropped, A->B outage never recorded. The 1b03c38 fix made this reachable every 60 s. **0.3.0-0.3.12**, fixed ae54a9c (0.3.13, `_record_gap_before_later_run`). (b) A late gap record for a run **without footage** starts at a later run's footage. `process_gap` uses `latest_recorded_segment` with no run-order limit, unchanged at ecc67cb and HEAD. Result: about 0 s bogus gap, real outage missing. **0.3.0-0.3.32, not fixed.** | Gap bookkeeping after a failed ledger write. | Outages can be **missing from the gap table and exports**, so footage looks continuous across a period with no recording. A gap can span existing footage. The tamper-evident log can carry a false clock anomaly. These are false statements of completeness and time inside the chained log, and they verify INTACT. | `test_review_recorder.py::test_gap_recorded_late_ends_at_footage_that_already_exists`, `::test_gap_jobs_are_not_queued_twice`, `::test_late_gap_ignores_footage_dated_before_it`; residual (a): `test_review_2026_11_12_medium.py::test_late_gap_record_leaves_a_later_runs_open_gap_alone`, `::test_late_gap_already_covered_by_the_open_gap_adds_nothing`. Residual (b): none. | (a) No. (b) **yes in code**. It is triggered only if a gap write failed (for example "database is locked") and a later run sealed footage before the retry. Whether that happened: not determined. Check `recording_gaps` for `detail.retried_by='janitor'` or `start_basis` and gaps of about 0 s. |
| M10 | Motion mode: repeated failure to record when motion is seen never raises an alert; status says "WATCHING FOR MOTION, no action needed" | fd28e53 (2026-11-10) | 1b03c38 (W-002) | Original none. Follow-on W-002/R-003 false-critical issues were status only, fixed ae54a9c (0.3.13). | Status precedence. | Motion events go **unrecorded** with no alert. Footage is missing for the very events motion mode exists for, and nobody is prompted to act. Failed runs remain in the log. | `test_review_schedule_motion.py::test_failed_recordings_after_motion_are_an_alarm_not_waiting` | No |
| M11 | T-002 ignores `max_sync_age_s`; the w32tm check runs inside the recording loop | T-002 call b39fe1b. The disagreement with the clock observations exists from `max_sync_age_s` 1fd31f5 via 563ba51. | 1b03c38 (background `time_sync_check` with `max_sync_age_s`) | None | Two sync rules; a blocking subprocess. | Before the fix, the status (T-002) and the hash-chained `clock_observations.synchronized` could say opposite things for the same moment. The loop could stall about 20 s. | No dedicated regression test found. `tests/integration/harness.py` stubs `time_sync_check`. Parser tests with `max_sync_age_s` are in `test_time_review_findings.py`. | No |
| L1 | Drives CLI run without elevation shows known evidence drives as erasable (ledger unreadable is treated as no ledger) | 55f5836 (2026-11-09) via 3bffdcf | 1b03c38 (fail closed) | None | Access-denied is treated as absent. | An archive drive holding evidence could be classified BLANK, "erase allowed". There is a risk of destroying evidence (mitigated by `erase_enabled=false` by default). | `test_review_drives_service.py::test_drive_listing_fails_closed_when_the_ledger_is_unreadable`, `::test_installed_check_says_access_denied_not_missing` | No |
| L2 | SentinelArchive exits 0 when another worker holds the lock, so the SCM never restarts it | c0525cb (archive service host) | 1b03c38 (`EXIT_LOCKED`) | None | Wrong exit code. | Archive copying silently stops until reboot. Retention depends on archive copies. | `test_review_drives_service.py::test_archive_service_exits_nonzero_when_the_worker_ends_by_itself` | No |
| L5 | Swap state held only in memory; stale `swap.request` acted on | 14ac9f2 (2026-11-09) via c0525cb | 1b03c38 (`swapped_drive.json`, `REQUEST_MAX_AGE_S`) | **Residual:** the swapped drive is forgotten after 2 scans while the volume list is unreadable (low, 2026-11-12). The re-write consequence is blocked from 0.3.12 by the awaiting-return list (7e7bf24; `usable` excludes `_awaiting` at ecc67cb:379). The forgotten state was fixed in 75c5901 (hardening, **not released**). | Lost persistent state. | A drive the operator was told is safe to remove is written to again and pulled mid-write. Verified copies can be damaged (exFAT/NTFS). | `test_review_export_archive.py::test_swapped_drive_is_not_written_again_after_a_restart`, `::test_stale_swap_request_is_ignored`; residual: `test_hardening_2026_12_11_archive.py::test_the_drive_waiting_to_be_taken_out_is_not_forgotten_while_the_volume_list_cannot_be_read` | Write-again consequence: no (0.3.12+). Forgotten-state display: yes in code, low. |
| L6 | An attached archive drive counts as "removed" after one missed scan: false A-003, presence session closed, retention treats its copies as off-site | 14ac9f2 via c0525cb; `removed_drives` 39bf395 via c0525cb | 1b03c38 (2-scan debounce, `uncertain`) | **Residuals:** (a) "L6 fix incomplete": with a second archive drive inserted, one missed scan of the in-use drive is an unexpected removal. 0.3.0-0.3.12, fixed 7f6cce3 (0.3.13). (b) Same class: a **standby or full** drive still in the dock counts as taken out after one missed scan. Its presence session is closed and retention may delete local originals whose only copy is on that drive. Reported REVIEW-2026-12-10 as still not fixed. Fixed 75c5901 (2026-12-11, **not released**). Exact introducing commit not determined. It depends on two-drive rotation, 90c7593 (0.3.5). | No debounce on drive presence. | The hash-chained `archive_drive_sessions` record (custody: when a drive left) is **false**: it shows a drive as removed while it was attached. Local originals can be deleted on the false premise that their only copy had "left the building". The verified copy still exists. | `test_review_export_archive.py::test_one_missed_scan_does_not_detach_the_attached_drive`, `::test_unreadable_volume_list_is_uncertain_not_empty`; residual (a): `test_archive_review_medium.py::test_one_missed_scan_with_a_second_drive_inserted_is_not_a_removal`; residual (b): `test_hardening_2026_12_11_archive.py::test_one_missed_scan_of_a_full_drive_in_the_dock_does_not_count_it_as_taken_out` | (a) No. (b) **yes in code** if two archive drives were in the dock and retention was on. Not determined. |
| L7 | Retention blocked for good when one local file cannot be deleted | 39bf395 via c0525cb | 1b03c38 | None | Unhandled PermissionError. | Storage falls until `storage_critical` stops recording. Footage not recorded. | `test_review_export_archive.py::test_one_undeletable_file_does_not_block_retention` | No |
| L8 | A proper swap is recorded as `gone_how='removed'` in the chained presence record | 39bf395 via c0525cb | 1b03c38 (`_last_swapped`) | None for L8. Related: before 0.3.13, "Safely remove" of an archive drive wrote no swap record at all. 0.3.0-0.3.12, fixed 709b47f (0.3.13). | Ordering bug. | The tamper-evident custody record cannot tell a prepared removal from an unsafe yank. It wrongly says "removed". | `test_review_export_archive.py::test_swapped_drive_is_not_written_again_after_a_restart` (asserts `gone_how == ['swapped']`); `test_retention_units.py::test_sessions_record_swap_and_removal_and_unreadable_keeps_open` (tightened) | No |
| L10 | Late segments removed by retention left out of review exports with no warning | 39bf395 via c0525cb | 1b03c38 (`late_footage_only_on_archive_drive`) | None | Warning query window. | Footage that exists (on archive drives) is silently absent from review exports. The reviewer sees an unexplained gap. | `test_review_export_archive.py::test_late_segment_removed_before_export_is_named_once` | No |
| L11 | A review drive inserted with no archive drive raises A-005, and `keep_open` stops presence sessions from closing | 5c976bc via c0525cb | 1b03c38 (`ignored` list) | None | Wrong role classification. | Side effect: archive presence sessions stay open while a review drive is inserted. The custody record would show an archive drive present after it left. | `test_review_export_archive.py::test_review_drive_without_archive_drive_raises_no_archive_alert`; `test_archive_units.py::test_unprepared_or_non_archive_drive_is_never_written` (updated) | No |
| L15 | Build manifest claims a clean commit while untracked source (or no git) went into the build | 2439529 (2026-11-09) via 4eb1fd2 | 1b03c38 | None | Dirty check ignored untracked files. | Provenance: a build could not be reproduced from the commit it names. This weakens tying recordings to the exact software. | `test_review_packaging_config.py::test_untracked_files_count_and_missing_git_is_refused` | No. `release.json` for 0.3.27 and 0.3.28 records `git_commit` c10c2a0 and ecc67cb but has no dirty flag. Whether the BUILD-MANIFEST says `git_dirty=false`: not checked. |
| L18 | Internal-error abort seals listed-complete segments as INTERRUPTED with guessed or identical times | b39fe1b (`_abort_open_run`) | 1b03c38 (`_close_listed_segments`, last_stream_time persisted) | None found | Times guessed instead of read from segments.csv. | Two segments with the **same end time** (`time_source run_anchor_end`, no warning). Complete files exported as "ends abruptly (recording was interrupted)". Both are false time and completeness statements. | No dedicated regression test found | No |
| L19 | Rolling audit races retention and raises a permanent critical V-001 "missing" | Audit b39fe1b. The race exists from retention 39bf395 via c0525cb. | 1b03c38 | Original none. Related and **not fixed through HEAD**: the content-hash worker can fingerprint segments retention is removing. It writes `content_hash_failed` and V-001 for about 10 min, or a frame-hash sidecar and ledger path for a removed original (low, 2026-11-12, `integrity.py:117`). | Missing re-check. | A false "stored recording failed its integrity check" error event in the recording log, and a lasting V-001. An examiner could read it as tampering or corruption. | No dedicated race test found. Pre-existing `test_retention_units.py::test_integrity_audit_and_recovery_do_not_report_removed_as_missing` (39bf395) covers the non-race case. | Original: no. Related hash-worker issue: yes in code, low, only with retention on. |
| L21 | Tamper-evident log records false "recording resumed" / "recording" events on pause-to-motion and motion-to-pause transitions | `schedule_resume` text d377626; motion path fd28e53 | 1b03c38 (`schedule_motion` event; motion-to-pause switch) | Original none. Related, **left open** in 0.3.13 and unchanged at HEAD: the "Motion detected: recording" audit event is written in `_wait_for_motion` before the storage-critical check, so it can be logged while nothing records. | Event written unconditionally. | Recording-log entries state that recording took place at times with **no footage**. These are false statements in the hash-chained log. | No dedicated regression test found | Original: no. Related storage-full case: yes in code (motion mode and storage critical). |
| L22 | Autumn DST repeated hour: `next_change` and `plan` miss it. P-001 names a wrong resume time, and the filed plan omits a pause. | d377626 (`_local_epoch`, fold=0) | 1b03c38 (weekly edges both folds, offset changes) | **Residual:** date-period edges still fold=0 only (low, 2026-11-12, `schedule.py:358`). Unchanged at ecc67cb and HEAD (`_local_epoch(edge)` at line 360). **All releases.** | DST arithmetic. | The schedule plan filed with the deployment record (docs/07) misstates when recording was paused. That paused footage would be labelled `scheduled_pause` without matching the filed plan. P-001 shows a wrong time or "no time to resume". | `test_review_schedule_motion.py::test_repeated_autumn_hour_is_in_the_plan_and_the_resume_time`, `::test_spring_forward_resume_time` | Not triggered between 2026-11-20 and 2026-12-11 (no DST change in the usual zones in that window). The code is present. Laptop time zone and date periods: not determined. |
| L23 | "Never records" check skipped when any non-pause date exists, even expired | d377626 (`d.action == RECORD`); fd28e53 (`!= PAUSE`) | 1b03c38 | **The fix introduced a regression:** the check depended on today's date at **load** time. A schedule recording only on listed dates stopped every Sentinel program (recorder C-001, archive copier) from starting once the last date passed. **0.3.0-0.3.11**, fixed 7e7bf24 (0.3.12, `saving=`). | Validation. | Original: a site that never records again, with only a P-001 notice. Regression: recorder and archive copier refuse to start, so later footage is not recorded or archived, with a configuration error nobody caused. | `test_review_schedule_motion.py::test_expired_record_date_does_not_hide_a_never_recording_schedule` (updated in 7e7bf24) | No (fixed 0.3.12) |

**Can evidence made by released versions be affected?**
* **0.3.0-0.3.12 only:** H3 residual (a), H4 residual, M2 regression, M9 residual (a), L6 residual (a), L23 regression, and the L5 write-again consequence (0.3.0-0.3.11).
* **All releases through 0.3.32, including 0.3.27/0.3.28:**
  * H3 residuals (b) and (c);
  * M3 residuals (a) and (b);
  * M9 residual (b);
  * L6 residual (b);
  * L22 residual;
  * the L19-related and L21-related items.
* Ledger rows already written by an affected version are not corrected by upgrading. Wrong gap reasons, missing gaps and false events
  remain in the chained log and verify INTACT, because the chain proves the rows were not changed, not that they were right.

## Part B. docs/11 forensic gaps G1-G7: when the controls appeared and whether 0.3.27/0.3.28 had them

### G2: sound
* **When sound recording came in.**
  * 0.3.0 (d63065c) had `[camera] include_audio` (default false). That option *copied* the audio (`-map 0:a:0? ... -c copy`)
    into MPEG-TS. Per `recorder/audio.py`'s own note, G.711 copied into `.ts` comes back as `bin_data`, not as sound.
  * **Sound converted to AAC** (`-c:a aac -b:a 96k`) arrived in **a1cb330, 0.3.20 (2026-11-18)**. That commit created
    `src/sentinel/recorder/audio.py` and changed `ffmpeg_cmd.py`. It appears as the first hit of `git log -S'aac'`/`-S'pcm_mulaw'`.
  * `audio_format = "aac"` is the default when sound is on. Present in 0.3.27/0.3.28. Neither `audio.py` nor `export/manifest.py`
    changed between a1cb330 and ecc67cb.
* **What the hashes cover.**
  * `segments.sha256` covers the whole `.ts` file bytes, so it includes the AAC stream.
  * The content hash and per-frame hashes are **video only**: `media/videohash.py` decodes with `-map 0:v:0 -an`. This has been so
    since b39fe1b.
  * So the content hash used to check review MP4s against originals never covers sound. The export says so.
* **Labelling in 0.3.27/0.3.28.**
  * Recording log:
    * event `audio_enabled`, "Sound recording is switched on in the settings" (`{"audio_format": ...}`), at every service start
      with sound on;
    * event `audio_recorded`, "Sound is recorded with the video (AAC, 8000 Hz, 1 channel; converted to AAC by the recorder)",
      written only when the (action, stored codec) pair changes, not once per run. Its detail `{run_id, audio_format,
      stored}` describes the **stored** stream only. The camera's original codec (for example G.711) is **not recorded**;
    * `audio_missing` and `audio_suspended` when sound fails.
  * Export at ecc67cb (`export/manifest.py`):
    * per MP4: `audio.included`, `audio.in_originals` (stored codec, for example `["aac"]`), `audio.in_every_source`, and
      `audio.made_by`, which is "copied unchanged (-c:a copy)" or "converted to AAC (-c:a aac)";
    * summary flags "with sound", "sound for part of it" and "sound only in the original recordings";
    * `SOUND_NOTE`: "... the check of the pictures against the original recordings does not cover the sound."
  * **The export does not say that the originals' sound was itself converted from the camera's format by the recorder.** For AAC
    originals, `made_by` reads "copied unchanged (-c:a copy)". That describes only the MP4 step, and an examiner could misread it
    as the camera's own sound.
* **Per segment and per run.**
  * Per segment: `segments.validation_detail` (JSON, key `"audio"`: codec, sample_rate, channels, other). It is written at sealing
    only while sound recording is on, and the column is hash-chained.
  * Per run: `recording_runs.command_redacted` holds the FFmpeg argv. It shows `-c:a aac -b:a 96k` (converted), the copy options,
    or `-an`.
  * No dedicated audio column exists.

### G1: time (what 0.3.28 records, ecc67cb)
* **`clock_observations`**
  * Defined in `ledger_timing.py`. It came with the time-accuracy integration 563ba51 (2026-11-10), so it is in every release.
  * Sampled every `clock_observation_interval_s` (900 s), at startup and on clock steps.
  * Columns:
    * `obs_id`, `observed_utc`, `mono_s`, `reason`, `platform`;
    * `sync_tool`, `synchronized`, `sync_source`, `last_sync_utc`;
    * `os_offset_s`: chrony only. NULL on Windows, so w32tm gives no measured offset;
    * `os_detail`, `wall_minus_mono_s`, `host_clock_drift_s`, `host_clock_drift_ppm`, `clock_steps_total_s`;
    * `run_id`, `stream_time_s`, `camera_drift_ppm`, `time_correction_s`;
    * `ref_server`, `ref_offset_s`, `ref_delay_s`, `ref_detail`: SNTP, filled only if `[service] time_reference_server` is set.
      The default is `""`.
* **`recording_runs` time fields**
  * Baseline (b39fe1b): `launched_utc`, `launch_mono`, `anchor_utc`, `anchor_method`, `last_stream_time_s`,
    `timeline_break_stream_s`, `timeline_shift_s`, `display_timezone`, `ended_utc`, `clock_anomaly`.
  * Added by 563ba51: `time_method`, `time_correction_s`, `camera_drift_ppm`, `host_clock_drift_ppm`, `drift_measured_over_s`,
    `time_correction_limited_count`.
* **Segment time fields**
  * `start_utc`, `end_utc`, `time_source` (run_anchor | run_anchor_end | file_mtime), `observed_first_utc`,
    `observed_closed_utc`, `clock_anomaly`, `time_correction_start_s`, `time_correction_end_s`, `time_correction_stream_s`,
    `time_correction_limited`, `time_correction_detail`.
  * `warnings` codes: `lead_in_unverified`, `timestamp_gap_at_segment_end`, `duration_mismatch`, `time_from_file_mtime`,
    `camera_time_jump`, `time_correction_held`, `time_correction_limited`, `timeline_discontinuity`.
* **Clock events:** `clock_step`, `clock_step_service`, `time_correction_limited`, `clock_slew`.
* **T-002** (not synchronised) is a status alert. The logged evidence of sync state is `clock_observations.synchronized`. Both use
  `max_sync_age_s` since the M11 fix (0.3.0+).
* **Caveat in `timesync.py`'s own docstring at ecc67cb:** the *successful* `w32tm` output format was "NOT verified against a live
  system". Only the "service has not been started" output was real.
* **Net:** with no reference server configured, 0.3.28 on Windows records the OS-reported sync state and drift, but **no measured
  offset from true time**.

### G3: Windows services not installed
* **What the services provide** (docs/07):
  * spool, data and logs restricted to SYSTEM + Administrators + `NT SERVICE\SentinelRecorder` (Modify);
  * operators get read only, on `status_dir`;
  * the recorder runs as a virtual account with no admin rights.
* **Without the services:**
  * First-run setup protects the folders with `private_sddl(current_user_sid())` = `D:P(A;OICI;FA;;;<setup user>)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)`
    (`launcher/setup.py prepare_private_dir`, `platform/winacl.py` at ecc67cb).
  * The recorder and the archive copier run as background processes of the signed-in user.
  * So **the signed-in account owns and has Full Control of the recordings, `sentinel.db` (the ledger) and `chain_heads.log`**. It can
    clear read-only attributes, delete files, or rewrite the database. P10 is not in force, and "operators cannot delete" does not hold.
* **What the ledger anchors still do:**
  * The hash chain makes any edit inconsistent with every copy of a later head.
  * Copies **on the machine** (`data/chain_heads.log`, `status.json`, `data/diagnostics` reports) are writable by that same account,
    so they only raise effort.
  * Only heads that **left the machine** make a rewrite detectable:
    * `Sentinel/<camera>/INDEX/chain_heads.log` on each archive drive (since 973f3b8, 0.3.0);
    * review-export `Export_Manifest.json` `recording_log_head` (since 973f3b8);
    * heads written on custody forms (`Sentinel.exe ledger head`, since 1b03c38);
    * emailed reports.
  * The rolling audit (V-001) detects changed originals, but someone with Full Control could also alter the database. Only an
    off-machine head would then expose it.
* **Present in 0.3.27/0.3.28?** Yes, all of the above.

### G5: software identity per run (ecc67cb)
* **What the recording log records:**
  * `recording_runs.app_version`: the version string only, for example "0.3.28". `__version__` is "0.3.27" at c10c2a0 and "0.3.28"
    at ecc67cb. Present since b39fe1b.
  * `ffmpeg_version`: version string.
  * `host`: hostname.
  * `command_redacted`: FFmpeg argv.
  * `time_method`.
  * Event `service_start`, "Recorder service <version> started", with `config_sha256`, `camera_id` and `platform`, plus
    `config_changed` when the config hash changes.
* **What it does not record:**
  * At ecc67cb there is **no build commit, no executable hash and no FFmpeg file hash** in the log (none found by grep).
  * The "tool identity in the log" (FFmpeg SHA-256) came with 3d25d4f (2026-12-11, 0.3.33 candidate, not released).
* **Tying a recording to a release** can only be done by version string, through `releases/<version>/release.json`
  (`version`, `git_commit`, `built_utc`, per-file SHA-256):
  * 0.3.27 and 0.3.28 share identical `ffmpeg.exe` and `ffprobe.exe` hashes (4acaa47f… and 91dd7d83…);
  * `Sentinel.exe` and `SentinelService.exe` differ between the two builds (5 files differ in total).
* The link from a run to the exact binary therefore rests on the version string being unique per build. That uniqueness is **not
  provable from the log itself**.

### G4, G6, G7 (brief)
* **G4:** the program's self-tests (`selftest.py`, `Sentinel.exe self-test`) came in 3d25d4f (2026-12-11). They are **not in 0.3.28**:
  `selftest.py` is absent at ecc67cb.
* **G6:**
  * SHA-256 has come from `hashlib` throughout.
  * Ed25519 update signing (`update/ed25519.py`) came in 07bab3e (0.3.0).
  * G5 notes that 0.3.18-0.3.28 were installed without a signature check.
* **G7:**
  * Export manifests have recorded the operator, hashes and the recording-log head since 973f3b8 (0.3.0). Present in 0.3.28.
  * The printable chain-of-custody form came in 5315fbf (2026-12-11). It is **not in 0.3.28**.

### Not determined
* The laptop's actual settings (schedule, motion, archive, retention, sound, time reference server, time zone, number of archive
  drives). This decides whether the open residuals were triggered.
* Whether any evidence was made with pre-0.3.0 builds.
* Whether the 0.3.27 and 0.3.28 BUILD-MANIFEST files say `git_dirty=false`.
* The exact introducing commit of the L6 residual (b) beyond its dependence on 90c7593.
