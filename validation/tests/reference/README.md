# The reference stream: a known source in the camera's format

A live camera has no ground truth for what it sent. For the real-camera campaign
(`validation/14_PLAN_TO_SUBMISSION.md`, Phase 2) a second device replays a reference stream over RTSP in the
SentinelCam's format; what Sentinel recorded from it is then compared with what was sent, byte for byte.

This folder is that device and the comparison. Everything here except `make_reference.py` and `trial_local.py`
needs only Python 3.9 or newer, no FFmpeg, no Sentinel, no other package.

| File | What it is |
|---|---|
| `make_reference.py` | Makes the data set once (needs FFmpeg with libx264): pictures generated in Python, coded in the camera's format, with the SHA-256 of every coded and every decoded picture in `truth.json` |
| `refsignal.py` | The reference sound (L16, 16 kHz, mono), any position, any length |
| `refvideo.py` | H.264 helpers: NAL units, pictures, the picture counter, the data set loader |
| `refcam.py` | The reference camera: RTSP as the SentinelCam firmware speaks it; logs what it sent; makes faults on command |
| `refcheck.py` | Compares a recording (Sentinel's recording log and files, or plain files) with what was sent |
| `refmka.py` | Reads the sound blocks of a Matroska sound file |
| `format_probe.py` | Describes how an RTSP camera talks; compares two descriptions (real camera against reference camera) |
| `trial_local.py` | A trial on one computer with Sentinel's recorder from the source tree (development) |
| `test_reference_kit.py` | Tests of the kit itself |

The pass criteria are in `validation/results/reference-stream/ACCEPTANCE_CRITERIA.md`, written before the first
run with Sentinel.

## What is and is not the same as the camera

The reference camera follows the firmware's source (`rtsp_server.c`, `rtp.c`, `publish.c`, `media_bus.c`, read
2026-12-14): the RTSP replies and status codes, the SDP, RTP packet sizes and FU-A fragments, time stamps,
sender reports every 5 seconds with a CNAME, the pictures since the last key picture sent at once to a new
viewer, the optional Digest login. `format_probe.py` is the check of that claim: run it against the camera and
against the reference camera and compare.

Different on purpose:

* every picture carries a 38-byte counter so that it can be recognised in a recording (`--no-counter`);
* the server calls itself `SentinelRefCam` (`--server-name SentinelCam`);
* the pictures are coded by libx264, not by the camera's hardware coder. To replay the camera's own coder's
  bytes, capture a minute from the camera and make the data set from it:
  `ffmpeg -rtsp_transport tcp -i rtsp://CAMERA:554/stream0 -an -c copy -t 60 cam.h264`, then
  `make_reference.py OUT --from-h264 cam.h264 --fps 30`;
* its timing is ideal: picture n is due n/30 s after the start, with exact time stamps. The camera's are
  measured and jitter.

It does not stand in for the sensor, the microphone, the camera's sound processing or its clock. Those are
tested with the camera itself.

## On the test network

Two computers on the closed network: the recorder (the laptop with the installed Sentinel) and the reference
device (any computer with Python).

1. Once, on a computer with FFmpeg: `python make_reference.py DATA` (defaults: 1920x1080, 30 pictures a
   second, key picture every 30, 6000 kbit/s target, 60 s loop). Keep `DATA/truth.json` with the results.
2. Copy this folder and `DATA` to the reference device.
3. Format check, with the real camera connected: `python format_probe.py rtsp://CAMERA:554/stream0 --out
   camera.json`, then the same against the reference camera, then `python format_probe.py --compare camera.json
   refcam.json`. Keep both files.
4. Start the reference camera on the device's network address:
   `python refcam.py DATA --log sent.jsonl --host 192.168.x.y --port 554`
   (a port below 1024 may need administrator rights; any port works, Sentinel takes the port in the camera
   address). For a login, set the environment variable `REFCAM_PASSWORD` first; the user name is `sentinel`.
5. In Sentinel, set the camera address to `rtsp://192.168.x.y:554/stream0`, sound on, and record.
6. Faults: type a command in the reference camera's window (`freeze 10`, `audio-drop 0.3`, `pause 8`, `drop`,
   `offline 20`, `reboot 15`), or give `--script FILE` with lines `SECONDS COMMAND ARGUMENT`. Pulling the
   network cable of the reference device is a fault too; the log still says what was sent.
7. Stop recording in Sentinel, then type `quit` in the reference camera's window.
8. Copy Sentinel's data folder (`sentinel.db`) and recording folder, and `sent.jsonl`, to the computer that
   does the comparison, and run:
   `python refcheck.py DATA --log sent.jsonl --ledger COPY/sentinel.db --recordings COPY/recordings --out
   RESULTS --name NAME`. It only reads. Run Sentinel's own check of the recording log as well.

The report judges the criteria and, apart from them, lists every hole in the stored pictures with whether the
recording log has a gap for it, what the log holds near each fault, and the stated times against the reference
clock. Those sections are reported, not judged. `--clock-tolerance-seconds` (default 1) is how far the two
computers' clocks may differ when a hole is looked up among the gaps.

The two computers' clocks differ. The comparison of bytes, order and time-stamp spacing does not depend on
that; the "times" section of the report does, and says so. For that section, note both clocks against one
reference before the run.

For a run of days the reference camera's memory use stays flat (the sound is generated as it is sent; the
pictures loop). Its log grows by about two lines every 10 seconds. `refcheck.py` reads an hour-long video file
in about a minute.

## On one computer (development)

    python validation/tests/reference/make_reference.py validation/reference-data/sentinelcam-1080p30
    python validation/tests/reference/trial_local.py validation/reference-data/sentinelcam-1080p30 WORK --name clean-1
    python -m pytest validation/tests/reference/test_reference_kit.py -q -p no:cacheprovider

`trial_local.py ... --recheck` checks an earlier trial's recording again after a change to `refcheck.py`,
without recording anything. First results: `validation/results/reference-stream/RESULT.md`.

`validation/reference-data/` is not in the repository (the data set is 37 MB); its `truth.json` is kept with
the results it was used for.
