# Rehearsal of the version change with the built programs (0.3.27 and 0.3.28 to 0.3.36)

Run 2026-12-12 (evening, US Central) on the development computer, with `tests/upgrade/rehearsal_built.py`.

* **Old programs:** the exact program folders delivered to the field laptop (`releases/0.3.27` and
  `releases/0.3.28`, "for-the-laptop").
* **New program:** the 0.3.36 build (commit `7a544e7`).
* **Cameras:** test cameras on the same computer, over RTSP. For the new program: H.264 pictures and L16 sound
  (16 kHz, mono), as the SentinelCam is described.

| From | Result | Output |
|---|---|---|
| 0.3.27 | PASS, 28 of 28 | `rehearsal-from-0.3.27.txt` |
| 0.3.28 | PASS, 28 of 28 | `rehearsal-from-0.3.28.txt` |

## What each run showed

1. **The old program** recorded a camera with sound not in use and copied to an archive drive (a folder
   standing in for it). Its own check of its log against the drive: INTACT.
2. **The new program on the same settings file, recordings and log:**
   * it accepts the old settings file;
   * it finds the old log and files INTACT before writing anything;
   * the independent verifier finds the old log and the old drive CONSISTENT.
3. **With the new camera and sound switched on:**
   * 7 native sound files were sealed, all `pcm_s16be`, 16000 Hz, 1 channel;
   * the stored sound is byte for byte what the test camera sent, in both recording runs (before and after a
     6-second camera outage);
   * Status said the camera's own sound is kept, and no sound alert was shown;
   * no error entries, and no recording sealed as damaged;
   * every sound file has a verified copy on the archive drive.
4. **The whole:**
   * the log, with the old version's entries followed by the new ones, is INTACT against the drive, and the
     independent verifier agrees;
   * a review drive was made and verified. It names the sound files, says the sound in the videos is the
     recorder's copy, and its sound files read as 16 kHz PCM.
5. **Going back:** the old program reports the log as altered once native sound has been recorded (expected;
   this is why there is no going back to 0.3.33 or older afterwards).

The alert T-002 (clock not synchronised) was shown throughout. That is this computer's clock, not the test.

## Not covered

* **The update step itself.** `update apply` and the full-folder install swap the program folder and need an
  administrator. The rehearsal starts the new program on the old folders directly.
* **The Windows services,** the real camera, and real drives.
* **One-hour files.** The rehearsal uses 10-second files. Sealing a one-hour sound file was measured separately
  (docs/branches/audio-recording.md).
