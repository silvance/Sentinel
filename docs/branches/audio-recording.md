# Recording the camera's sound (0.3.20, 2026-11-18)

Requirement change, at short notice: the customer now wants sound. The camera (KNC-HMSS347-iP4) is to get a
microphone soldered on and new firmware; neither was available when this was written, so **nothing here has
been tried against the real camera's sound**.

Sound stays **off by default**. Whether sound may be recorded is a collection-scope decision of the deployment
(docs/00 R5, docs/02 A7, docs/07 checklist); the window asks once when it is switched on, and every recorder
start with it on is an `audio_enabled` entry in the recording log.

## What the option does

Settings › Camera › **Record the camera's sound with the video** (`[camera] include_audio = true`).

* **The video is stored exactly as before**: copied, never re-encoded.
* **The sound is converted to AAC** by the recorder (`-c:v copy -c:a aac -b:a 96k`; FFmpeg lowers the bit rate
  where the sample rate allows less: 48 kbit/s at 8 kHz). This is the default because of what most cameras send:

  | Camera sends | Copied unchanged into the recording format (MPEG-TS) | Converted to AAC |
  |---|---|---|
  | G.711 A-law, 8 kHz (measured, bundled FFmpeg 9.0.2 LGPL) | written as an unlabelled data stream; reads back as `bin_data`, **not as sound** | AAC, 8000 Hz, 1 channel |
  | AAC | AAC, as sent | AAC, re-encoded |
  | no sound | video only | video only (the option changes nothing) |

  The converted sound is the recorded evidence item: there is no copy of the camera's original sound bytes.
  (On the branch `feature/native-audio` the camera's own sound is kept as well: see "The camera's own sound kept
  unchanged" at the end.)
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

* **Test connection** (Camera page) now ends with "It sends sound: G.711 A-law, 8000 Hz, 1 channel." or "It
  sends no sound." This is the quickest check after the microphone and firmware are in.
* **Status › Recording › Sound**: about ten seconds into every recording the recorder reads its own file back and
  says what is in it: "Recorded (AAC, 8000 Hz, 1 channel; converted by the recorder)", or "NOT recorded: the
  camera sends no sound" with alert **N-001** (video continues). The first time, and whenever it changes, it is
  also an entry in the recording log (`audio_recorded` / `audio_missing`).
* Every sealed recording made while the option is on notes its sound stream in `validation_detail.audio`.
* **Review drive**: videos are joined only from recordings with the same sound, so a video has sound throughout
  or not at all. The stored AAC goes in unchanged; the summary and manifest say which videos have sound. The
  picture check against the originals is about the video only.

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
* **Not tried:** the real camera's sound (format unknown until the firmware arrives); G.711 through the whole
  recorder (the simulator sends MPEG-TS, which cannot carry it: MP2 stood in for "not AAC"; G.711 itself was
  tried with FFmpeg directly, table above); a camera that announces sound and sends none (the guard is
  unit-tested only); sound over days (drift between the camera's sound and picture clocks); recording with the
  Windows services installed.

# The camera's own sound kept unchanged ("native sound", branch `feature/native-audio`, 2026-12-11)

Experimental, on its own branch. Until it is merged, the main line keeps the design above (AAC only). Measured
with the bundled FFmpeg 9.0.2 LGPL on the development PC.

## What it does

With sound switched on (`[camera] include_audio = true`, still off by default), the recorder's one FFmpeg process
writes a **second output**: the camera's sound stream copied unchanged (`-map 0:a:0? -c:a copy`) into segmented
Matroska sound files, `aud_NNNNNN.mka`, in the run's folder beside the video files, with their own list
`audio.csv` (`recorder/ffmpeg_cmd.native_audio_args`). Whatever the camera sends is kept as sent: G.711 µ-law
(PCMU), A-law (PCMA), AAC, MP2, and so on.

* **The video files do not change.** The `.ts` output and its options are exactly as before (unit test), AAC
  listening copy included, so the live view, the review MP4s and the operator's screens do not change.
* **Why Matroska.** MPEG-TS has no stream type for G.711: FFmpeg writes it as an unlabelled data stream that it
  does not read back as sound. MP4 refuses G.711. Matroska holds it unchanged (`A_MS/ACM`, WAVE format tag 7 or
  6), names the codec, keeps every packet's time stamp, and plays in VLC.
* **Written live.** `-segment_format_options flush_packets=1:cluster_time_limit=0`: every block of sound is its
  own Matroska cluster and goes to the operating system at once. Measured by killing FFmpeg at random moments
  while it recorded the RTSP test camera (20 ms G.711 packets), 5 times per setting: with FFmpeg's default
  clusters the file ended 0.24 to 2.43 s before the kill (and once a file held no sound at all); with 200 ms
  clusters 0.06 to 0.21 s; with `cluster_time_limit=0` 0.044 to 0.063 s. In every case what was written read
  back byte for byte. The price is about 44 bytes per block (about 2 kB a second beside 8 kB a second of G.711).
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
   stamps of the first and last block, and for G.711 every place inside the file where the time stamps say sound
   is missing or doubled (`holes`; an event `audio_missing_in_file`), and sound missing between it and the run's
   previous sound file (`audio_missing_between_files`);
2. fsyncs it, hashes it (SHA-256 of the file, and SHA-256 of the sound bytes alone, `payload_sha256`, so a copy in
   another container can be compared), makes it read-only;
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

`tests/integration/test_native_audio.py`, with `sentinel.sim.rtsp_camera.RtspG711Camera`: RTSP with RTP over the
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

**The start and the stop, as measured:** recording starts with the first sound packet FFmpeg receives on the
connection (there is no lead-in for sound as there is for video, which waits for a key picture). At a graceful
stop, the packets still in flight (1 to 2, 20 to 40 ms) are not recorded; at a kill, up to about 0.065 s.

`Sentinel.exe self-test` now records its test picture with sound: G.711 µ-law generated by the program, sent as NUT
over 127.0.0.1. It checks that the sound files are sealed, hashed and read-only, that their bytes are exactly the
bytes sent, and that a changed byte in a sound file is reported (25 checks; PASS on the development PC).

## Things to know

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

* Unit: `tests/unit/test_native_audio.py` (G.711 reference codes, the Matroska reader on files built byte by byte
  including cut-off ones, sealing, recovery after a crash, the FFmpeg command, chain format 2 and what verification
  reports, the independent verifier agreeing, archive / index / SHA256SUMS / retention); the conformance test of
  docs/12. Integration: `tests/integration/test_native_audio.py`, `test_audio_recording.py` (MP2 through the
  simulator: kept as `.mka`, exported beside the originals), `test_self_test_command.py`; the upgrade test.
* **Not tried:** the real camera's sound; G.726 and other codecs from a real camera; days of recording with sound;
  the Windows services; the time anchor's sensitivity to the native output in `out_time`.
