# The update as administrator, 0.3.37 (2026-12-13)

Run by the owner with real administrator rights on the development computer. Sentinel was installed in
`C:\Program Files\Sentinel` as on the laptop, with a test site made by 0.3.28's own setup (30-second files, a test
camera on 127.0.0.1, sound off). The files used were those of `releases/0.3.37/for-the-laptop` (build of commit
`be98087`). After each step `tests/upgrade/admin-rehearsal/watch.py` ran `check_state.py`; its output is the step
file.

| Step | What was done | Took | State check | File |
|---|---|---|---|---|
| 1 | Update file `Sentinel-update-0.3.37.sntu`, 0.3.28 to 0.3.37 | 7 s | PASS, 15 of 15 | `step-1-updated-0.3.37.txt` |
| 2 | "Go back", 0.3.37 to 0.3.28 | 5 s | PASS, 15 of 15 | `step-2-rolled_back-0.3.28.txt` |
| 3 | `INSTALL-FULL-FOLDER.cmd`, 0.3.37 over 0.3.28 | 6 s | PASS, 15 of 15 | `step-3-installed-0.3.37.txt` |

Each state check covers: the installed and the kept version, every installed file against its build manifest, no
half-finished folders, what the update recorded, the recorder running again by itself on the expected version, the
entry in the recording log, a recording file begun after the step and sealed, and the installed program's own
check of the recording log (INTACT each time).

Step 3 is the first run of the full-folder install as administrator; in the 0.3.36 round it left no trace.

## Not covered

* The laptop itself: its Windows accounts, its antivirus, anything else in its program folder.
* The "Test picture and sound" button inside the installed 0.3.37 (step B of the sheet): it leaves nothing in a
  log, so there is no record here of what it showed. The same code was run from the command line with the built
  program; see `results/rehearsal-0.3.37/RESULT.md`.
* The Windows services, the real camera, real drives.
