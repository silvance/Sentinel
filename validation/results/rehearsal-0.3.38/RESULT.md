# Built program 0.3.38: self-test, rehearsals of the version change, recordings deleted by hand

Run 2026-12-16 (morning, US Central) on the development computer, by the developer's assistant (an AI model). Nobody
outside the development has repeated it.

* **New program:** the 0.3.38 build (commit `0cbc88b`, built 2026-12-16T12:35:02Z).
* **Old programs:** the program folders made for the field laptop, `releases/0.3.28` and `releases/0.3.37`.
* **Cameras:** test cameras on the same computer, over RTSP (H.264; L16 16 kHz sound for the runs with sound).
* Paths of the development computer are replaced by `<repo>`, `<scratch>` and `<path>` in the outputs.

| What | Result | Output |
|---|---|---|
| Full test suite on the 0.3.38 source (`36955b9`) | 2289 passed, 0 failed, 2 skipped, 1 deselected | - |
| Built program's self-test | PASS, 26 of 26 | `selftest-built.txt` |
| 0.3.28 to 0.3.38 | PASS, 28 of 28 | `rehearsal-from-0.3.28.txt` |
| 0.3.37 to 0.3.38 | PASS, 28 of 28 | `rehearsal-from-0.3.37.txt` |
| Going back to 0.3.28 (sound off) | PASS, 13 of 13 | `goback-0.3.28.txt` |
| Going back to 0.3.37 (sound off) | PASS, 13 of 13 | `goback-0.3.37.txt` |
| Recordings deleted by hand, from 0.3.28 (sound off) | PASS, 27 of 27 | `removed-from-0.3.28.txt` |
| Recordings deleted by hand, from 0.3.37 (sound on) | PASS, 27 of 27 | `removed-from-0.3.37.txt` |

The build (`0cbc88b`) differs from the tested source only in the rehearsal script `tests/upgrade/removed_built.py`,
which is not part of the program. The first two kinds of run are described in `results/rehearsal-0.3.36/RESULT.md`.

## Recordings deleted by hand (`tests/upgrade/removed_built.py`)

Four sealed recordings (with their sound files, where there are any) are deleted from the recording folder. The new
program reports them (V-001, after about a minute), its log check fails, and it refuses a review drive (E-006). It lists
the four, and refuses the statement without administrator rights. After the statement, with the recorder running: the
alert ends within seconds and does not come back in the 75 s watched; the log check passes and counts them as removed by
hand; a review drive is made and names them; the independent verifier finds the log consistent. Another recording
deleted afterwards is reported as before. 0.3.28 and 0.3.37 accept the log and record on in it, but their log check says
of these files that the retention rule removed them after they were archived, which is not so.

**The statement was not written by the built program.** `removed-by-hand` needs an administrator, and this run had
none: the script calls the same function from the source of the same commit.

How the script came to its result: its first run stopped before the part it is for (it tried to delete read-only files
without clearing the attribute). Corrected, it gave 26 of 26 twice. Its check that the alert ends would also have passed
if the status could not be read at that moment; it was tightened, the 75-second watch was added, and both runs were
repeated. The outputs here are from the repeated runs. The alert `T-002` in them is about the clock of the development
computer.

## Also checked

* 0.3.28 and 0.3.37 read `Sentinel-update-0.3.38.sntu` (`update info`) and accept its signature. Update file SHA-256:
  `d3553d9f732909137fdcfd45ceaeb3e59a917603a0e1601c7bd6e4a379d29e8d`.
* The recording log of a run names the build at every start (F-PROV-1).

## Not covered

The statement as an administrator, from the window or the command line; the update as an administrator with these files
(done with the 0.3.37 files, `results/admin-rehearsal-0.3.37`; `sentinel/update` has not changed since); the Windows
services; the field laptop and its log; the real camera; real drives.
