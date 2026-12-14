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

  The converted sound in the video files is a lossy copy made by the recorder. From 0.3.34, with
  `[camera] native_audio` on (the default with sound), the camera's own sound is kept as well: see "The camera's
  own sound kept unchanged" at the end. With it off, there is no copy of the camera's own sound.
* Settings › Camera › **Sound** group (0.3.35; before that the setting was under the camera's Advanced rows as
  "Sound format"): Advanced › **Sound in the video files** › *The camera's own AAC, copied* (`audio_format =
  "copy"`) for a camera that sends AAC. The group holds, in order: record sound; keep the camera's own sound
  (`native_audio`, administrators only, with a note saying why it is greyed out when sound is off); the sound in
  the video files. With any other format the check below reports that the recordings have no sound.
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

# The camera's own sound kept unchanged ("native sound", branch `feature/native-audio`, 2026-12-11)

On its own branch (merged with the 0.3.33 validation candidate on 2026-12-12). Until it is merged into the main
line, the main line keeps the design above (AAC only). Measured with the bundled FFmpeg 9.0.2 LGPL on the
development PC.

**The deployed camera** (SentinelCam firmware 0.17.0, ESP32-P4, INMP441 microphone) sends its sound by default as
uncompressed PCM: `a=rtpmap:97 L16/16000/1`, payload type 97, 16-bit big-endian samples (RFC 3551), 16000 Hz,
mono, RTP interleaved on the RTSP TCP connection. **The camera processes its sound itself** (filtering, rumble
reduction) before it sends it. That processing comes before Sentinel and is outside Sentinel's scope: Sentinel
stores what the camera sends, unchanged, and cannot undo or check what the camera did to it. Sentinel adds no
further processing: no resampling, no format conversion, no filtering, no change of level.

## What it does

With sound switched on (`[camera] include_audio = true`, still off by default) and `[camera] native_audio` on (the
default; see "The setting" below), the recorder's one FFmpeg process writes a **second output**: the camera's sound stream copied unchanged (`-map 0:a:0? -c:a copy`) into segmented
Matroska sound files, `aud_NNNNNN.mka`, in the run's folder beside the video files, with their own list
`audio.csv` (`recorder/ffmpeg_cmd.native_audio_args`). Whatever the camera sends is kept as sent: L16 (the
deployed camera), G.711 µ-law (PCMU), A-law (PCMA), AAC, MP2, and so on.

* **Nothing changes the sound.** The second output has only `-c:a copy`: no `-af`/filter, `-ar`, `-ac`,
  `-sample_fmt`, channel layout, bitrate or codec option, and nothing global before the outputs (unit test
  `test_the_native_output_changes_nothing_in_the_sound`). The Matroska options only make the writer write at once.

* **The video files do not change.** The `.ts` output and its options are exactly as before (unit test), AAC
  listening copy included, so the live view, the review MP4s and the operator's screens do not change.
* **Why Matroska.** MPEG-TS has no stream type for G.711 or plain PCM: FFmpeg writes G.711 as an unlabelled data
  stream that it does not read back as sound. MP4 refuses G.711. Matroska holds both unchanged, names the codec,
  keeps every packet's time stamp, and plays in VLC: G.711 as `A_MS/ACM` (WAVE format tag 7 or 6); L16 as
  `A_PCM/INT/BIG` with BitDepth 16, each block the big-endian samples of one RTP packet exactly as received
  (640 bytes = 320 samples = 20 ms from the SentinelCam). Checked 2026-12-12 with the bundled FFmpeg: 16-bit
  big-endian PCM copied into the recorder's segmented Matroska reads back byte for byte (unit test
  `test_ffmpeg_keeps_l16_byte_for_byte_with_the_recorders_options`); FFmpeg does not write `A_PCM/INT/LIT` for
  it. The reader also knows `A_PCM/INT/LIT` (8, 16, 24, 32 bit) for other cameras.
* **Written live.** `-segment_format_options flush_packets=1:cluster_time_limit=0`: every block of sound is its
  own Matroska cluster and goes to the operating system at once. Measured by killing FFmpeg at random moments
  while it recorded the RTSP test camera (20 ms G.711 packets), 5 times per setting: with FFmpeg's default
  clusters the file ended 0.24 to 2.43 s before the kill (and once a file held no sound at all); with 200 ms
  clusters 0.06 to 0.21 s; with `cluster_time_limit=0` 0.044 to 0.063 s. In every case what was written read
  back byte for byte. The price is about 44 bytes per block (about 2 kB a second beside 8 kB a second of G.711).
  For L16 the same, measured: the files of a clean run were 6.9 % larger than the sound in them (583,861 bytes
  for 545,920 bytes of sound).
* **Storage.** L16 at 16 kHz, mono is 32,000 bytes a second: about 115 MB an hour of sound, about 123 MB an hour
  on disk with the Matroska blocks, 2.8 GB a day. G.711 is 8,000 bytes a second (about 29 MB an hour). The
  recorder's measured recording rate, and so the "time left" in Status and the archive drive's capacity warning,
  count the sound files from when they are sealed.
* **Where the files are cut.** FFmpeg's segment muxer cannot cut two outputs at the same moment: it cuts a video
  file at the first key picture after the cut time and a sound file at the first sound packet after it. So the
  sound files are cut on the same clock (`-segment_time`, `-segment_atclocktime`) but on their own boundaries
  (measured with the RTSP test camera, 10 s files, one key picture a second: sound files cut at 10.00 and 20.00 s,
  video files at 12.07 and 22.07 s of the same timeline). Their own list gives their times on the run's timeline.
  Consecutive sound files continue exactly: the next file's first time stamp is the previous file's end
  (measured on every boundary; checked at sealing, `after_previous_file_s`).
* **Which video file a sound file goes with** (`audio_files.segment_id`): the video file of the same run and
  number, else the run's last one before it. Usually one each; a sound file cut just before the run ended, or
  after a leap of the time stamps, can make two go with one video file. They are archived, removed and exported
  with that video file.
  A closed sound file is sealed once the video file of its number, or a later one, is in the recording log
  (0.3.38, validation observation O-2). FFmpeg writes the sound output at once and the video output a moment
  later, so a sound file could be listed as closed before the video file of its number existed; sealed then, it
  was tied to the video file before, the video file of its number had no sound file, and the export said for
  that video file that the camera's own sound was not kept. It was seen only with 2-second files in the tests
  (the two events are then 0.4 s apart; with files of a minute or more they are nearly a whole file apart). If
  the video file does not come, the wait ends when the next sound file has closed too, and a run's end seals
  all that are left. Not removed by that: a run that ends after a video file has begun and before the sound
  file of the same number has (sound that arrives later than the pictures at the moment the run ends) leaves
  that last video file without a sound file of its own; its sound is in the sound file that goes with the
  video file before it. For such a video file the export now names the run's sound files that cover its time,
  with their SHA-256 and their place on the drive if they are part of the export, instead of saying the
  camera's own sound was not kept (`camera_sound_in`; docs/04, "A recording file without a sound file of its
  own"). An export of that video file alone still does not carry the sound file: it is exported with the video
  file it goes with, and the manifest says that it is not part of the export.
* **A camera that sends no sound.** FFmpeg refuses to start an output with nothing in it, which would stop the
  video too. So before the first run with sound the recorder asks the camera once (one short FFprobe connection)
  whether it sends a sound stream, and leaves the second output out if it does not. If FFmpeg still cannot start
  that output (the camera stopped sending sound, or sends a form Matroska cannot hold), the run is repeated at
  once without it (`audio_native_unavailable` in the log). It comes back as soon as a recording is read back with
  sound in it. N-001 and N-002 work as before.

## Sealed like the video

When FFmpeg has finished with a sound file (listed, or the run ended), the finaliser (`AudioJob`,
`recorder/native_audio.py`):

1. reads it back with Sentinel's own Matroska reader (`media/mka.py`, written from the Matroska and EBML
   specifications, not from FFmpeg): codec, sample rate, channels, number of blocks and sound bytes, the time
   stamps of the first and last block, and for G.711 and PCM (whose bytes are samples) every place inside the
   file where the time stamps say sound is missing or doubled (`holes`; an event `audio_missing_in_file`), and
   sound missing between it and the run's previous sound file (`audio_missing_between_files`). These checks
   count samples (2026-12-12): each block holds its bytes divided by the bytes per sample frame (2 for L16 mono),
   so the next block should start that many samples later; a step of more than 2 ms is reported, in seconds and
   in samples (`samples`, `missing_samples`, `overlap_samples`, `after_previous_file_samples`). A block that is
   not a whole number of samples is reported (`audio_partial_sample`);
2. fsyncs it, hashes it (SHA-256 of the file, and SHA-256 of the sound bytes alone, `payload_sha256`, so a copy in
   another container can be compared; for L16 that is the SHA-256 of the raw big-endian samples as received),
   makes it read-only;
3. records it in one transaction: a row of the table `audio_files`, its chain entry, its events. State FINALIZED
   (listed), INTERRUPTED (cut off by a stop, kill, crash or power cut) or CORRUPT (cannot be read; kept).

A sound file left unsealed by a crash or power cut is sealed by startup recovery. The recording log check with
`--check-files` re-hashes the sound files too.

**Recording log: chain format 2.** Protecting the sound files' identity needed a new covered table, which is a
new chain format (docs/12 section 3.1). Only entries for `audio_files` are format 2 (`"v":2`); every other entry
stays format 1, so a log in which no native sound was recorded is exactly as before and older software still
checks it. Older software reports a log with format-2 entries ALTERED (measured with 0.3.32: `entry_unreadable` at
the first one), never INTACT. The independent verifier `tools/sentinel_verify.py` reads format 2 from its version 2.

**Archive drives**: `Sentinel/<camera>/Sound/<YYYY-MM-DD>/<HHMMSS>Z_<HHMMSS>Z_<aud8>.mka`, copied, read back
bypassing the cache, made read-only, recorded (`archive_copies.kind = 'audio'`) and listed in the index
(`archive_index.json/.csv`, with the sound file's own times and codec and the video file it goes with),
`SHA256SUMS.txt` and `verified_journal.csv`. **Retention** removes a sound file only together with its video file
and only once the sound file is itself archived the required number of times (`audio_not_archived` otherwise).
**Review exports** copy each sound file of an exported recording unchanged beside it in `Originals/` (its own
name, `aud_NNNNNN.mka`), listed in `SHA256SUMS.txt` and the manifest (`files[]` kind `audio`,
`originals[].native_sound_files`). Each MP4's `audio` entry says its sound is the recorder's AAC copy (`derived`,
`note`) and names the native sound files of its sources.

## Fidelity, measured against ground truth

`tests/integration/test_native_audio_recording.py`, with `sentinel.sim.rtsp_camera.RtspG711Camera`: RTSP with RTP over the
RTSP connection, H.264 pictures and G.711 sound whose every byte was generated in Python (`sentinel.sim.g711`, the
µ-law and A-law encoders written from G.711: a sweep with a marker every second). The camera remembers every sound
packet it sent on each connection. The recorded sound files are read with Sentinel's own reader and their sound
bytes, end to end per run, compared with what was sent. Results (2026-12-11, bundled FFmpeg):

| Test | Result |
|---|---|
| µ-law, 4 s files, a 2 s pause inside the run, camera switched off for 3 s and on again | Every recorded byte is a byte sent, in order, none changed or repeated. Each run starts with the first packet sent on its connection. Run 1: 568 of 568 packets; run 2: 658 of 660 (the 2 not recorded were in flight at the stop). The pause shows as 2.0 s missing in the time stamps and in the log. Run 2 starts after run 1 in the camera's sound. |
| A-law, 3 files | Byte for byte; the start with the first packet; 1 packet (20 ms) in flight at the stop not recorded. |
| FFmpeg killed in the middle of a file | The cut-off file is sealed INTERRUPTED, reads back, and is byte for byte the sound sent up to 0.052 s before the kill. |
| The AAC copy in the video files, same ground truth | Starts 1024 samples (0.128 s) late (the AAC encoder's priming, not removed in MPEG-TS); signal-to-noise ratio against the G.711 the camera sent 34.5 dB (µ-law), 46.8 dB (A-law). Nothing in the AAC path was changed. |

**L16 as the deployed camera sends it** (2026-12-12; `tests/integration/test_native_audio_l16.py`, the same test
camera with `law="l16"`: SDP `a=rtpmap:97 L16/16000/1`, 640-byte packets, RTP time stamps in samples, RTCP sender
reports; sound from `sentinel.sim.pcm`). Criteria written before the runs, each case 3 times, all passed; details
in `validation/results/native-audio-l16/`:

| Test (3 runs each) | Result |
|---|---|
| Clean run, 4 s files, 5 files a run | The stored sound bytes, end to end, are exactly the bytes sent from the first packet on: 545,920 to 546,560 bytes a run, 0 differing. At every file boundary 0 bytes lost or repeated and the time stamps step exactly 20 ms. Every block's time stamp within 0 ms of the camera's time. 1 to 3 packets (20 to 60 ms) in flight at the stop not recorded. |
| A 2 s pause inside a run, then the camera off for 4 s and on | Each run byte for byte as sent. The pause: 32,000 samples missing in the time stamps (inside a file in one run, between two files in two runs), exactly the 32,000 the camera skipped; an event in the log. Off and on: the second run starts after the first in the camera's sound (nothing repeated or reordered); a `between_runs` gap in the log; the files' UTC times differ by the sound actually missing within 0.03 s. |
| FFmpeg killed in the middle of a file | The cut-off file is sealed INTERRUPTED and is byte for byte what was sent; it ends 46 to 61 ms before the kill. |
| The AAC copy in the video files, same ground truth | Made from the same sound (correlation 1.000); 1024 samples (64 ms at 16 kHz) late (the AAC encoder's priming); signal-to-noise ratio 47.6 to 48.5 dB. |

**The start and the stop, as measured:** recording starts with the first sound packet FFmpeg receives on the
connection (there is no lead-in for sound as there is for video, which waits for a key picture). At a graceful
stop, the packets still in flight (1 to 2, 20 to 40 ms) are not recorded; at a kill, up to about 0.065 s.

`Sentinel.exe self-test` now records its test picture with sound: L16 (16-bit big-endian, 16000 Hz, mono, as the
deployed camera sends; G.711 µ-law until 2026-12-12) generated by the program, sent as NUT over 127.0.0.1 (not
RTSP: the RTP path is covered by the integration tests). It checks that the sound files are sealed, hashed and read-only, that their bytes are exactly the
bytes sent, and that a changed byte in a sound file is reported (25 checks; PASS on the development PC).

## The setting: `[camera] native_audio` (2026-12-12)

On by default whenever sound is recorded. Off gives exactly the 0.3.33 recording: the AAC copy in the video files
only, no `.mka` files, no `audio_files` rows, and no extra connection to ask the camera about its sound
(integration test `test_l16_with_native_audio_off_is_the_aac_copy_only`). Use off only where the sound does not
matter or storage is short. A settings file without the key keeps it on; the window writes `native_audio = false`
only when it is switched off, so an older version still reads a file with the default.

* **In the window:** Settings › Camera, one check box under "Record the camera's sound with the video", for
  administrators only (an operator's window does not show it): "Keep the camera's own sound unchanged
  (recommended when sound matters; uses about 115 MB per hour for 16 kHz sound)". The figure is computed from the
  sound the recorder last found the camera sending (status file `recording.audio.camera`), else for L16 16 kHz.
* **In the recording log:** every start with sound on writes `audio_enabled` (now with `native_audio`) and
  `audio_native_on` or `audio_native_off`; changing the setting changes the settings file, so the next start also
  writes `config_changed`. `Sentinel check-config` says whether the camera's own sound is kept.
* **In a review export:** with the setting off there are no `.mka` files; each MP4's `audio.note` says the camera's
  own sound was not kept for those recordings (instead of pointing at `native_sound_files`, which is empty).

## Things to know

* The camera's own processing of its sound (filtering, rumble reduction on the SentinelCam) is part of what the
  camera sends. Sentinel keeps that exactly; it does not know or undo what the camera did.
* The sound files' UTC times (`start_utc`, `end_utc`) are derived from the run's time anchor and its current time
  correction, like the video's; they are for finding a file. Sound and pictures of one run share FFmpeg's
  timeline exactly, so to line them up use the files' own time stamps.
* A leap of the camera's time labels (docs/03 4.2.1) is taken out of the listed times of sound files as for video
  files. A sound file cut off by a crash in the middle of such a leap gives a length that includes the leap.
* FFmpeg's progress report (`out_time`), from which the run's time anchor is taken, is the latest time written to
  any output. The native copy has no encoder delay (the AAC copy lags by its 128 ms frames), so it can be ahead of
  the latest picture by up to one picture interval (0.067 s at 15 pictures a second): the anchor, and so every
  time of the run, can come out that much earlier. This is analysis from FFmpeg's reporting, not measured; it
  applies already to `audio_format = "copy"`.
* Recordings made before this change keep only the AAC copy.

## Tested, and not

* Unit: `tests/unit/test_native_audio.py` (G.711 reference codes, the L16 test signal, the Matroska reader (G.711 and
  `A_PCM/INT/BIG`/`LIT`), the sample counting, L16 sealing and `payload_sha256`, the FFmpeg command changing
  nothing in the sound, FFmpeg keeping L16 byte for byte, the setting and the storage rate; the Matroska reader on files built byte by byte
  including cut-off ones, sealing, recovery after a crash, the FFmpeg command, chain format 2 and what verification
  reports, the independent verifier agreeing, archive / index / SHA256SUMS / retention); the conformance test of
  docs/12; `tests/unit/test_gui_app.py` (the check box is for administrators only). Integration:
  `tests/integration/test_native_audio_recording.py`, `test_native_audio_l16.py`, `test_audio_recording.py` (MP2 through the
  simulator: kept as `.mka`, exported beside the originals), `test_self_test_command.py`; the upgrade test.
* **Not tried:** the real SentinelCam (the test camera follows the owner's description of its stream: SDP, payload
  type, packet size, byte order); packets of other sizes or with RTP sequence gaps on a real network; G.726 and other codecs from a real camera; days of recording with sound;
  the Windows services; the time anchor's sensitivity to the native output in `out_time`.


## Review of 0.3.34 and 0.3.35 (2026-12-12; fixed in 0.3.36)

* **The screen did not say whether the camera's own sound was kept.** Status › Sound showed the same green line
  either way, and a run that could not keep it left only one warning (`audio_native_unavailable`) in the log.
  Now the line ends "The camera's own sound is kept unchanged as well" or "… is NOT being kept", and alert
  **N-003** is shown while native sound is switched on, the camera sends sound, and the current recording does
  not keep it.
* **Known limit, unchanged:** once a recording run has started without the native output, the camera's own sound
  comes back only with the next run (a reconnection, or a recorder restart). N-003 is how that is noticed; the
  recorder does not end a working recording by itself to get it back.
* **A sealed sound file missing from the computer** was left out of a review drive without a word, and the drive
  then said the camera's own sound "was not kept". The export is now refused with E-006, as for a missing video
  file.
* **FFmpeg's "copy" line for the native output** could have been read as "the recorder did not convert the sound"
  if FFmpeg printed it before the line for the video files. Only the mapping into output #0 is read now.
* **Measured:** sealing a one-hour native sound file (16 kHz L16, 123 MB, 180,000 blocks) takes about 3 s and
  about 280 MB of memory for those seconds, once an hour.
* **Not changed, to know about:**
  * with sound and native sound on, the recorder asks the camera once, before its first recording after a
    start, whether it sends sound (one short extra connection, a few seconds);
  * a sound file of a run that has no video file at all is sealed and logged, but it is not archived, exported
    or removed, because those go by the video file.
