# TC-AUD re-run for 0.3.34: sound source recorded and disclosed (findings F-AUD-3, F-AUD-4; also F-AUD-1, F-AUD-5)

Branch `fix/aud-disclosure`, product code of 0.3.33 plus the fix (the version number is unchanged). Criteria:
`validation/results/audio/REPORT.md`, pre-registered, **unchanged**; the test scripts in `validation/tests/audio/`
are unchanged.

## Commands

From the repository root (Git Bash; `<prog>` = Sentinel's program folder with the bundled FFmpeg n9.0.2,
`<work>` = an empty scratch folder):

    PYTHONPATH="src;tests;tests/unit;tests/integration;validation/tests/audio" \
      python validation/tests/audio/run_tc_aud.py --work <work> --out validation/results/audio-0.3.34/raw \
      --recorder-ffmpeg-dir <prog>/ffmpeg --only l16 --runs 3
    PYTHONPATH=... python validation/tests/audio/run_tc_aud.py --work <work> \
      --out validation/results/audio-0.3.34/raw --recorder-ffmpeg-dir <prog>/ffmpeg --only mulaw --runs 1
    cd validation/tests/audio && python summarize.py ../../results/audio-0.3.34
    python validation/results/audio-0.3.34/compare.py validation/results/audio validation/results/audio-0.3.34 \
      validation/results/audio-0.3.34/comparison_0.3.33_vs_0.3.34.json

Before (unchanged 0.3.33 code, from a copy of the base commit): the same command with `--only l16 --runs 1`
(`raw_before_0.3.33/`). The host name was replaced by `<pc>` in the raw files afterwards, as in
`validation/results/audio/raw/`. Other agents were using the PC at the same time.

## TC-AUD-12 (labelling in exports and docs): before PARTIAL, after PASS

FAIL criterion (unchanged): "the export or a doc presents the sound as the original or as verified". The 0.3.33
verdict was PARTIAL because nothing said what the sound was converted from or that the camera's sound was not
kept (F-3 to F-6).

Before (0.3.33 code, `raw_before_0.3.33/run_l16_run1.json`, reproduced 2026-12-12):
* recording log: only `audio_enabled` and `audio_recorded` ("Sound is recorded with the video (AAC, 16000 Hz,
  1 channel; converted to AAC by the recorder)"); nothing about L16;
* manifest: `"audio": {"included": true, "in_originals": ["aac"], "in_every_source": true, "made_by": "copied
  unchanged (-c:a copy)"}`; derivative `made_by` "... stream copy (-c copy) ...; no re-encoding";
* summary: "2 of 2 videos have the sound that was recorded with them (see Notes)".

After (all four runs, `raw/run_*.json`):
* **Recording log**: one `audio_source` event per recording run with sound (2 per run here: before and after
  the outage), e.g. "Sound of this recording run: the camera sent L16 (uncompressed 16-bit PCM), 16000 Hz,
  1 channel, 16 bits per sample; the recorder converted it to AAC, 16000 Hz, 1 channel (lossy). The camera's
  own sound is not kept." Detail (L16 run 1): `camera_sound` = `pcm_s16be`, 16000 Hz, 1 channel, mono, `s16`,
  256 kbit/s, 16 bits per sample; `ffmpeg_stream_mapping` = `pcm_s16be (native) -> aac (native)`;
  `stored_sound` = AAC LC, 16000 Hz, 1 channel, 96 kbit/s asked for, 48.6 kbit/s estimated by FFprobe on the
  first file; `converted_by_recorder` true; `camera_sound_kept` false. µ-law run: `pcm_mulaw`, 8000 Hz,
  1 channel, 8 bits per sample, 64 kbit/s, mapped `pcm_mulaw (native) -> aac (native)`, stored AAC 8000 Hz
  (29.7 kbit/s estimate).
* **Manifest** per video: `made_by` "this MP4's sound is the sound of the original recording files (.ts),
  copied unchanged in this step (-c:a copy); see sound_origin for how that sound was made"; `sound_origin`
  names the camera's format and says `made_by_recorder: true`, `camera_sound_kept: false`;
  `covered_by_picture_check: false`; `statement` "The sound is a lossy AAC listening copy that the recorder
  made from the camera's sound, which the camera sent as L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel,
  16 bits per sample. The camera's own sound was not kept. The MP4 videos carry that sound copied unchanged
  from the original recording files (.ts); making the MP4 did not change it. The check of the pictures against
  the original recordings (content_sha256, content_check, the per-frame SHA-256 lists) does not cover the
  sound; only each file's own SHA-256 does." Overall: a top-level `sound` block with the same statement;
  every original with sound has a `sound` entry. The content-check description now says "picture (video
  frame)" and "pictures only: the sound is not compared".
* **Summary**: "Sound. 2 of 2 videos have sound. The sound is a lossy AAC listening copy that the recorder made
  from the camera's sound, which the camera sent as L16 (...). The camera's own sound was not kept. The MP4
  videos carry that sound copied unchanged from the original recording files (.ts); making the MP4 did not
  change it. The check of the pictures against the original recordings does not cover the sound." Each video
  row: "with sound (AAC copy made by the recorder)".
* **README_FIRST.txt**: a section "IF A VIDEO HAS SOUND" (lossy listening copy made by the recorder, camera's
  own sound not kept, the summary and manifest name the camera's format, picture checks do not cover sound).
* **Docs**: docs/04, docs/06, docs/11 (G2, P12), docs/13 §4 and docs/branches/audio-recording.md updated (F-AUD-1,
  F-AUD-5).

Nothing in the export or the updated docs presents the sound as the camera's original or as verified:
**TC-AUD-12 PASS** (all four runs; the sentences are in `raw/run_*.json`,
`analysis.export.export_sentences_about_sound`).

## Every fidelity result unchanged

Same pre-registered thresholds. `comparison_0.3.33_vs_0.3.34.json` (made by `compare.py`) sets each 0.3.33 run
beside its re-run; `summary.json`, `connections.csv`, `tones.csv`, `sweep_response.csv` as in the 0.3.33 folder.

| Case | 0.3.33 (L16 x3, µ-law run 1) | 0.3.34 re-run (L16 x3, µ-law x1) | Verdict |
|---|---|---|---|
| TC-AUD-03 sound recorded, labelled converted | AAC 16000/8000 Hz mono in every sealed file; status "Recorded (AAC, ... ; converted by the recorder)" | the same; status text unchanged | PASS (unchanged) |
| TC-AUD-04 lag changes / drift | 0 lag changes; drift -1.18 to +0.18 ppm | 0 lag changes in all 8 connections; drift -0.15 to +0.50 ppm | PASS (unchanged) |
| TC-AUD-05 steady SNR (L16 / µ-law) | 51.6 and 49.6-51.1 dB / 37.4, 40.2 dB | 51.6 and 49.6-51.1 dB / 37.45, 40.24 dB | PASS (measured; unchanged) |
| TC-AUD-05 tone level / frequency error | <= 0.012 dB, <= 0.0016 Hz (L16); <= 0.023 dB, <= 0.0018 Hz (µ-law) | identical | PASS (unchanged) |
| TC-AUD-05 stored bit rate per file | 48.5-60.5 kbit/s (16 kHz); 29.7-34.5 (8 kHz) | 47.3-60.5 kbit/s, means 54.9-55.6 (16 kHz); 29.7-34.5, means 32.3/33.2 (8 kHz) | measured |
| TC-AUD-06 file boundaries | 0 samples lost or repeated (content), PTS step <= 0.54 sample | 80 boundaries: 0 lost or repeated; PTS step <= 0.536 sample | PASS (unchanged) |
| TC-AUD-07 outage | missing sound = not sent by the camera; ledger gap 0.05-0.11 s shorter | missing = not sent exactly (6.82, 7.60, 7.64, 7.16 s); ledger gaps 0.07-0.13 s shorter | PASS (unchanged) |
| TC-AUD-08 A/V offset in the stored files | -0.056 to +0.056 ms (L16); 0.000 ms (µ-law) | -0.056 to +0.056 ms (L16); 0.000 ms (µ-law) | PASS (unchanged) |

Whole-connection SNR including the edges varies from run to run in both versions (it is dominated by the last
AAC frame before a stop or an outage, REPORT.md "edges"); it is not a criterion.

### Observation O-1 seen twice in the re-run

In L16 run 3 and the µ-law run the last file at the graceful stop was a sound-only file (1128 and 1316 bytes),
sealed CORRUPT with a 0.06 / 0.13 s `within_segment` gap: observation O-1 of the 0.3.33 report (there 1 of 7
reported stops, plus 1 in the development trial). It is not a fidelity criterion, and the only recorder change
here is FFmpeg's log level for runs with sound. To check that this change does not cause it, two extra
experiments were run (scripts not kept in the repository; results quoted here):
* plain bundled FFmpeg with the recorder's arguments against the L16 test camera, `q` at a random 6-10 s:
  `-loglevel warning` 0 of 12, `-loglevel level+info` 0 of 12 sound-only last files;
* the real recorder (harness), one connection, stop at a random 14-18 s, 8 stops each: 0.3.33 code 0 of 8,
  0.3.34 code 0 of 8 CORRUPT files.
Neither reproduces O-1, with or without the change. O-1 stays an open observation (its rate is not known; in
the runs where it appeared, the stop came after a reconnection). No evidence links it to this fix.

## What is not shown here

* The real SentinelCam; RTSP with G.711 (µ-law came over NUT, as in 0.3.33); Windows services.
* TC-AUD-01, L16-02, 09, 10, 11, 13 were not re-run (no code on their path changed: decoding, the camera, the
  verifier, the review-video join). The `audio_source` event depends on FFmpeg's info-level stream
  description; its format is FFmpeg's, not a documented interface. If a later FFmpeg words it differently, the
  event says the camera's format was not read rather than guessing (unit-tested parsing; regression tests in
  `tests/unit/test_audio_disclosure.py`).
