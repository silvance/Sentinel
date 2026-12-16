# Recordings removed by hand, and the schedule that was not switched on

Branch `feature/removed-by-hand`. Owner, 2026-12-15: during a leave the archive drive was taken away and the days of
the leave were entered on the Schedule page, but the box "Use a recording schedule" was not ticked. The recorder
recorded for two weeks until the computer's storage was full. The recordings were deleted from the storage folder by
hand so that recording could go on. From then on Sentinel reported every one of them as missing. "Mistaken recordings
should be correctable."

## 1. What was wrong

* A sealed recording whose file is gone was reported for good: V-001 (integrity check), A-008 (copier), A-004 (waiting
  to be copied), and a review drive that covers those days was refused (E-006). The only way out was
  `new-recording-log`, which removes everything. With the alerts always on, a real problem is easy to miss.
* Periods could be saved on the Schedule page with the schedule off. Only a grey note said that they are not used.

## 2. The correction: `Sentinel.exe removed-by-hand` (administrator)

In the window: System > Diagnostics > "Recordings removed by hand…". It lists the sealed recordings of the log whose
file is not on this computer, asks from which to which date, the person's name and the reason, and writes the
statement. On the command line `--list` only shows the list; the word `REMOVED` confirms.

| Question | Answer |
|---|---|
| Does it delete anything? | No. |
| Does it change or remove a log entry? | No. The recording's entry keeps its SHA-256, size and times. Added: one `retention_deletions` record per recording (state `DONE`, `reason` "removed by hand, stated by ..."), the recording's `local_deleted_utc`, and one `recordings_removed_by_hand` audit event naming them. All are covered by the hash chain, in the existing format 2. |
| What does it claim? | Who stated it, when, why, and which checked archive copies the log lists. Not when the files were deleted, or by whom: the log cannot know that, and the event says so. |
| Can it hide a file that went missing for another reason? | An administrator could state something untrue, with their name in the log. The log check reports such files apart from those the retention rule removed, and a review drive names them. A file that goes missing later is reported as before. |
| When does it refuse? | Without administrator rights, a name or a reason; when the recording folder is not there, cannot be read or holds no recording at all (then a drive is missing, not recordings); when the list changed since it was shown. |
| Which recordings are left alone? | Those whose file is there; those whose own sound file (`.mka`) is still there; those not sealed yet. |

Effects: the integrity alert ends with the next status; the copier stops at its next pass; a review drive can be made
again. Its manifest and summary carry the warning `footage_removed_by_hand` (or `late_...`) with the reason. A
recording with a checked archive copy is named as "only on archive drives", as before.

Limits: it cannot be taken back (an entry in the log never is). Versions before 0.3.38 accept such a log, but their
log check counts these files under "removed by the retention rule"; the record's own reason still tells them apart.
`tools/sentinel_verify.py` is unchanged and accepts the log; it does not look at the files of the computer.

## 3. The Schedule page

Saving with periods on the page and the box not ticked now asks: "Turn it on and save", "Leave it off and save",
"Cancel". Nothing is asked when the box is ticked or there are no periods.

## 4. Tests

`tests/unit/test_removed_by_hand.py` (the alerts, the log and its check, the independent verifier, dates, refusals,
sound files, review drives, the copier, the command) and, in `tests/unit/test_gui_app.py`, the Schedule question, the
dialog and the button through to the log.

1,400 missing recordings (two weeks in 15-minute files) in a synthetic log: listed in 0.1 s, stated in 0.8 s, in
transactions of 100; the log check then passes.

With the built 0.3.38 (2026-12-16, `validation/results/rehearsal-0.3.38`): from 0.3.28 and from 0.3.37, 27 of 27 checks
each. The statement itself was written from the source there, because the command needs an administrator.

Not tried: the statement as an administrator in the built program; the laptop and its log.

Full suite on `47865b9`, 2026-12-15: 2288 passed, 1 failed, 2 skipped, 1 deselected. The failure,
`test_credentials_never_leak`, is a race in the test's own reading of the log (O-4 in
`validation/14_PLAN_TO_SUBMISSION.md`). It was reproduced, the test's reader was corrected, and the test then passed 8
times in a row and once more with the other tests that use that reader. The full suite on the
version (`36955b9`, 2026-12-16): 2289 passed, none failed, 2 skipped, 1 deselected.
