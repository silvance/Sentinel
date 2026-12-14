# Reference stream: acceptance criteria (written before the runs with Sentinel)

Status: PRE-REGISTERED on 2026-12-14, before Sentinel's recorder was first pointed at the reference camera.
Results go in `RESULT.md` beside this file; these criteria are not changed afterwards. A criterion that turns
out to be wrong is kept, reported as failed, and replaced only by a new, dated criterion beside it.

What had been seen before this was written, and so cannot count as a blind prediction: one smoke test of the
reference camera with FFmpeg alone (not Sentinel), 640x480, about ten seconds, to see that the tools run. In it
every stored picture and sound byte equalled what was sent, and the first picture of the connection was stored
with the time of the second picture minus one tick (FFmpeg reported "Timestamps are unset in a packet" and
"Non-monotonic DTS"). REF-V4 below is kept strict all the same: if Sentinel's recordings show the same, REF-V4
fails and the effect is reported as a finding.

## What this is for

The plan toward a submission (`validation/14_PLAN_TO_SUBMISSION.md`, Phase 2) needs a known source beside the
live camera, because a live camera has no ground truth for what it sent. `validation/tests/reference/` is that
source: a reference camera that speaks RTSP as the SentinelCam firmware does, sends pictures and sound that are
known byte for byte beforehand, and logs what it sent to each connection; and a checker that compares a
recording with that, without using FFmpeg or Sentinel code.

## Ground truth

* Pictures: `make_reference.py` generates them in Python and encodes them once (H.264 Baseline, one slice per
  picture, no B pictures, key picture every 30, 1920x1080, 30 a second, about 5 to 6 Mbit/s). `truth.json`
  holds the SHA-256 of every coded picture and of every decoded picture, made before any recorder saw them.
  The reference camera puts a counter (an SEI NAL unit of 38 bytes) into every picture it sends, so each coded
  picture on the wire is unique.
* Sound: `refsignal.py`, the L16 signal Sentinel's own tests use (16-bit big-endian, 16000 Hz, mono; a marker
  at the start of every second), generated in Python at any position; 20 ms (640 bytes) per packet.
* What was sent: the reference camera's log (ranges of picture numbers and sound packets per connection, the
  faults it made, its clock).
* The comparison (`refcheck.py`) reads the recording log with sqlite3 (read-only), the video files with its own
  MPEG-TS reader and the sound files with its own Matroska reader.

## Criteria

For every run of the reference camera (clean, with faults, long):

| ID | Pass if |
|---|---|
| REF-V1 | Every stored picture has exactly the coded bytes that were sent for its number (0 different, 0 that are not pictures of the data set). The access unit delimiter the MPEG-TS writer adds is not part of the comparison. The one picture being written when a file was cut off by a fault is set aside and counted. |
| REF-V2 | Within each recording run, the stored pictures are exactly the pictures the reference camera sent on that run's connection between the first and the last stored one: none missing, none that was not sent, none twice, none out of order. |
| REF-V3 | Start loss 0: the first stored picture of a run is the first picture sent on its connection. At a normal stop, at most 0.5 s of pictures were sent after the last stored one. For a run ended by a fault of the reference camera the figure is reported, not judged. |
| REF-V4 | Each stored picture's time stamp is exactly (its number minus the number before it) x 3000 ticks of 90 kHz after the one before it, within a run. |
| REF-S1 | Every stored sound byte equals the reference sound at its place (0 different, 0 that cannot be placed), in whole 640-byte packets; the files say 16-bit big-endian PCM, 16000 Hz, 1 channel. |
| REF-S2 | Within each run, the stored sound packets are exactly the packets sent on that run's connection between the first and the last stored one: none missing, none that was not sent, none twice, none out of order. |
| REF-S3 | Start loss 0 and at most 0.5 s in flight at a normal stop, as REF-V3. |
| REF-S4 | Each sound block's time stamp is within 1 ms of the end of the block before it (Matroska time stamps are whole milliseconds), except at the places where the reference camera left sound out. |
| REF-F1 | Every file the recording log lists for these runs is in the recording folder. |
| REF-L1 | After the run, Sentinel's own check of the recording log reports it INTACT with every file checked (checked by the trial script, not by `refcheck.py`). |

Reported, not judged (no criterion was fixed for them before the first run, so none is invented afterwards):

* the time Sentinel states for the start of each file, against the reference computer's clock when the file's
  first picture or sound packet was due; sound against picture;
* for each fault the reference camera made (pictures frozen, sound left out, a stalled connection, connections
  closed, the camera off, a restart of the camera with its time stamps starting again): what the recording log
  holds near it (gaps, events), and how long after the fault ended the recording went on.

## What a pass does and does not show

A pass shows that Sentinel stores what this source sent, unchanged and complete, and where it does not, the
report says exactly which pictures or samples. It does not show anything about the real camera's sensor,
microphone, coder or firmware, and a run on one computer (reference camera and recorder together) does not
exercise a real network. Those are the real-camera campaign's subject; this source is its yardstick.
The reference camera's format follows the firmware's source code as read on 2026-12-14; `format_probe.py`
compares it with the camera's own RTSP server, and that comparison is reported separately.
