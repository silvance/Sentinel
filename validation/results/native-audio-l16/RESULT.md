# Native camera sound, L16 16 kHz: results

Branch `feature/native-audio`, merged with `validation/0.3.33` (0cb3d91) on 2026-12-12. Recorder FFmpeg: the
bundled n9.0.2-48 LGPL (`SENTINEL_TEST_TOOLS_DIR=<repo>/dist/Sentinel/ffmpeg`); test camera pictures: FFmpeg
9.0.1 on PATH. Windows 11, development PC, with other agents' work running at the same time.

Criteria: `ACCEPTANCE_CRITERIA.md`, committed (db65c20) before the runs below. Raw measurements per run:
`runs/<case>_r<n>.json`; pytest lines: `runs/pytest_r<n>.txt`.

## Ground-truth runs (3 per case)

A shakedown run of the three cases was made first, to check the test code itself; it passed and changed nothing
(its numbers are in line with those below and are not counted). Then three runs, all PASSED:

| Run | L16-1 clean | L16-2 outage | L16-3 kill |
|---|---|---|---|
| r1 | PASS | PASS | PASS |
| r2 | PASS | PASS | PASS |
| r3 | PASS | PASS | PASS |

### L16-1: clean run and file boundaries

| | r1 | r2 | r3 |
|---|---|---|---|
| files (4 s each) | 5 | 5 | 5 |
| stored sound bytes = bytes sent, from the first packet on | 546,560 = 854 packets: equal | 545,920 = 853: equal | 546,560 = 854: equal |
| start loss (packets before the first stored one) | 0 | 0 | 0 |
| stop loss (packets in flight at the normal stop) | 3 (60 ms) | 1 (20 ms) | 1 (20 ms) |
| file boundaries: bytes lost / repeated; time stamp step | 0 / 0; 20 ms at all 4 | 0 / 0; 20 ms at all 4 | 0 / 0; 20 ms at all 4 |
| worst block time stamp against the camera's time | 0 ms | 0 ms | 0 ms |
| codec, `payload_sha256`, file SHA-256, read-only, log | `A_PCM/INT/BIG` 16 bit 16000 Hz mono; all equal; INTACT, 10 files checked | same | same |
| AAC copy: offset / correlation / SNR (information) | 1024 samples (64 ms) / 1.000 / 48.0 dB | 64 ms / 1.000 / 48.5 dB | 64 ms / 1.000 / 47.6 dB |

### L16-2: a 2 s pause, then the camera off for 4 s and on

| | r1 | r2 | r3 |
|---|---|---|---|
| run 1 and run 2: stored = sent, from the first packet | yes (631 of 631; 645 of 646) | yes (543 of 543; 636 of 638) | yes (543 of 543; 691 of 692) |
| pause: samples the camera skipped / samples marked missing in the files | 32,000 / 32,000 (inside a file) | 32,000 / 32,000 (between two files) | 32,000 / 32,000 (between two files) |
| pause event in the log | 1 | 1 | 1 |
| off/on: run 2 starts after run 1 ends, after the camera went off (nothing repeated or reordered) | yes | yes | yes |
| sound actually missing between the runs / UTC difference of the files | 4.440 s / 4.442 s | 4.420 s / 4.417 s | 4.360 s / 4.387 s |
| `recording_gaps` row covering it | `between_runs`, `source_ended` | same | same |
| log | INTACT, 15 files | INTACT | INTACT |

### L16-3: FFmpeg killed about 1.3 s into a file

| | r1 | r2 | r3 |
|---|---|---|---|
| everything written reads back byte for byte as sent (cut file included) | yes (332 packets) | yes (336) | yes (331) |
| cut file | INTERRUPTED, 132 blocks | INTERRUPTED, 136 | INTERRUPTED, 131 |
| earlier files | FINALIZED | FINALIZED | FINALIZED |
| **loss at the kill** (stored sound ends before the kill) | **46.3 ms** | **61.4 ms** | **60.3 ms** |
| next run starts after the cut | yes | yes | yes |
| run end reason | `ffmpeg_error` (Windows exit status 1) | same | same |

The cut file needs no repair: each 20 ms block is its own Matroska cluster written through at once, so the file
ends on a whole block (`container_cut_off` false in all three) and reads back with Sentinel's reader.

## What is byte-exact, and what is not

* **Byte-exact:** every stored sound byte, in every run of every case: what the camera sent, in order, none
  changed, none repeated, none lost inside a connection, at every file boundary.
* **Not stored, measured:** the packets in flight when recording stops: 20 to 60 ms at a normal stop, 46 to 61 ms
  at a kill of FFmpeg; and, of course, everything the camera sends while no recording runs (between the runs of
  an outage: 4.36 to 4.44 s for a 4.0 s switch-off, the rest being the reconnection).
* **Not crash-safe beyond that:** nothing found. A power cut was not tested (only a kill of FFmpeg; the
  recorder's startup recovery seals files left unsealed: unit-tested).
* **Derived, not exact (by design):** the AAC copy in the video files: correlation 1.000, SNR 47.6 to 48.5 dB,
  1024 samples (64 ms) of encoder priming at the start.

## Also checked

The three reported runs were made on the L16 code before the `[camera] native_audio` setting was added (its
default leaves the recording unchanged). On the final code (commit 1ba9ecd, the recording path as committed) the
whole file `test_native_audio_l16.py` was run once more with the G.711 and AAC sound tests: all passed (below).

* **No processing on the native output** (unit, `test_the_native_output_changes_nothing_in_the_sound`): its
  arguments are `-map 0:a:0? -c:a copy` and the segment/Matroska options only; no `-af`, `-filter*`, `-ar`,
  `-ac`, `-sample_fmt`, channel layout, bitrate or codec option, nothing global before the outputs; checked for
  both sound formats and both cut modes. PASS.
* **FFmpeg keeps L16 byte for byte** with the recorder's Matroska options (unit,
  `test_ffmpeg_keeps_l16_byte_for_byte_with_the_recorders_options`, bundled FFmpeg): `A_PCM/INT/BIG`, 16 bit,
  16000 Hz, mono; the bytes read back equal the input. PASS. FFmpeg writes `A_PCM/INT/BIG` for this, not `LIT`.
* **`[camera] native_audio = false`** (integration, `test_l16_with_native_audio_off_is_the_aac_copy_only`): the
  command is the 0.3.33 one (`-c:v copy -c:a aac -b:a 96k`, no Matroska), no `.mka`, no `audio_files` rows, one
  camera connection only (no sound probe), `audio_native_off` in the log, log INTACT, AAC copy correlation 1.000.
  PASS. With it on, `audio_native_on` is logged once per start (asserted in L16-1 on the final code).
* **Self-test** (`Sentinel.exe self-test`): the test camera now sends L16 (16-bit big-endian, 16000 Hz, mono)
  generated by the program, as NUT over 127.0.0.1, and the self-test checks that the native files are
  `pcm_s16be` at 16000 Hz, sealed, hashed, read-only, byte for byte what was sent, and that a changed bit in one
  is reported. `tests/integration/test_self_test_command.py`: 2 passed (result PASS). It does not use RTSP: the
  RTP path is covered by the integration tests only.
* **Upgrade test** (`tests/upgrade/README.md`, 0.3.28 at ecc67cb, old source taken with `git archive`):
  `UPGRADE TEST: PASS (11 of 11)`. The simulated camera there sends no sound, so it does not exercise native sound.

### Tests run (as they came out)

* Unit, the modules touched and their importers (28 files incl. `test_native_audio.py`, `test_gui_app.py`,
  `test_selftest.py`, `test_independent_verifier.py`, `test_ledgerchain*`, `test_config_credentials.py`,
  retention, recorder and time tests): 657 passed, 1 skipped (BtbN archive not present).
* Unit, export/archive importers and the docs/12 conformance test (after the export change): 443 passed,
  1 skipped (symbolic links need a privilege).
* Unit right after the merge (before any change): 178 passed.
* Integration on the final code: `test_native_audio.py` (3), `test_native_audio_l16.py` (4),
  `test_audio_recording.py` (5), `test_av_test.py` (2): 14 passed. Then `test_audio_recording.py -k review_drive`
  with the new export test: 2 passed. `test_self_test_command.py`: 2 passed. No timing failures, no re-runs.

## Limits (not tested)

* **The real SentinelCam.** The test camera follows the owner's description of its stream (SDP, payload type 97,
  640-byte packets, big-endian, RTP time in samples). If the real camera's RTP time stamps do not count samples
  (a firmware fault), the gap check would report false holes or miss real ones; the stored bytes would still be
  exactly what it sent.
* Sound the camera loses before sending (its own buffers) shows only if its RTP time stamps skip.
* A power cut (only a kill of FFmpeg was tested), days of recording with sound, the Windows services.
* **Going back to 0.3.33 or older** after native sound files were recorded: those versions report the recording
  log ALTERED at the first format-2 entry (docs/12; measured with 0.3.32 before). With `native_audio = false` no
  format-2 entry is written.
* Storage: about 123 MB an hour on disk for L16 16 kHz mono (115 MB of sound plus 6.9 % of Matroska blocks).


## Recommendation

**Yes: native L16 can go into 0.3.34**, on these grounds:

* The stored sound is the camera's sound, byte for byte, in every one of the 9 ground-truth runs (and the
  shakedown and the final re-run): nothing changed, lost inside a connection, repeated or reordered, at file
  boundaries included. Gaps (a pause, the camera off and on) are visible in the files' time stamps sample-exact
  and in the log. A kill loses 46 to 61 ms and leaves a file that reads back exactly. Nothing in Sentinel
  processes the sound (unit-tested on the arguments).
* The video and its AAC copy are unchanged; the AAC copy is still made from the same sound (correlation 1.000).
* It can be switched off (`[camera] native_audio = false`), which gives exactly the 0.3.33 recording.

Conditions, because the test camera is a model of the SentinelCam and not the camera itself:
1. Before going live, record 10 minutes from the real SentinelCam with 0.3.34 and check: the `audio_files` rows say
   `pcm_s16be`, 16000 Hz, 1 channel, no warnings and no `audio_missing_*` events while the camera ran steadily;
   `Sentinel ledger verify --check-files` INTACT; the `.mka` plays in VLC.
2. Do not roll the laptop back to 0.3.33 or older once native sound has been recorded (the log would show
   ALTERED); if a rollback may be needed, deploy with `native_audio = false` first.
3. Plan storage for about 123 MB an hour more (about 3 GB a day).

