# Recording the camera's sound (0.3.20, 2026-11-18)

Requirement change, at short notice: the customer now wants sound. The camera (KNC-HMSS347-iP4) is to get a
microphone soldered on and new firmware; neither was available when this was written, so **nothing here has
been tried against the real camera's sound**.

**Update 0.3.34 (validation 2026-12-12, findings F-AUD-1, -3, -4, -5).** The deployed camera ("SentinelCam",
ESP32-P4 firmware) sends **uncompressed PCM**: RTP `L16/16000/1`, 16-bit big-endian, 16 kHz, mono (FFmpeg reads
it as `pcm_s16be`); G.711 at 8 kHz is an option of the firmware. The text below was written expecting G.711. In
0.3.34 the design is unchanged (the camera's sound is converted to AAC, because MPEG-TS cannot carry L16 either),
but the recording log now says what the sound was converted from, and the export says in words that the stored
AAC is a lossy copy made by the recorder and that the camera's own sound was not kept. Measured by the audio
validation (`validation/results/audio/REPORT.md`, TC-AUD-05): with the L16 camera the stored AAC is 16000 Hz,
mono, **48.5-60.5 kbit/s** (mean 55 kbit/s; `-b:a 96k` is asked for); steady-state signal-to-noise ratio against
the camera's PCM about 50-52 dB; with a G.711 camera 8000 Hz, about **32 kbit/s** (29.7-34.5). FFmpeg reads the
camera's L16 bit for bit (TC-AUD-L16-02): all loss in the stored sound comes from the conversion.

Sound stays **off by default**. Whether sound may be recorded is a collection-scope decision of the deployment
(docs/00 R5, docs/02 A7, docs/07 checklist); the window asks once when it is switched on, and every recorder
start with it on is an `audio_enabled` entry in the recording log.

## What the option does

Settings › Camera › **Record the camera's sound with the video** (`[camera] include_audio = true`).

* **The video is stored exactly as before**: copied, never re-encoded.
* **The sound is converted to AAC** by the recorder (`-c:v copy -c:a aac -b:a 96k`). The encoder uses less than
  96 kbit/s at these sample rates: measured 48.5-60.5 kbit/s at 16 kHz and about 32 kbit/s at 8 kHz (0.3.33
  validation; this note said "48 kbit/s at 8 kHz" before, which is the encoder's ceiling per frame, not what it
  produces). This is the default because of what cameras send:

  | Camera sends | Copied unchanged into the recording format (MPEG-TS) | Converted to AAC |
  |---|---|---|
  | L16 (uncompressed PCM), 16 kHz, mono: the deployed camera | cannot be carried as sound | AAC, 16000 Hz, 1 channel |
  | G.711 A-law, 8 kHz (measured, bundled FFmpeg 9.0.2 LGPL) | written as an unlabelled data stream; reads back as `bin_data`, **not as sound** | AAC, 8000 Hz, 1 channel |
  | AAC | AAC, as sent | AAC, re-encoded |
  | no sound | video only | video only (the option changes nothing) |

  The converted sound is the recorded sound: a lossy copy made by the recorder. **There is no copy of the
  camera's own sound** (the separate branch `feature/native-audio` adds one; it is not part of 0.3.34).
* Advanced › **Sound format** › *Keep the camera's own format* (`audio_format = "copy"`) for a camera that sends
  AAC. With any other format the check below reports that the recordings have no sound.
  The default is not written into the settings file, so 0.3.19 and earlier (which refuse a key they do not
  know) can still read it; `audio_format = "copy"` would have to be removed before going back to them.

## Sound never costs the video

A camera that announces a sound stream and then sends none keeps FFmpeg waiting for it: nothing at all is
written. `recorder/audio.AudioGuard`: when two recording attempts in a row that included sound got nothing
**while the camera itself answers** (one short FFprobe question after such an attempt), the next attempt is
made without sound. If that one records, sound was the cause: it stays off until the recorder is restarted,
with **N-002** on the screen and `audio_suspended` in the log. If it does not record either, the camera is the
problem and sound is tried again. An ordinary outage (camera not answering) is never blamed on the sound.
Cost when it happens: about two connection time-outs of video, once per recorder start.

## Knowing whether sound is really recorded

* **Test connection** (Camera page) now ends with "It sends sound: L16 (uncompressed 16-bit PCM), 16000 Hz,
  1 channel." (0.3.34; 0.3.33 printed FFmpeg's name `pcm_s16be`), "It sends sound: G.711 A-law, 8000 Hz,
  1 channel." or "It sends no sound." This is the quickest check after the microphone and firmware are in.
* **Status › Recording › Sound**: about ten seconds into every recording the recorder reads its own file back and
  says what is in it: "Recorded (AAC, 8000 Hz, 1 channel; converted by the recorder)", or "NOT recorded: the
  camera sends no sound" with alert **N-001** (video continues). The first time, and whenever it changes, it is
  also an entry in the recording log (`audio_recorded` / `audio_missing`).
* **What the sound was made from (0.3.34).** Every recording run with sound writes one `audio_source` entry in
  the recording log (an event, so it is covered by the hash chain; no table changed). It says what the camera
  sent, as the recorder's own FFmpeg read it from the stream (codec, sample rate, channels, bits per sample,
  bit rate), FFmpeg's own stream mapping (for example `pcm_s16be (native) -> aac (native)`), what was stored
  (codec, rate, channels, the bit rate asked for and FFprobe's estimate from the first file), whether the
  recorder converted it, and that the camera's own sound is not kept. Example message: "Sound of this recording
  run: the camera sent L16 (uncompressed 16-bit PCM), 16000 Hz, 1 channel, 16 bits per sample; the recorder
  converted it to AAC, 16000 Hz, 1 channel (lossy). The camera's own sound is not kept." For a camera that sends
  AAC with `audio_format = "copy"`: "... stored as sent (copied unchanged, not converted)".
  How it is read: for a run with sound the recorder's FFmpeg is started with `-loglevel level+info` instead of
  `warning`, so it describes the camera's streams at its start; those info lines are read for this entry and
  are not logged or kept in the run's end record (the warnings are kept as before). No second connection is made
  to the camera. Runs without sound are started exactly as before. A run that ends before the ten-second check
  still gets the entry when it ends.
* Every sealed recording made while the option is on notes its sound stream in `validation_detail.audio`.
* **Review drive**: videos are joined only from recordings with the same sound, so a video has sound throughout
  or not at all. The stored AAC goes into the MP4 unchanged. From 0.3.34 the summary, the manifest (per video,
  per original and overall: `sound`, `derivatives[].audio.sound_origin`, `originals[].sound`) and README_FIRST
  say that the sound is a lossy AAC copy made by the recorder from the camera's format (named), that the
  camera's own sound was not kept, and that the picture checks do not cover the sound; "copied unchanged" is said
  only of the step from the original .ts file to the MP4. The wording comes from one function,
  `recorder/audio.sound_statement`, which has a hook for a kept native sound file. Recordings made before 0.3.34
  have no `audio_source` entry: the export then says the log does not say what the camera sent.
* **The picture check against the originals is about the pictures only**: the content hash, the per-frame hash
  lists and the independent verifier never look at the sound. Only each file's own SHA-256 covers the stored AAC
  bytes (fixity of the recorder's copy, not fidelity to the camera).

## Things to know

* In the first file after a (re)connection the sound starts a little before the first picture (the video can
  only start on a key frame; 0.7 s with the simulator). A review video that begins there shows its first
  picture that much after its start; times in the recording log are those of the pictures.
* Motion detection, the live view and all time measurements use the video only.
* The export's sampled picture check assumed the first picture of a video is at time zero; with sound in the
  recordings it is not. `frame_hashes_span` now always keeps the file's timestamps (`-copyts`), which changes
  nothing for videos that start at zero.

## Tested, and not

* `tests/integration/test_audio_recording.py` (real recorder, simulated camera with a tone): converted to AAC
  with the video copied and files contiguous and sealed; kept as sent (AAC); option on with a silent camera
  (N-001, video unaffected); option off with a camera that sends sound (no sound stored); a review drive whose
  videos have the sound and pass the picture check.
* `tests/unit/test_audio.py`: the guard's decisions, the FFmpeg options for each case, settings, status and
  alerts, what is noted with a sealed recording, the connection test's wording, review-video options. Window
  tests: the question before switching on, the default not being written, the Status line.
* Full suite on the second development machine on 0.3.20 (added after the commit that made the change): 1593
  passed, 2 skipped, 1 failed. The failure, `test_recorder_faults.py::
  test_corrupted_stream_data_does_not_stop_recording` ("corruption injected into the stream left no trace"),
  had not failed before; alone it then passed 5 times out of 5 on 0.3.20 and 5 out of 5 on 0.3.19. The machine
  was in use during the run (a screen-capture stream, MediaMTX and an installed Sentinel recording it). It is
  the third full run that day with a different single one-off failure in a real-time test (field report
  2026-11-18), so it is put down to the machine, without proof. Run the full suite on the first development
  machine, idle, before the next keyed release.
* First run outside the simulator (2026-11-18, the installed 0.3.20 on the second development machine, a
  screen capture sent by OBS through MediaMTX as RTSP): "Sound is recorded with the video (AAC, 48000 Hz,
  2 channels; converted by the recorder)". The source was AAC, not G.711.
* 0.3.33 validation (`validation/results/audio/`): an RTSP test camera sending L16 16 kHz (3 runs) and a NUT
  test camera sending G.711 (4 runs), against a known reference: no sample lost or repeated within a connection
  or at file boundaries, audio-to-video offset under 0.1 ms in the stored files; see the report for the edges
  (the first 64-192 ms after a connection and the last 64 ms before a stop are degraded by the conversion).
  0.3.34 re-run with the new log entry and export wording: `validation/results/audio-0.3.34/`.
* **Not tried:** the real camera's sound (the validation used test cameras on loopback); G.711 over RTSP
  (the 0.3.33 validation fed G.711 over NUT; the simulator sends MPEG-TS, which cannot carry it, so the
  integration tests use MP2 for "not AAC"); a camera that announces sound and sends none (the guard is
  unit-tested only); sound over days (drift between the camera's sound and picture clocks); recording with the
  Windows services installed.
