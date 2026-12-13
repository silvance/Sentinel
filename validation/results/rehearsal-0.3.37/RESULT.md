# Rehearsal of the version change with the built programs (0.3.27 and 0.3.28 to 0.3.37)

Run 2026-12-13 (morning, US Central) on the development computer, with `tests/upgrade/rehearsal_built.py` and
`tests/upgrade/goback_built.py`. It repeats `results/rehearsal-0.3.36` with the 0.3.37 build. 0.3.37 differs
from 0.3.36 only in "Test picture and sound" (`sentinel/avtest.py`); recording is unchanged.

* **Old programs:** the exact program folders delivered to the field laptop (`releases/0.3.27` and
  `releases/0.3.28`, "for-the-laptop").
* **New program:** the 0.3.37 build (commit `be98087`, built 2026-12-13T14:50:32Z).
* **Cameras:** test cameras on the same computer, over RTSP. For the new program: H.264 pictures and L16 sound
  (16 kHz, mono), as the SentinelCam is described.
* **Also running on the computer at the time:** the administrator rehearsal's installed Sentinel 0.3.28,
  recording a small test camera.

| What | Result | Output |
|---|---|---|
| 0.3.27 to 0.3.37 | PASS, 28 of 28 | `rehearsal-from-0.3.27.txt` |
| 0.3.28 to 0.3.37 | PASS, 28 of 28 | `rehearsal-from-0.3.28.txt` |
| Going back, 0.3.28, then 0.3.37 with sound off, then 0.3.28 again | PASS, 13 of 13 | `goback-0.3.28.txt` |

What each run shows is described in `results/rehearsal-0.3.36/RESULT.md`; the checks are the same.

## Also checked on the 0.3.37 build

* **The built program's self-test:** PASS, 25 of 25.
* **The 0.3.27 and 0.3.28 programs read `Sentinel-update-0.3.37.sntu`** (`update info`) and accept its
  signature. Update file SHA-256: `c98ce93cdb66d919f6ddf50a79965f23ef3f84048fcf6999db4969449b8c275b`.
* **"Test picture and sound" of the built program** (`Sentinel.exe av-test`):
  * test camera sending L16 sound: answer after 13 s, sound named as L16, 16000 Hz, 1 channel, with its level;
  * test camera that announces G.711 sound and sends none: answer after 47 s, with the picture, and "the camera
    says it sends G.711 µ-law, 8000 Hz, 1 channel, but NONE ARRIVED in 30 seconds of this test". With 0.3.36
    the same camera gave "(TimeoutExpired)" after 57 s.
* **Full test suite on the 0.3.37 source:** 2,218 passed, 1 failed, 2 skipped (1 deselected, as before). The
  failure was `test_time_accuracy.py::test_slow_camera_and_drifting_pc_clock_stay_on_reception_time`. Its file
  was run again alone and passed (3 of 3). The suite ran while the administrator rehearsal's recorder and two
  test cameras were running on the same computer; that this caused the failure is likely, not shown.

## Not covered

As in `results/rehearsal-0.3.36`: the update step itself (see `results/admin-rehearsal-0.3.36` and
`results/admin-rehearsal-0.3.37`), the Windows services, the real camera, real drives.
