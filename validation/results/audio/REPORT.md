# TC-AUD: fidelity of the stored sound (G.711 converted to AAC), Sentinel 0.3.33

Status: PRE-REGISTERED ACCEPTANCE CRITERIA ONLY. Written and committed before any TC-AUD recording run, so the
criteria cannot have been tuned to the results. Results are added below this section later; the criteria here
are not to be changed afterwards.

## What is claimed (the yardstick)

* `validation/03_FORENSIC_CLAIMS.md` CL-11: "the AAC track is a lossy derived copy of the camera's audio,
  aligned with the video to within a measured offset. Sentinel does NOT claim that the stored audio equals the
  camera's audio, and the picture hashes do not cover audio." Accept: "fidelity is MEASURED and reported
  against a known reference (offset, signal-to-noise ratio, missing or extra samples, drift, audio-to-video
  offset). There is no pass threshold for exactness."
* `docs/branches/audio-recording.md` "What the option does": "The sound is converted to AAC by the recorder
  (`-c:v copy -c:a aac -b:a 96k`; ... 48 kbit/s at 8 kHz)"; "The converted sound is the recorded evidence
  item: there is no copy of the camera's original sound bytes." "Things to know": "In the first file after a
  (re)connection the sound starts a little before the first picture".
* `tests/integration/test_audio_recording.py` (the existing test): "converted to AAC with the video copied and
  files contiguous and sealed".
* `docs/11_FORENSIC_SOUNDNESS.md` P12: "Sound converted to AAC is labelled; the export says the picture check
  does not cover sound"; G2: "the camera's original sound is not kept".
* Standards: STD-SWGDE-A-01 (transcoding to be disclosed and tested), STD-SWGDE-A-02 (a transcoded version is
  not an original recording), STD-SWGDE-A-03 (test on known data).

Because CL-11 claims no exactness, most TC-AUD cases MEASURE and report. A case FAILS only where the result
contradicts what the documentation does say. The criteria below say, before any run, what would contradict it.

## Ground truth and its independence

* Reference programme generated in Python standard library (`validation/tests/audio/refgen.py`): 8 kHz,
  1-second frames: a click marker at sample 0 of every second, a 12-bit second counter (FSK 1200/2400 Hz),
  then a test section cycling every 16 s (log sweep 50-3900 Hz, silence, tones 100-3900 Hz at -20 dBFS,
  1 kHz at -3/-10/-20/-30/-40/-60 dBFS, a two-tone). G.711 mu-law and A-law encoders/decoders written for
  this validation from the ITU-T G.191 reference algorithm (`g711.py`), checked against known G.711 table
  values. Ground truths: the G.711 byte stream (what the camera sends) and its exact decoded PCM.
* Video marker: a white bar on the first picture of every programme second plus the second number in binary,
  so the audio click and the picture flash of the same second can be paired.
* Shared assumptions, stated: decoding the stored AAC needs an AAC decoder. FFmpeg's (system 9.0.1 build) is
  used for all measurements, and Sentinel's AAC encoder is also FFmpeg's, so FFmpeg is on both sides of that
  step. As an independent cross-check, the same files are also decoded by VLC's FAAD2 plugin (a separate AAC
  decoder implementation, with VLC's own MPEG-TS demuxer) where VLC is installed. Picture and audio time
  stamps are read with FFprobe (FFmpeg): a consistency check of FFmpeg's view of the files, not an
  independent timing reference.
* Transport: MPEG-TS cannot carry G.711 as sound (measured: FFmpeg reads it back as a `bin_data` data stream),
  so the test camera sends NUT over TCP on loopback (`input_format = "nut"`, allowed by Sentinel for
  development sources). RTSP/RTP depacketisation and RTCP timing of a real camera are NOT exercised.

## Pre-registered criteria

| ID | Assertion | Expected result (written before running) | FAIL if |
|---|---|---|---|
| TC-AUD-01 | The G.711 reference implementation is correct | All G.711 known-value and round-trip checks pass; FFmpeg's pcm_mulaw/pcm_alaw decoders (system and bundled build) turn the reference bytes into exactly the reference PCM: 0 differing samples. (FFmpeg comparison is a consistency check between two implementations of one standard.) | any check fails or any sample differs |
| TC-AUD-02 | The test camera sends exactly the reference | Sound bytes extracted from the captured outgoing stream of every connection equal the reference bytes from the connection's start sample: 0 differing bytes; in that stream the click of second N and the flash of second N have equal time stamps (A/V offset 0 +- 1 ms). | any byte differs or source A/V offset > 1 ms (then the test, not Sentinel, is faulty) |
| TC-AUD-03 | Sound is recorded and labelled as converted | Status "Recorded (AAC, 8000 Hz, 1 channel; converted by the recorder)"; one `audio_recorded` event; every sealed file has one AAC 8000 Hz mono stream and the copied H.264 stream; `validation_detail.audio` = aac/8000/1 | sound missing from any sealed file of a connection that sent sound, or labelled anywhere as the camera's original/unchanged sound |
| TC-AUD-04 | Within one connection no sample is lost or repeated, no drift | Decoding the connection's files joined in order: one constant alignment lag from the first to the last marker; drift of content against time stamps abs(slope) < 1 ppm | any lag change inside a connection (a lost/inserted sample the documentation does not disclose); or abs(drift) > 10 ppm |
| TC-AUD-05 | Fidelity: SNR, level, frequency response (MEASURE) | Measured and reported per run. Expected roughly (AAC-LC 48 kbit/s, 8 kHz): overall SNR 15-35 dB, 1 kHz -20 dBFS level within +-1 dB, frequency error < 0.01 Hz (no resampling), the -60 dBFS tone attenuated or lost, response falling near 4 kHz | the stored sound is not recognisably the camera's sound: overall SNR < 10 dB, or 1 kHz -20 dBFS level error > 3 dB, or any frequency error > 0.1 % (a resampling or clock change the docs do not mention) |
| TC-AUD-06 | File boundaries: nothing lost or repeated between consecutive files | By packet time stamps and by content: next file's first sound sample = previous file's last + 1 (0 lost, 0 repeated). Decoding a single file on its own: its first ~1024 samples (128 ms) are degraded because the AAC decoder lacks the previous frame (measured and reported, not a fail) | any sample lost or repeated at a boundary (contradicts "files contiguous") |
| TC-AUD-07 | A camera outage: is the sound gap visible and recorded? | The sound the camera did not send is missing; the recording log has a gap (`recording_gaps`) whose duration matches the missing sound within 1 s; the next connection's files restart their own time line (no silent splice) | the missing sound is hidden (no ledger gap), or the ledger gap differs from the missing sound by more than 1 s, or sound from before the outage appears after it |
| TC-AUD-08 | Audio-to-video offset (MEASURE) | Click time minus flash time of the same programme second, in the stored files (FFprobe time stamps): about 0 ms, constant within a connection. Reported against ITU-R BT.1359 detectability (+45 ms sound early / -125 ms sound late) | abs(offset) > 66.7 ms (one picture at 15 fps) at any second, or the offset changes by more than 1 AAC frame (128 ms) within a connection, without disclosure |
| TC-AUD-09 | A-law camera (MEASURE) | Same as 03-06 and 08 for A-law (one run, no outage) | same thresholds as above |
| TC-AUD-10 | G.711 delivered in MPEG-TS (the simulator's transport) | Per docs/branches/audio-recording.md table: the G.711 arrives as `bin_data`, nothing is stored as sound; Sentinel must not say sound was recorded (N-001 expected) | Sentinel says sound was recorded, or stores the data stream as if it were sound |
| TC-AUD-11 | Nothing vouches for the sound beyond file fixity | Replacing the sound of a copy of a sealed file (pictures untouched): `sentinel_verify.py frames` still says CONSISTENT, content SHA-256 unchanged, file SHA-256 changes; the self-test has no sound check. These are recorded as facts. A place that tells a reader the sound is verified, original or unchanged from the camera is a finding | (finding, not a pass/fail on code) |
| TC-AUD-12 | How the sound is labelled in exports and docs | Export manifest and summary say which videos have sound and that the picture check does not cover it. Whether they say the sound is a recorder-made AAC conversion of G.711 and that the camera's sound is not kept is checked and reported | the export or a doc presents the sound as the original or as verified |
| TC-AUD-13 | Sound in the review export video (MEASURE) | The joined review MP4 carries the stored AAC unchanged (`-c:a copy`): the same alignment, no lost or repeated samples at the joins, A/V offset as in the originals | samples lost/repeated at joins, or A/V offset differing from the originals by > 1 picture, without disclosure |

Runs: TC-AUD-03..08 and 13 are run 3 times (mu-law, about 60 s of recording, a 6 s outage, about 25 s more).
Load: other agents use this PC at the same time; CPU load is sampled before and after each run and reported.

## Addendum (2026-12-11, before the reported runs): the L16 16 kHz case becomes the primary case

New fact from the owner (relayed by the coordinator, verified by the owner against the firmware): the real
camera (SentinelCam 0.17.0, ESP32-P4, INMP441) sends sound by default as `a=rtpmap:97 L16/16000/1`: linear
16-bit big-endian PCM, 16 kHz, mono, RTP interleaved in RTSP over TCP. G.711 is only an option. So the deployed
configuration of 0.3.33 converts a lossless 16 kHz PCM stream to AAC.

Added: a 16 kHz reference (same 1-second frame layout in time; content cycle of 18 s with tones 100 Hz to
7.8 kHz, sweep 50-7900 Hz, 1 kHz at -3/-10/-20/-30/-40/-60 dBFS) and an RTSP test camera sending it as L16
(`validation/tests/audio/rtsp_l16_camera.py`, approach adapted from `src/sentinel/sim/rtsp_camera.py` on
branch `feature/native-audio`). The recorder connects with its production configuration for `rtsp://`
(no `input_format`, no `development_source`).

Disclosure: these L16 criteria were written AFTER one development trial run of the L16 path (used to debug the
camera and the analysis; its outputs were seen and are not reported). To avoid tuning, the L16 cases reuse the
pre-registered G.711 assertions and thresholds above UNCHANGED (TC-AUD-03 to 08, 11 to 13), with 16000 Hz in
place of 8000 Hz. One extra assertion:

| ID | Assertion | Expected | FAIL if |
|---|---|---|---|
| TC-AUD-L16-02 | FFmpeg's RTSP reader (both builds) delivers the camera's L16 sound exactly, before any conversion | stream-copy capture decodes to the reference bit for bit; A/V offset in that capture within +-1 ms | any sample differs (then the conversion is not the only change) |

---

# RESULTS (2026-12-12 UTC; everything above this line was committed before these runs)

## Environment

* Product code under test: commit dc33229 (0.3.33 validation candidate); validation scripts on top of it
  (`sentinel_commit` in `raw/environment.json` is the branch head that held the scripts).
* Windows 11 (10.0.26300), Python 3.14.3, 20 logical CPUs. Other agents were using the PC at the same time; CPU
  load sampled before/after each recording run: 0-40 % (per run in `summary.json`, `cpu_load_pct`).
* Recorder FFmpeg (under test; encodes the AAC): Sentinel's bundled LGPL build n9.0.2-48-gd4070a14ce,
  ffmpeg.exe SHA-256 `4acaa47f44cb0a153504561f47b6a1cbaabf9170113ced06e28f02a824b3f169`, ffprobe.exe
  `91dd7d83009a9f2245b72084b69988637869e4b02cc2b8e3377d75e27209a301`.
* Analysis FFmpeg (test cameras, all decoding): 9.0.1 full build (gyan.dev), ffmpeg.exe
  `57c56e369d5b4873b4d93fc1a1d833cb7cd8bc9325c14b05c34ce60b22842d8a`, ffprobe.exe
  `afe05347caaabe479b3c4eae71992b6ec1e11c57266a1d665deb0f9fe9847208`.
* Independent AAC decoder: VLC's FAAD2 plugin (libfaad_plugin.dll
  `97c075864dc401003d12a2bc9a291d1d8881198d9c232c0f5d7d43e63248f6f9`; vlc.exe
  `bfa5740f028a8f310ca01c779bbc5f2f1b435c41539c54de592f715bb0c10389`). Its use was confirmed in VLC's own log
  ("using audio decoder module faad") for every file. The brief expected FFmpeg to be the only practical AAC
  decoder; FAAD2 was available, so the AAC decoding step is cross-checked by a second implementation.
* Reference files (not in git; regenerate with `refgen.py`): `raw/reference.json`, `raw/reference16.json`
  hold their SHA-256 (e.g. `ref16_l16_be.raw` 16 kHz big-endian, `ref_mulaw.raw`
  `bdef0485b400c8b7a42ae375e7ac0a839466a3cc9c52343eb1cdfbf29c467026`).

## How to reproduce

From the repository root (Git Bash; `<prog>` = Sentinel's program folder, `<work>` = an empty scratch folder):

    PYTHONPATH="src;tests;tests/unit;tests/integration;validation/tests/audio" \
      python validation/tests/audio/run_tc_aud.py --work <work> --out validation/results/audio/raw \
      --recorder-ffmpeg-dir <prog>/ffmpeg
    # (the reported results were produced in parts with --only tc01,l16 / mulaw,tamper,alaw,ts,control / ts2)
    cd validation/tests/audio
    python labels.py <work> ../../results/audio      # TC-AUD-14
    python summarize.py ../../results/audio          # summary.json, tones.csv, sweep_response.csv, connections.csv

Each recording run: the real `RecorderService` (tests/integration/harness.py), 4-second files, sound on; about
60 s, then a 6 s camera outage (all connections dropped, new ones refused), then about 30 s more, then a
graceful stop; then a review export (IntegrityWorker + ReviewExporter, as tests/integration/test_audio_recording.py).
The L16 runs use the recorder's production configuration for `rtsp://` (no `input_format`, no
`development_source`), RTP over TCP.

## Verdicts

| ID | Case | Verdict | Key measured values |
|---|---|---|---|
| TC-AUD-01 | G.711 reference implementation | PASS | 18/18 known-value and round-trip checks; FFmpeg (both builds) decodes the 3.2 M reference codes of each law to exactly the reference PCM (0 differing samples) |
| TC-AUD-L16-02 | FFmpeg's RTSP reader delivers L16 exactly | PASS | both builds read `L16/16000/1` as `pcm_s16be`, 16000 Hz, mono; 320 000 samples stream-copied = reference bit for bit; no time-stamp discontinuity; A/V offset -0.05 to +0.06 ms |
| TC-AUD-02 | the test cameras send exactly the reference | PASS | G.711/NUT: 0 differing bytes on all 7 connections, source A/V offset 0.000 ms; L16/RTSP: sound sliced from the reference, sent contiguously (camera log) and confirmed on the wire by L16-02 |
| TC-AUD-03 | sound recorded and labelled as converted | PASS (with observation O-2) | every sealed FINALIZED file: H.264 + AAC; L16: AAC **16000 Hz**, 1 ch; G.711: AAC 8000 Hz, 1 ch. Status "Recorded (AAC, 16000 Hz, 1 channel; converted by the recorder)"; one `audio_recorded` event per recording ("converted to AAC by the recorder") |
| TC-AUD-04 | no lost/repeated samples, no drift within a connection | PASS | 0 alignment changes in all 13 connections (L16 6, mu-law 6, A-law 1); drift of content vs. time stamps -1.18 to +0.18 ppm (L16), 0.00 ppm (G.711); residual <= 0.97 samples |
| TC-AUD-05 | fidelity (measured) | PASS (measured; no exactness claimed) | see "Fidelity" below. L16: steady SNR 49.6-51.6 dB; G.711 mu-law 37.4-40.2 dB; A-law 35.9 dB. Level error of every tone <= 0.023 dB; frequency error <= 0.002 Hz |
| TC-AUD-06 | file boundaries | PASS | content: 0 samples lost, 0 repeated at all 132 boundaries measured by content (5 more, next to short or unreadable end files, not measurable by content; their time stamps are contiguous); time stamps: 0 (largest 0.54 sample = 34 us at 16 kHz, MPEG-TS 90 kHz rounding). A file decoded on its own: its first 64 ms (16 kHz) / 128 ms (8 kHz) decode at 1.9-5.4 dB SNR |
| TC-AUD-07 | camera outage | PASS | missing sound = exactly what the camera did not send (L16 6.86/6.86/7.58 s; mu-law 7.35/7.29/7.35 s); nothing sent was lost at the reconnection; ledger gap 0.05-0.11 s SHORTER than the missing sound; new connection = new files with their own time line, no splice |
| TC-AUD-08 | A/V offset in the stored files | PASS | L16 -0.056 to +0.056 ms; G.711 0.000 ms (574 programme seconds measured); sound starts one AAC frame (64 ms at 16 kHz, 128 ms at 8 kHz) before the first picture, and that frame is the encoder's priming (near-silence) |
| TC-AUD-09 | A-law camera | PASS | as mu-law; SNR 35.3 dB (whole) / 35.9 dB (steady); 0 lost samples; A/V 0.000 ms |
| TC-AUD-10 | G.711 delivered in MPEG-TS | NOT RUN (inconclusive; test-fixture limitation) | with this test camera no file was recorded at all for 30 s and 90 s, and equally with sound switched OFF (control), and plain FFmpeg reading the same stream produced nothing in 60 s: FFmpeg's input probing stalls on the `bin_data` stream. Not attributable to Sentinel's sound option; the case says nothing about Sentinel |
| TC-AUD-11 | nothing vouches for the sound beyond file fixity | Confirmed as expected (findings F-1, F-2) | copy of a sealed file with its sound replaced by a 440 Hz tone, or removed: `sentinel_verify.py frames` CONSISTENT (exit 0), content SHA-256 equal to the ledger's, file SHA-256 different. Same for L16 and mu-law. Self-test: no sound check |
| TC-AUD-12 | labelling in exports and docs | PARTIAL (findings F-3 to F-6) | the export says the picture check does not cover the sound (good); nowhere in the export, the manifest or the recording log is it said that the sound was converted by the recorder FROM the camera's L16/G.711, or that the camera's own sound was not kept |
| TC-AUD-13 | sound in the review export MP4 | PASS by the pre-registered criterion, with finding F-7 | stored AAC copied unchanged; 0 samples lost or repeated at joins; but the MP4's time stamps get 24-64 ms gaps at some joins (audio and video), A/V offset down to -64 ms (sound early) around them |
| TC-AUD-14 | (added after the runs, see note) start times of files after the first | FINDING F-8 | with sound on, every file after the first in a connection is labelled one AAC frame (about +64 ms at 16 kHz, +128 ms at 8 kHz) later than its first picture, relative to the first file; control without sound: no step |
| TC-AUD-15 | (added after the runs) last file at a graceful stop | OBSERVATION O-1 | 1 of 7 reported graceful stops with sound (and 1 in the unreported L16 development trial) left a final 1.7 kB file with only sound packets, sealed CORRUPT ("no_video_stream"), with a `segment_corrupt` event and a 0.12 s `within_segment` gap in the log |

TC-AUD-14 and -15 were not pre-registered: they were noticed in the data. They are reported as findings and
observations, not as pass/fail.

## Fidelity (TC-AUD-05), primary case L16 16 kHz, 3 runs

Stored format: AAC-LC (FFmpeg native encoder), **16000 Hz, mono**; requested `-b:a 96k`; measured from packet
sizes per 4-second file: **48.5-60.5 kbit/s, mean 55.0 kbit/s** (all 3 runs). For G.711 (8 kHz) the measured
rate is 29.7-34.5 kbit/s, mean 32-33 kbit/s; the documentation says "48 kbit/s at 8 kHz" (that is the encoder's
per-frame ceiling, 6144 bits per 1024 samples, not what it produces).

| Measure (L16, all three runs identical to +-0.1 dB) | Stored AAC vs. camera PCM |
|---|---|
| SNR, steady state (connection without its first and last 8 AAC frames) | 51.6 / 51.6 / 51.6 dB (first connection); 51.1 / 51.1 / 49.6 dB (second) |
| SNR, whole connection, ended by the outage | 44.4 / 44.4 / 44.4 dB |
| SNR, whole connection, ended by a graceful stop | 27.0 / 27.6 / 27.4 dB (dominated by the last AAC frame, see edges) |
| First 64-192 ms after every (re)connection | 21.7 dB and 19.5 dB per 64 ms frame, then 54-61 dB |
| Last 64 ms before a graceful stop | 3.0-4.4 dB (that frame is essentially wrong); 0-256 samples sent were not stored |
| Tones 100 Hz-7.8 kHz at -20 dBFS: level error | -0.008 to +0.006 dB |
| Tones: frequency error | <= 0.0016 Hz (no resampling, no clock change) |
| Tones: SINAD (stored / camera PCM) | 53.8-58.0 dB / 78.6-88 dB at -20 dBFS; 68.0 / 96.1 dB at -3 dBFS; 37.9 / 38.0 dB at -60 dBFS |
| Level linearity, 1 kHz -3 to -60 dBFS | error <= 0.012 dB |
| Sweep 81 Hz-4.86 kHz (200-sample windows) | -0.02 to 0.00 dB (the sweep windows reach 4.86 kHz; 5-7.8 kHz covered by the tones above) |
| Silence | stored as digital zero (peak 0) |
| FFmpeg decoder vs. FAAD2 decoder, same files | agree to 60.3-64.6 dB; FAAD2's SNR vs. reference within 1 dB of FFmpeg's; 0 alignment changes |

G.711 mu-law (3 runs): steady SNR 37.4 / 40.2 dB; tones' SINAD 37-39 dB vs. the G.711 reference's own 38-39 dB
(i.e. the AAC adds little to mu-law's quantisation noise at -20 dBFS); level error <= 0.023 dB; sweep 76 Hz-
3.9 kHz within 0.18 dB; first 128-384 ms after a (re)connection 22-24 dB per frame. A-law (1 run): SNR 35.3/35.9 dB.
Per-tone CSV: `tones.csv`; sweep: `sweep_response.csv`; per connection: `connections.csv`.

## Findings

* **F-1 (TC-AUD-11) The picture hashes, the content SHA-256 and `sentinel_verify.py frames` do not cover the
  sound.** Reproduced: replacing or removing the sound of a sealed file leaves the verifier at CONSISTENT and the
  content SHA-256 unchanged. Only the file's own SHA-256 (seal, archive read-back, SHA256SUMS) covers the AAC
  bytes as stored: fixity of the stored derivative, not fidelity to the camera. CL-11 and the export summary
  disclose this; docs/04 ("MP4 content hash must equal the original's content hash (decoded-frame SHA-256)"),
  docs/13 (the verifier) and the manifest's content-check text ("every frame of this MP4 ... equals ...") do
  not say that sound is excluded, and in a file with sound "frame" can be read as including the AAC frames.
* **F-2 The self-test has no sound check** (`selftest.py`, `selftest_run.py`: no mention of audio/sound/AAC).
  Nothing at start-up tests the G.711/L16 decode or the AAC encode on known data (STD-SWGDE-A-03 is met only by
  tests like these, at lab level).
* **F-3 The recording log never records what the sound was converted FROM.** `audio_recorded` and
  `validation_detail.audio` hold only the stored stream (`aac`, rate, channels). The camera's format (L16 16 kHz
  or G.711) is asked only in the connection test and the guard's camera check, and not written to the log.
  STD-SWGDE-A-01 asks for transcoding to be disclosed; the record does not say from what.
* **F-4 The export does not say the sound is a conversion.** Manifest: `"audio": {"included": true,
  "in_originals": ["aac"], "made_by": "copied unchanged (-c:a copy)"}`, and the derivative's `made_by`
  "... stream copy (-c copy) ...; no re-encoding". Summary: "2 of 2 videos have the sound that was recorded with
  them". All true for the export step, but a reader of the export alone is not told that the AAC in the
  "originals" was made by Sentinel from the camera's lossless 16 kHz PCM (or G.711) and that the camera's sound
  was not kept (STD-SWGDE-A-02). The summary's "does not cover the sound" sentence is present and correct.
* **F-5 Documentation is stale for the deployed camera.** docs/branches/audio-recording.md describes G.711 as
  what the camera is expected to send and "48 kbit/s at 8 kHz"; the deployed camera sends L16 16 kHz (converted to
  AAC 16 kHz at about 55 kbit/s measured). docs/11 G2 says "Sound is converted (G.711 to AAC)". docs/06 row 3
  "FFmpeg records; `-c copy`; no transcoding" is untrue whenever sound is on. The connection test's codec words
  (`recorder/audio.py CODEC_WORDS`) have no entry for `pcm_s16be`, so the Camera page would say "It sends sound:
  pcm_s16be, 16000 Hz, 1 channel" (read from the code, not run).
* **F-6 The conversion of a lossless source is the deployed configuration.** The camera's L16 is lossless and
  FFmpeg's RTSP reader delivers it bit for bit (TC-AUD-L16-02); all loss in the stored sound is introduced by
  Sentinel's AAC conversion. Measured cost: steady SNR about 51.6 dB instead of exact; about 20 dB in the first
  192 ms after every (re)connection; the last 64 ms before a stop wrong (3-4 dB) and up to 256 samples not
  stored. This is a measurement for the native-sound work, not a defect against CL-11.
* **F-7 (TC-AUD-13) Review-export MP4: time-stamp gaps at joins.** The files of a connection do not start and end
  sound and pictures together (sound overhangs by 0-64 ms because files are cut at key pictures). FFmpeg's
  concat demuxer (used by the export) lays the files end to end and leaves gaps in BOTH streams at some joins:
  sound gaps of 32/64 ms and picture steps of 98.7/130.7 ms in every G.711 export; L16: 2 gaps in run 1,
  9 gaps of 24/56 ms in run 2, none in run 3. No sample is lost (content continuous), but the MP4's time line
  runs longer than the recording (about 0.2-0.6 % with these 4-second files; with the default one-hour files
  one gap per hour) and around a join the sound is up to 64 ms EARLY relative to the picture (beyond the
  ITU-R BT.1359 detectability threshold of 45 ms for sound early, within the pre-registered 66.7 ms). Not
  disclosed. Reproduce: any export with sound; `ffprobe -select_streams a:0 -show_entries frame=pts,nb_samples`.
* **F-8 (TC-AUD-14) With sound on, file start times after the first file of a connection are one AAC frame
  late.** Recording-log `start_utc` minus the camera's own time of the file's first picture, L16 RTSP runs:
  first file of each connection +14.5 to +23.7 ms; every later file +69.6 to +113.9 ms. Control (same camera,
  sound off, `raw/run_l16_control_noaudio.json`): +11.2 to +39.2 ms for all files, no step. G.711 runs show the
  same step of about +128 ms (their absolute values are not meaningful: the NUT test camera's FFmpeg sends its
  first 0.5 s in a burst). Mechanism observed: the first file's `duration_s` includes the AAC priming frame that
  precedes the first picture (4.064 s for 4.000 s of pictures), and each later file starts where the previous
  ended. docs/branches/audio-recording.md says "times in the recording log are those of the pictures". Size:
  one AAC frame (64/128 ms), constant, does not accumulate. Data: `time_labels.json`.
* **O-1 (TC-AUD-15)** A graceful stop with sound on can leave a final sound-only file (1692 bytes) that is sealed
  CORRUPT ("no_video_stream"; FFprobe misreads it as `mp2`), raises a `segment_corrupt` event and adds a 0.12 s
  `within_segment` gap. Seen once in the 7 reported graceful stops with sound (mu-law run 3) and once in the
  unreported L16 trial; not in the one control stop without sound (too few to call it sound-only).
* **O-2** During a reconnection the status passes through "Switched on; checking the recording..." with R-003;
  the `audio_recorded` event is written once per recorder start, not per run (by design).

## Limits of what this shows

* Loopback only, synthetic signals, simulated cameras. Not tested: the real SentinelCam, RTP over UDP, packet
  loss or jitter, RTCP behaviour of the real firmware, clock drift between a real camera's sound and picture
  clocks (both test cameras derive both from one PC clock, so drift of 0 is expected by construction),
  recordings longer than about 95 s, the default one-hour files, the Windows services, the built Sentinel.exe.
* The G.711 path is fed over NUT/TCP (a development transport); RTSP was exercised only with L16.
* "Exact" results through FFmpeg's pcm decoders (TC-AUD-01, L16-02) are consistency checks between two
  implementations of one specification. The AAC measurements depend on an AAC decoder; two independent ones
  (FFmpeg, FAAD2) agree to about 60 dB, so the AAC measurements are not an artefact of one decoder. Time stamps
  are FFprobe's reading of the files (consistency, not an independent clock); the A/V marker method is
  independent of FFmpeg (picture flash and audio click from the generators).
* Each run's analysis is deterministic, so the three runs mostly repeat the same values; they show the
  recorder's behaviour is repeatable under 0-40 % background load, not that it holds under every load.
* Nothing here is a validation, certification or compliance statement.

## Existing tests judged to be consistency checks

* `tests/integration/test_audio_recording.py` checks presence and labels only (codec name, rate, channels,
  status text, contiguity of video time labels); it never compares the sound with what was sent. It uses MP2 as
  a stand-in for G.711 because the simulator cannot carry G.711, and does not exercise L16 or RTSP.
* `tests/unit/test_audio.py` checks FFmpeg argument lists and wording: consistency of the code with itself.

## Artifacts

`raw/*.json` (per run: recording log rows, status log, camera log, per-file and per-connection measurements,
export manifest extracts, tamper results), `summary.json`, `connections.csv`, `tones.csv`, `sweep_response.csv`,
`time_labels.json`. Scripts: `validation/tests/audio/` (`g711.py`, `refgen.py`, `testcam.py`,
`rtsp_l16_camera.py`, `audlib.py`, `run_tc_aud.py`, `labels.py`, `summarize.py`).
