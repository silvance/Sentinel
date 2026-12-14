# F-EXP-3 and F-EXP-4 re-run: Sentinel's own checks of a review drive and an archive drive (TC-EXP)

Branch `work/findings-0.3.38` (development of 0.3.38; the version number is still 0.3.37), commit `a9306e9`.
Run 2026-12-14 UTC on the development computer (Windows 11, Python 3.14.3), from the source tree.
This records a test re-run during development. It is not a test of a built or installed program, and it does
not validate or certify Sentinel.

## 1. The findings

* **F-EXP-3** (10, CL-08): Sentinel never re-checked a finished review drive. `export verify-content` answered
  "already checked" without reading it, in all 16 review-drive cases.
* **F-EXP-4** (10, CL-07): when an archive drive was attached again, Sentinel compared names and sizes, not
  hashes. A file changed without changing its size stayed VERIFIED in the log (TC-EXP-25, -27).

## 2. What was changed

* `export verify-content` (the Drives page's "Check the video on the drive") now reads every file the finished
  exports put on the drive and compares its SHA-256 with this computer's export record. A file that is missing
  or differs fails the check (E-003). Files in the export's folders or at the top of the drive that are not part
  of the export are named in the result and in the log event `export_drive_rechecked`; they do not fail it.
  Nothing on the drive and nothing in the record of the export is changed (commit `2038d1e`).
* The archive copier now reads every copy that was on a drive when it was attached, one file at a time while
  nothing waits to be copied, and compares its SHA-256 with the recorded one. A copy that differs is marked
  LOST like a missing one (event `archive_copy_changed`); the recording is copied again if this computer still
  has it, and the file that differs is moved aside, not deleted. The event `archive_drive_rechecked` says when
  the whole drive has been read (commit `a9306e9`).

## 3. Commands

From the repository root, with `PYTHONPATH="src;tests;tests/unit;tests/integration"`, the project's Python,
`SENTINEL_DIST` set to this checkout's `dist/Sentinel` (for its bundled FFmpeg n9.0.2) and
`SENTINEL_VALIDATION_RESULTS` set to a folder outside the repository:

```
python validation/tests/integrity/make_site.py <empty work folder>
python validation/tests/integrity/tc_exp.py <work folder>
```

The results of the 0.3.33 run (`validation/results/integrity/tc_exp_results.json`) were not touched.
`tc_exp_results.json` and `tc_exp_console.txt` here are this run's. The environment block of the JSON still
labels the bundled FFmpeg "0.3.32 build": that label is fixed text in `common.py`; the FFmpeg used is the one in
this checkout's `dist/Sentinel`, with the SHA-256 the block gives.

## 4. Changes to the test code, and why

`validation/tests/integrity/tc_exp.py` and `common.py` (commit `a9306e9`):

* **Expected values.** The SENTINEL column's expected value was changed from "not detected" to "detected" for
  TC-EXP-02 to -16, -25 and -27, before the first run against the changed code. The other four checkers'
  expected values are unchanged.
* **A file that is not part of the export counts as detected** when the command names it (TC-EXP-03, -08, -14,
  -15). The command then still ends "complete": it names such files, it does not fail on them.
* **The copier is stepped until it has nothing left to do**, because the reading-again happens after the
  attach, one file a step.
* **TC-EXP-08** put its planted file into a folder named for the day of the first run (2026-12-12) and could
  not run on another day. It now uses the day folder of the genuine videos.
* **`SENTINEL_VALIDATION_RESULTS`** lets a later run write somewhere else than the 0.3.33 results.

## 5. Result

24 of 24 cases as expected. The first run of the day stopped at TC-EXP-08 for the reason above; a second run
was complete but made with uncommitted changes; the run kept here was made from commit `a9306e9` with a clean
source tree.

| Case | Sentinel's own check, 0.3.33 | Now |
|---|---|---|
| TC-EXP-01 review: genuine | not detected | not detected |
| TC-EXP-02 file missing | not detected | **detected** |
| TC-EXP-03 file duplicated | not detected | **detected** (named) |
| TC-EXP-04 file renamed | not detected | **detected** |
| TC-EXP-05 MP4 truncated | not detected | **detected** |
| TC-EXP-06 original damaged (1 bit) | not detected | **detected** |
| TC-EXP-07 MP4 damaged, same size | not detected | **detected** |
| TC-EXP-08 file added | not detected | **detected** (named) |
| TC-EXP-09 MP4 changed, lists rewritten | not detected | **detected** |
| TC-EXP-10 MP4 changed, lists and custody form rewritten | not detected | **detected** |
| TC-EXP-11 sound added to an MP4, lists and form rewritten | not detected | **detected** |
| TC-EXP-12 custody form's SHA-256 edited | not detected | **detected** |
| TC-EXP-13 custody form's operator edited | not detected | **detected** |
| TC-EXP-14 forged custody form naming another export | not detected | **detected** (named) |
| TC-EXP-15 forged copy of the custody form | not detected | **detected** (named) |
| TC-EXP-16 custody form deleted | not detected | **detected** |
| TC-EXP-20 archive: genuine | not detected | not detected |
| TC-EXP-21 file missing | detected | detected |
| TC-EXP-22 file duplicated | not detected | not detected |
| TC-EXP-23 file renamed | detected | detected |
| TC-EXP-24 file truncated | detected | detected |
| TC-EXP-25 file damaged, same size | not detected | **detected** |
| TC-EXP-26 file added | not detected | not detected |
| TC-EXP-27 file changed (same size), all four lists rewritten | not detected | **detected** |

The other checkers (the independent verifier, SHA256SUMS with standard tools, the custody form, the log) gave
the same result in every case as in the 0.3.33 run.

## 6. Limits

* **Sentinel's own check of a review drive needs the computer that made the export.** It compares with that
  computer's export record. On any other computer the independent verifier is the check (docs/13). TC-EXP-10,
  -11, -13, -15 and -16 are still not visible on the drive alone.
* **Files that are not part of the export are named, not failed** (TC-EXP-03, -08, -14, -15), and only in the
  export's own folders and at the top of the drive.
* **The archive copier does not look for files it did not record** (TC-EXP-22, -26: unchanged). The independent
  verifier and SHA256SUMS report them.
* **The archive drive is read again in the background.** Until the reading reaches a changed copy, the log
  still says VERIFIED for it. A drive taken out with Swap before the reading is complete has not been read to
  the end; the log then holds no `archive_drive_rechecked` event for that attachment.
* **Only the drive the copier is using is read again**, also while it is full and waits to be swapped (added
  after this run, commit after `6339d54`, with its own unit test). A second, full drive that sits in the dock
  while copying goes to another drive is not attached and is not read again, as it is not compared by size
  either.
* **Return to service still compares names and sizes only** before it deletes the copies from the drive. The
  office's check of its own copy covers their content (docs/04).
* Unit and integration tests: `tests/integration/test_review_export.py` (a finished drive read again; a file
  changed, missing or added; a drive this computer never exported to; the drive removed during the check) and
  `tests/unit/test_archive_units.py` (a copy changed without changing its size; an unchanged drive; new
  recordings copied first; Swap does not wait; the drive pulled during the reading).
