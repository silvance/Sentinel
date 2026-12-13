# Addendum for Sentinel 0.3.34: the blocking findings after the fixes

Written 2026-12-12. It is an addendum: the 0.3.33 package (01–12) is left as it was written. Where this file
and the 0.3.33 files differ, this file describes 0.3.34 and the 0.3.33 files describe 0.3.33.

* **Candidate:** Sentinel 0.3.34, source commit `dd13b4e` (branch `release/0.3.34`).
  * Build: 2026-12-12T16:13:09Z, 1,172 files, build manifest SHA-256 `6b76a608…054cde`.
  * Signed update file: SHA-256 `523d7792…a529c6`.
  * Details: `results/inventory/build-identification-0.3.34.json`.
* **Who did it:** the developer's assistant (an AI model), for the developer. **It is not an independent
  evaluation. Sentinel is not validated, certified, approved or compliant with any standard.**

## 1. What changed

| 0.3.33 finding | 0.3.34 | Proof (criteria unchanged) |
|---|---|---|
| **F-VID-1** recorder ends a working connection (`connect_timeout`) under the shipped timeouts | **Fixed.** Bytes written to the files count as media, and the connect timeout allows for FFmpeg's 5 s stream analysis. A file timed from its date is flagged `clock_anomaly` | `results/video-0.3.34` (branch); `results/merged-0.3.34` (merged): `stall_defaults` and `stall` pass every criterion, 3 of 3 each |
| **F-VID-2** concealed pictures sealed without a flag | **Disclosed, not removable.** Pictures decoded without their reference pictures are named, with times and per-picture-list lines, in the log (`pictures_without_reference`) and the export | `results/video-0.3.34-vid2`; merged: 14 of 14 runs name exactly the concealed pictures and nothing else |
| **F-LOG-1** independent verifier lacks six docs/12 rules | **Fixed,** plus a seventh rule (a dropped table that held entries) | `results/integrity-0.3.34`; merged: TC-LOG 28 of 28 in all three checkers |
| **F-AUD-3/4** sound conversion not recorded or disclosed | **Fixed.** An `audio_source` event per connection records what the camera sent and what was stored. The export says the AAC is the recorder's lossy copy and where the camera's own sound is | `results/audio-0.3.34`; merged: TC-AUD-12 PASS |
| **G2** the camera's own sound not kept | **Changed:** native camera sound, on by default with sound. It is kept byte for byte in `.mka` files (chain format 2) | `results/native-audio-l16` (simulated RTSP L16 camera, clean, outage and kill ×3) |

**Found during the fixes and closed.** Sentinel's own log check accepted a forged entry numbered below 0. Paired
with a row added by hand, the log was reported INTACT. docs/12 9.2 now has step 0, and both programs report it.
This was found by the F-LOG-1 parity tests (see `results/integrity-0.3.34/RESULT.md`, addendum).

**Also in 0.3.34 (no claim depends on it):** Settings › Storage shows how long the archive drive in use lasts.

## 2. Tests run on the merged code

* **Full test suite:** 2,200 passed, 3 skipped, 2 failed. Both failures were caused by the merge:
  * a 60-second cache froze the archive drive's free space, so A-009 did not clear at once;
  * a test still expected the camera's own sound not to be kept.

  Both were fixed, and their test files pass (25 passed). The full suite was then run again on `42474af`:
  **2,202 passed, 0 failed**.
* **The built program's self-test** (`Sentinel.exe self-test`) at first failed.
  * Cause: native sound's self-test generated its test sound with the simulator package, which the build
    deliberately leaves out. Every test run from source had passed, so only running the built program showed
    it.
  * Fix (`dd13b4e`): the two signal generators moved into the shipped code, and a new test fails if any shipped
    module imports the simulator. The self-test, native-sound and guard tests on `dd13b4e`: 52 passed.
  * **The rebuilt program's self-test: PASS, 25 of 25.** This includes native sound: the stored sound is
    exactly the bytes sent, and one changed bit in a sound file is reported.
* **Fix proofs on the merged code:** `results/merged-0.3.34/RESULT.md`.
* **Upgrade test from 0.3.28** (the field laptop's version) to 0.3.34: PASS, 11 of 11. Its simulated camera
  sends no sound, so native sound is not exercised by it.

## 3. What is still open

* **The real camera path is untested.** Every recording test used simulated cameras (MPEG-TS over TCP, and
  RTSP/RTP for sound). The deployed SentinelCam's RTSP stream, its key-picture interval and its RTP time
  stamps have not been recorded by Sentinel. This was item 5 of the 0.3.33 blocking list and it is still open.
* **The freeze case still fails three criteria**, for reasons that are disclosed, not hidden:
  * VID-01 and VID-03: the concealed pictures cannot be made right (F-VID-2 names them);
  * VID-04: the criterion's wording (F-VID-4 in 10).
* **F-VID-1, residual window.** A camera that starts sending only late in an attempt (after `connect_timeout_s`,
  within about 6 s of `connect_timeout_s` + 10 s) can still be ended as `connect_timeout`, and FFmpeg's held
  media is lost. FFmpeg gives no sign of reception while it analyses a stream.
* **A camera that never sends is now reported about 10 s later** than in 0.3.33 (30 s with the shipped
  settings).
* **O-1:** a last file at a graceful stop is sometimes sealed CORRUPT. Seen again in the merged µ-law run.
  Explained in section 6: a file holding only two pictures, which FFprobe cannot identify.
* **Rolling back after native sound:** 0.3.33 and older report a log with native sound files as ALTERED (they
  do not know chain format 2).
* **Everything else in 10** that is not listed in section 1 is unchanged.

## 4. Assessment

**Still not ready for independent evaluation of the recording function. Closer than 0.3.33.**

* **Defects 1–4 of the 0.3.33 blocking list** are fixed or disclosed, and their ground-truth tests now pass
  with the same criteria. The exception is the freeze case's three criteria, explained above.
* **The remaining blocker is test 5:** recording from the real SentinelCam over RTSP on a closed network. That
  includes video, L16 sound kept natively, faults (unplug, freeze, reboot) and the clock.
* **Before go-live, the minimum is a 10-minute recording from the real camera,** checked for:
  * the `audio_files` rows say `pcm_s16be`, 16000 Hz, 1 channel;
  * no sound warnings;
  * `ledger verify --check-files` gives INTACT;
  * the `.mka` plays.
* **For an independent evaluation,** the package's video and sound tests should then be re-run against that
  camera.

## 5. After 0.3.34 (added 2026-12-12)

The ground-truth results above are for 0.3.34. Two small releases followed. Neither changes how pictures or
sound are recorded, sealed or logged, and the ground-truth tests were not re-run for them.

* **0.3.35:** Settings › Camera shows all sound settings in one group. Full test suite on its commit
  (`1a4b0da`): 2,204 passed, 0 failed.
* **0.3.36:** fixes from a review of the 0.3.34 and 0.3.35 changes (docs/branches/audio-recording.md, "Review of
  0.3.34 and 0.3.35"):
  * Status says whether the camera's own sound is being kept, with a new alert, N-003, when it is not;
  * a review drive is refused (E-006) when a sealed sound file is missing, instead of leaving it out silently;
  * FFmpeg's stream mapping is read from the video files' output only;
  * the archive-drive estimate allows for the copier's reserve.


## 6. Observation O-1 explained (2026-12-12)

O-1 was "a sound-only last file at a graceful stop is sometimes sealed CORRUPT". The cause was found by reading
the transport packets of such a file (the µ-law run of `results/merged-0.3.34`, `seg_000007.ts`, 1,692 bytes):

* **The file is not sound-only.** Its 9 transport packets are the start-of-file tables (3), two pictures (the
  key picture that began the file and the next one) and one block of sound (4).
* **Why it is sealed CORRUPT:** FFprobe cannot identify a video stream from two pictures, so the sealing step
  records `no_video_stream`. The file is kept, hashed and sealed; it is flagged, and a 0.06–0.13 s gap is logged
  for it.
* **When it happens:** only when the recording stops within one or two pictures after a new file has begun.
* **Why the tests showed it often:** they wait until a file has been sealed and then stop at once, so their
  stops fall just after a file boundary, with files 4 seconds long. Stops at random times did not produce it
  (0 of 20 by the audio-fix agent; 0 of 20 on 2026-12-12 with stops 0 to 1.5 s after a new file appeared, where
  FFmpeg took about half a second to act on the stop).
* **Expected rate in use:** with one-hour files and 30 pictures a second, a stop at a random moment has about a
  1 in 50,000 chance of falling in that window (0.07 s in 3,600 s).
* **Not changed.** The file's two pictures and its sound are kept and flagged, not lost. Recognising such a file
  as a short valid recording would need the sealing step to read transport packets itself; that is not worth a
  change to the recorder before the go-live.
