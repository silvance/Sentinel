# Native camera sound, L16 16 kHz: acceptance criteria (written before the runs)

Status: PRE-REGISTERED. Written and committed before any of the ground-truth runs below, so the criteria cannot
have been tuned to the results. Results go in `RESULT.md` beside this file; these criteria are not changed
afterwards.

## What is claimed

Branch `feature/native-audio` (merged with `validation/0.3.33`): with sound switched on, the recorder's FFmpeg
also copies the camera's sound stream unchanged (`-map 0:a:0? -c:a copy`) into segmented Matroska files
`aud_NNNNNN.mka`, sealed like the video files. For the deployed camera (SentinelCam firmware 0.17.0,
`a=rtpmap:97 L16/16000/1`: 16-bit big-endian PCM, 16 kHz, mono, RTP interleaved on the RTSP TCP connection) the
claim is: the stored sound bytes ARE the camera's sound bytes, with no resampling, format conversion, filtering or
gain. The camera's own processing (filtering, rumble reduction) happens before Sentinel and is out of scope.

## Ground truth

* `sentinel.sim.pcm`: a 300-3000 Hz sweep (10 s, repeated), 16-bit big-endian, 16000 Hz, mono, with an 8-byte
  marker at the start of every second (no two seconds equal). Generated in Python, known byte for byte.
* `sentinel.sim.rtsp_camera.RtspCamera(law="l16")`: RTSP (RFC 2326) with RTP and RTCP interleaved on the TCP
  connection; SDP `a=rtpmap:97 L16/16000/1`; 20 ms packets (320 samples, 640 bytes); RTP time stamp in samples;
  RTCP sender reports every second; H.264 pictures beside the sound. It records, per connection, the byte offset
  of every sound packet it sent, in order. Its clock keeps running when it pauses or is switched off.
* Sentinel's stored sound is read with `sentinel.media.mka` (written from the Matroska specification, not from
  FFmpeg). The recorder runs with the bundled FFmpeg (`SENTINEL_TEST_TOOLS_DIR=<repo>/dist/Sentinel/ffmpeg`,
  n9.0.2-48 LGPL); the test camera's H.264 is made by the FFmpeg on PATH.
* Shared assumption, stated: the AAC listening copy is decoded by FFmpeg for the fidelity measurement (FFmpeg is
  on both sides of that step). The native PCM comparison uses no FFmpeg code.

## Criteria (each case run 3 times: `tests/integration/test_native_audio_l16.py`)

| ID | Case | Pass if (all of) | Measured and reported |
|---|---|---|---|
| L16-1 | Clean run, files of 4 s, at least 4 files, then a normal stop | (a) the concatenated stored sound bytes of the run equal the bytes the camera sent on that connection from its first packet on, byte for byte (0 differing, 0 extra), as whole 640-byte packets; (b) the first stored packet is the first packet sent (start loss 0); (c) at every file boundary 0 bytes lost and 0 repeated (by content) and the time stamp step is exactly 20 ms; (d) each block's Matroska time stamp is within 1 ms of the camera's time for its packet; (e) every file: codec `A_PCM/INT/BIG`, 16 bit, 16000 Hz, 1 channel, `payload_sha256` = SHA-256 of its stored sound bytes, file SHA-256 and size equal the log, read-only; the log verifies INTACT with every file checked; (f) the packets in flight at the stop are at most 25 (0.5 s) | stop loss in packets; AAC copy: offset, correlation and SNR against the ground truth |
| L16-1b | AAC listening copy | The AAC in the `.ts` files is made from the same sound: normalised correlation with the ground truth >= 0.9 at the best offset; the command still has `-c:v copy -c:a aac -b:a 96k` for the video files and `-map 0:a:0? -c:a copy` for the native files | offset (ms), correlation, SNR (dB): information only |
| L16-2 | Pause 2 s (connection open, nothing sent), later camera off 4 s and on | (a) as L16-1 (a), (b), (d), (e) for each run; (b) the pause is in the Matroska time stamps (inside a file or between two files): the samples the log marks missing equal the samples the camera skipped within 16 samples (1 ms), and an `audio_missing_in_file` or `audio_missing_between_files` event is logged; (c) off/on: the second run's first sound byte comes after the first run's last (nothing repeated or reordered) and after the moment the camera went off; (d) a `recording_gaps` row covers the time between the two runs; (e) the UTC times of the files around the outage differ by the sound actually missing within 1 s | missing sound (s), UTC difference, gap rows |
| L16-3 | FFmpeg killed about 1.3 s into a file | (a) everything written before the kill reads back byte for byte as what was sent (L16-1 (a), (b), (d), (e) on the first run, cut file included); (b) the cut file is sealed INTERRUPTED, the earlier ones FINALIZED; (c) the stored sound ends at most 300 ms before the kill; (d) the next run starts after the cut (nothing repeated) | loss in ms at the kill |

A FAIL in any run of any case is reported as a FAIL; no run is dropped. Integration tests are timing-sensitive under
load (other agents use this PC): a timing failure is run again alone and both results are reported.

## Also checked (not ground-truth runs)

* Unit: the native output's FFmpeg arguments are `-c:a copy` only, with no `-af`, `-filter*`, `-ar`, `-ac`,
  `-sample_fmt`, channel layout, bitrate or codec option, and nothing global before the first output
  (`tests/unit/test_native_audio.py::test_the_native_output_changes_nothing_in_the_sound`).
* Unit: the FFmpeg in use copies L16 into the recorder's segmented Matroska byte for byte
  (`test_ffmpeg_keeps_l16_byte_for_byte_with_the_recorders_options`).
* The existing G.711 native tests and the AAC sound tests still pass.
* The upgrade test (`tests/upgrade/README.md`, 0.3.28 at ecc67cb).
