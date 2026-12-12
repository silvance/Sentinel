# 0.3.34: the fix proofs re-run on the merged release code

Run 2026-12-12, 14:54–15:20 UTC, on branch `release/0.3.34` at `7b4463a`. That commit has all four fix
branches (F-VID-1, F-VID-2, F-LOG-1, F-AUD-3/4), native camera sound (`feature/native-audio`, on by default
with sound) and the archive-drive estimate.

The fixes were each proven on their own branch (`video-0.3.34`, `video-0.3.34-vid2`, `integrity-0.3.34`,
`audio-0.3.34`, `native-audio-l16`). This run repeats those proofs on the combined code. The scripts and
acceptance criteria were not changed.

* **How it was run:** one after another, never in parallel, with the bundled FFmpeg n9.0.2 (`rerun_merged.sh`;
  the console output is in `console.txt`).
* **Personal data:** the PC name in the raw JSON was replaced with `<pc>`, as in the earlier results.

## Video (TC-VID / TC-TIME), `video/`

The reference stream was regenerated: ref.ts SHA-256 `b1756665…2ee0b6`, the same as every earlier run, and the
losslessness check passed.

| Case | Runs | Verdicts |
|---|---|---|
| `stall_defaults` | 3 | all criteria PASS in all 3 (F-VID-1's case). 1 picture not stored per run |
| `stall` | 3 | all PASS |
| `outage` | 3 | all PASS |
| `clean4`, `clean10` | 1 each | all PASS |
| `freeze` | 3 | VID-01, VID-03 and VID-04 FAIL; the others PASS. The same as before and after the fixes on their branches (below) |

* **Times:** errors are +0.067 to +0.118 s against the send time in all 14 runs. No file was timed from its
  date.
* **The freeze failures are not new:**
  * VID-01 and VID-03 fail on the 2 pictures that decode to concealed content (F-VID-2: they cannot be made
    right, only named);
  * VID-04 fails on the criterion wording recorded in 0.3.33 (F-VID-4: the 120 pictures the camera never sent
    lie in the recorded within-file gap).

**F-VID-2 check** (`check_vid2.py`, `video/check_vid2.json`): PASS in all 14 runs.
* In each freeze run, exactly the 2 concealed pictures are named (`seg_000003.ts` lines 43 and 44), with times
  that contain them.
* In every other run, nothing is named.

## Recording log (TC-LOG-01..28), `integrity/`

* All 28 cases give the expected result in Sentinel, the independent verifier and the standard check
  ("ok/ok/ok").
* TC-LOG-22..27, which failed for the verifier in 0.3.33 (F-LOG-1), now give ALTERED in both programs.

## Sound (TC-AUD), `audio/`

L16 16 kHz ×1 and G.711 µ-law ×1. Native sound was on, as it is by default.

* **Fidelity of the AAC copy in the video files is unchanged:**
  * steady SNR, L16: 51.4 and 49.6 dB;
  * steady SNR, µ-law: 37.9 and 40.2 dB.
* **The RTSP copy check is still exact:** L16 through the bundled FFmpeg is byte for byte.
* **Disclosure (TC-AUD-12): PASS.** Each run has 2 `audio_source` events, one per connection. The log says, for
  example: "the camera sent L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, 16 bits per sample; the
  recorder converted it to AAC … (lossy) for the video files. The camera's own sound is also kept unchanged, in
  the run's sound files (aud_NNNNNN.mka)." The export statement says the same.
* **Native files:** `.mka` files were written in both runs.
* **Observation O-1 appeared again** in the µ-law run: the sound-only last file at a graceful stop was sealed
  CORRUPT and recorded as a 0.12 s `corrupt_segment` gap. It is still open, with its rate unknown (see
  `audio-0.3.34/RESULT.md`).

## Native sound and the connection fix (integration tests)

`test_native_audio_l16.py`, `test_native_audio_recording.py` and `test_connect_during_freeze.py`: **8 passed**.

These include the byte-exact checks of the camera's own L16 sound. Those are clean, outage and kill runs against
a simulated RTSP camera; the real camera was not used.

## Not covered here

* **The real SentinelCam over RTSP.** Every run used simulated cameras.
* **The full TC-AUD set.** Only one run per format was made, not three.
