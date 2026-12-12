# Recording Storage Model

## 1. Directory layout (local spool, internal SSD)

```
<spool_dir>/
  <camera_id>/
    <run_id>/                    # one directory per FFmpeg process lifetime ("run")
      segments.csv               # FFmpeg segment list: one line per *closed* segment
      seg_000000.ts              # original media, MPEG-TS, H.264 stream copy
      seg_000001.ts
      ...
      audio.csv                  # only with sound on (native sound, branch feature/native-audio): FFmpeg's
      aud_000000.mka             #   list and the camera's own sound, unchanged, in Matroska files
      ...
<data_dir>/
  sentinel.db                    # SQLite ledger (WAL)
  status.json                    # measured status heartbeat (atomic replace)
  recorder.lock                  # single-instance lock
```

`run_id` = `YYYYMMDDTHHMMSSZ-<8 hex>` (UTC launch time + random suffix), so directory
names sort chronologically and never collide. Local file names are **not** reviewer-facing;
the export stage produces date/time-named files.

## 2. Container decision (ADR-001)

**Decision:** record originals as **MPEG-TS** segments; produce **MP4** only as a derivative at export.

| Property | MPEG-TS | MP4 (default) | Fragmented MP4 | Matroska |
|---|---|---|---|---|
| Playable after power loss / kill mid-write | **Yes** – self-synchronising 188-byte packets, no index | **No** – `moov` index written at close; file is unplayable without repair | Mostly (up to last complete fragment) | Mostly (no cues; players vary) |
| Stream copy of H.264 from RTSP | Yes | Yes | Yes | Yes |
| Windows double-click playback | Films & TV/VLC play it; less universal | **Best** | Inconsistent in older players | Needs VLC/codec |
| Overhead | ~2–4 % | ~0.5 % | ~1 % | ~0.5 % |

*Evidence from this repository's experiments (FFmpeg 9.0.1, see Phase 2 report):* a segment
killed with SIGKILL-equivalent mid-write remained decodable up to the last flushed byte
(1.2 s of a 3 s segment). This is the property we need: an interruption loses seconds, not a
whole segment.

**Consequences**
* Original `.ts` is the evidential original; its SHA-256 is recorded at sealing time.
* Reviewer MP4s are produced by `ffmpeg -c copy -movflags +faststart` (remux, no re-encode).
  The MP4 has **its own** SHA-256. Its manifest entry references the source segment IDs and
  their hashes. The MP4 hash is **never** expected to equal the source hash.
* Exports include the original `.ts` files as well as the MP4 derivatives (configurable; default on).

**Addendum (native sound, branch `feature/native-audio`, 2026-12-11).** With sound on, the camera's own sound is
also kept unchanged, in **Matroska** sound files (`aud_NNNNNN.mka`) written by the same FFmpeg process, because
MPEG-TS cannot carry G.711 (FFmpeg writes it as an unlabelled data stream) and MP4 refuses it. The table's
"Mostly (no cues)" for Matroska is answered by writing it live: one cluster per block, flushed at once
(`cluster_time_limit=0`, `flush_packets=1`); a file cut off by a kill reads back byte for byte up to at most
0.065 s before the kill (measured; docs/branches/audio-recording.md). The video stays MPEG-TS, unchanged.
The deployed camera sends L16 (16-bit big-endian PCM, 16 kHz, mono, RTP `L16/16000/1`): it is kept as
`A_PCM/INT/BIG`, each block the samples of one RTP packet exactly as received, with no resampling, conversion,
filtering or change of level (2026-12-12; measured byte for byte against generated ground truth, 3 runs each of a
clean run, an outage and a kill). Whatever the camera did to its sound before sending it (the SentinelCam filters
it and reduces rumble) is outside Sentinel's scope. `[camera] native_audio = false` leaves the native files out
(the 0.3.33 recording: the AAC copy only).

## 3. Segment lifecycle (states)

```
                 file appears                 FFmpeg lists it in segments.csv
   (none) ───────────────────────► ACTIVE ─────────────────────────────────► CLOSED
                                     │                                         │ ffprobe OK + hash + seal
                                     │ FFmpeg exited / killed / stalled /       ▼
                                     │ service crashed, file NOT listed     FINALIZED   (export-eligible)
                                     ▼                                         
                              (validate + hash + seal)                         
                         ┌───────────┴───────────┐                             
                    playable                 not playable / no video          
                         ▼                         ▼                           
                    INTERRUPTED               CORRUPT                       
             (export-eligible, flagged)   (kept, hashed, never auto-deleted,
                                           exported only to a quarantine folder)
```

| State | Meaning | Allowed next |
|---|---|---|
| `ACTIVE` | FFmpeg may still be writing. Never copied, never hashed. | `CLOSED`, `INTERRUPTED`, `CORRUPT` |
| `CLOSED` | FFmpeg reported the segment complete; awaiting validation. | `FINALIZED`, `CORRUPT` |
| `FINALIZED` | Closed normally, ffprobe-valid, hashed, sealed read-only. | (terminal) |
| `INTERRUPTED` | Writer ended abnormally while this segment was open. Playable portion hashed and sealed. **Never presented as continuous.** | (terminal) |
| `CORRUPT` | Unreadable or no decodable video. Hashed and sealed as-is. | (terminal) |

State transitions are enforced in `sentinel.db` (illegal transitions raise).
A `FINALIZED` segment may still carry a **warning** (e.g. internal timestamp gap > `max_internal_gap_s`,
clock-step during recording); warnings are columns, not states.

**Pictures lost to damaged camera data (0.3.29).** Until 0.3.29 they could leave no trace (found 2026-11-20):
`test_corrupted_stream_data_does_not_stop_recording` overwrites 400 transport packets of the simulated camera
with random bytes and expects a trace in the log. In 5 of 47 runs on 0.3.29 and in 1 of 30 on unchanged 0.3.27
there was none (in the two batches of 24 that were run alike: 1 each). In the three such runs written down in
detail the same thing: the 2 s file held 19 of its 30 pictures, 16 of them decodable; the decode pass printed
no error, so no `decoder_errors`; and the 0.73 s that is missing is shorter than `max_internal_gap_s` (2 s),
so no gap either. Whether the decoder complains depends on the random bytes: files of the same size, from a
burst begun at the same moment, were flagged in other runs. Both numbers are in the log (`packet_count`,
`decoded_frame_count`), but nothing compared them with each other or with the frame rate. Seen with the
simulated camera only.

Since 0.3.29 three things say it, none of them a gap (each hole is shorter than `max_internal_gap_s`):

1. *The file's own rhythm* (`media.probe.picture_holes`, at every validation level). The usual step between
   two pictures is the median step. A step of at least `HOLE_STEPS` (4) intervals means three or more pictures
   in a row are not there: warning `pictures_missing`, the count and the holes (seconds into the file, length)
   in `validation_detail`, and a log entry `pictures_missing`. One or two dropped pictures are not reported.
   Steps longer than `max_internal_gap_s` are left to the gap rules and to the leap of section 4.2.1.
2. *Across the cut between two files* (`Finalizer._hole_before_start`). A burst that falls on a cut leaves no
   hole inside either file. One run's files share one timeline, so this file's first picture is compared with
   the last picture of the file before (`hole_before_start_s`).
3. *The fingerprint pass* (`recorder.integrity`), which decodes every recording once and is the only full
   decode where `validation = "packets"` (the default, and the laptop's setting). Fewer pictures decoded than
   the file has packets, or anything the decoder complains about (which used to be thrown away), is a log
   entry `pictures_not_decodable`. The sealed row is not changed.

Why the rhythm and not a fixed frame rate: the rule must say nothing about a healthy stream. The site camera's
own recordings (the three that were brought back) step by exactly one interval, 33 to 40 ms, apart from the
leap. A camera that changes its frame rate by four times or more inside a file would be reported; none is
known. Nothing is shown in the window: the marks are in the recording log, the diagnostic report and the
export's list of recordings. Tests: `tests/unit/test_pictures_missing.py`, and
`test_corrupted_stream_leaves_a_trace_at_the_default_check` beside the test above.

**Tried (2026-11-20, development PC).** The real recorder from the source, files checked by their packets
only, the burst begun at 21 points 0.1 s apart across a 2 s file's length: the damaged file was marked
`pictures_missing` every time (10 to 12 pictures, a hole of 0.73 to 0.87 s), one log entry each, no other file
marked; `pictures_not_decodable` in 20 of the 21 (in one, every remaining picture decoded). Where the burst
reached a planned cut the file was simply longer and held the hole, so the rule for a hole across a cut was
never needed there; it is covered by its unit test only. The built 0.3.29 (commit 0c7f8a2), its own recorder
with 10 s files against the simulated camera, one burst 14 s after connecting: the second file sealed with 139
of 150 pictures, warning `pictures_missing` (11, a hole of 0.8 s at 3.9 s), log entries `pictures_missing` and
`pictures_not_decodable` (3 of 139), no gap inside, the other files clean, and the program's own check of the
log: intact. Full suite on that commit (the PC in use meanwhile): 1766 passed, 2 skipped, 2 failed, both on
the recorder's time correction being held back (`time_correction_limited`), which that PC does on some
evenings whatever the version: the timing test `test_absorbed_freeze_is_still_a_gap_under_drift`, and
`test_continuous_recording_segments_are_contiguous_hashed_sealed`, which wants no warning at all on a healthy
stream and got that one. Run in turn straight afterwards the second failed 6 times of 6 on the commit before
this change (9e9ded2) as on this one; `pictures_missing` appeared in none of those runs. **Not tried:** damaged
data from the real camera (none has been seen from it); a camera that changes its frame rate inside a file.

**Pictures without their reference pictures (F-VID-2, 0.3.34).** Found by the 0.3.33 video validation
(`validation/results/video/REPORT.md`, failure 2). A camera froze for 8 s and resumed in the middle of a group:
its first two pictures were predicted pictures, coded as differences from pictures that were never sent. Sentinel
stored them byte for byte, as it should. FFmpeg decoded them to substitute content (error concealment; about 80 %
of the bytes wrong, the picture number unreadable) without a word, even at warning level, and one picture came out
per packet, so the 0.3.29 checks above could not see it. The per-picture fingerprints then sealed that substitute
content. Nothing said so; only the gap row inside the file hinted at it.

*What such pictures are.* A coded picture that depends on earlier pictures that are not in the file: lost in a
break in the camera's data, or before the file's start. They are stored exactly as received, but no player can
show them as the camera made them. A decoder either drops them or fills them in from what it has. Where it fills
them in, **the per-picture SHA-256 of such a picture is a fingerprint of the decoder's substitute content, not of
the camera's picture.** It is reproducible with the same decoder (the method string names it) and may differ with
another (`media/videohash.py`). The file SHA-256 still proves the bytes are those received. These pictures are not
covered by the claim that the per-picture hashes equal the pictures the camera made.

*How they are found* (`media.probe.reference_breaks`, `without_reference`; `Finalizer._without_reference`), from
the packets FFprobe already lists at sealing (key-picture flag, decode time, presentation time), at every
validation level:

1. A break: the decode time (DTS; the PTS where there is none) steps forward, or back, by at least `HOLE_STEPS`
   (4) picture intervals. That is the step that makes a hole (`pictures_missing`) or a gap. Smaller steps (one or
   two pictures) are not counted, as there.
2. After a break, every picture that is not a key picture, up to the next key picture, in decode order; and that
   key picture's leading pictures (they follow it in decode order but are shown before it, with open groups and
   B pictures, and may refer to pictures before it).
3. At a file's start, the pictures before its first key picture. A normal file starts at a key picture (the
   segment muxer cuts there, and FFmpeg drops a connection's pictures before the first key picture), so this
   names nothing. The leading pictures of a file's first key picture are not named: FFmpeg drops them at a
   stream's start (tried), and the fingerprint pass reports pictures it could not decode.
4. Left out: a break that is a leap of the camera's time labels (§4.2.1). No picture is missing there.
5. Added: a break the recorder measured but the file's labels do not show (`timeline_break_stream_s`, absorbed).
   It is measured to about a second, never later than it was. From there, every picture that is not a key
   picture up to the first key picture `TIMELINE_BREAK_MARGIN_S` (2 s) later is named, marked `approximate`;
   a few good pictures before the real break may be among them.

Why packets and not the decoder: the decoder says nothing (see above), and the packets are read at sealing
anyway. The rule names what the stream's structure makes impossible to decode correctly, whatever the decoder
does with it.

*What is recorded:*
* warning `pictures_without_reference` on the file;
* in `validation_detail`: `pictures_without_reference` (the count) and `without_reference`, one entry per break:
  `why` (`break`, `file_start`, `timeline_break`), `pictures`, `positions`, `from_s`/`to_s` (seconds into the
  file by its labels), `from_utc`/`to_utc` (the first picture's time and the end of the last), and `approximate`
  where it applies. `positions` are the pictures' places in presentation order, counted from 0. That is their
  line in the file's per-picture list (`.framehash.txt`) when every picture of the file decoded
  (`decoded_frame_count` = `packet_count`). Where some did not (log entry `pictures_not_decodable`), use the PTS;
* a log entry `pictures_without_reference` (warning) with the same ranges;
* in a review export: the MP4's note in the summary, and a warning in the summary and in the manifest's
  `warnings` (code `pictures_without_reference`: the original's path on the drive, the count, the local times,
  and per break the UTC times and the per-picture list lines).

The recording log covers `warnings` and `validation_detail` as text (docs/12); no column was added. Nothing is
shown in the operator's window.

**Tried (2026-12-12, development PC).**
* FFmpeg n9.0.2 (the bundled build) decoding streams made by libx264/libx265, 30 packets taken out of the middle
  of a group. Every picture that decoded to wrong content was named, and every picture named decoded wrongly or
  not at all:

  | Stream | Decoded wrong | Not decoded | Named |
  |---|---|---|---|
  | H.264, key every 1 s, no B | 5 | 0 | 5 |
  | H.264, key every 4 s, no B | 50 | 0 | 50 |
  | H.264, key every 1 s, 2 B | 5 | 0 | 5 |
  | H.264, key every 1 s, 2 B, open groups | 5 | 1 | 5 |
  | H.264, key every 4 s, 2 B, open groups | 50 | 1 | 50 |
  | H.265, key every 1 s, no B | 5 | 0 | 5 |
  | H.265, key every 4 s, no B | 0 | 50 | 50 |
  | H.265, key every 1 s, 2 B, open groups | 0 | 5 | 5 |

  With open groups, H.264 also left the last picture before the break out of its output. It is not in the
  per-picture list; the fingerprint pass reports it (fewer pictures decoded than packets). Files cut by the
  segment muxer: nothing named, open groups included.
* The validation's freeze case (`validation/results/video-0.3.34-vid2/`): see its `RESULT.md`.

**Not tried:** a real camera's stream after a real interruption; streams that refresh gradually instead of
sending key pictures (if FFprobe marks a recovery point as a key picture, the pictures after it until the refresh
is complete are not named); one or two pictures lost (not detected, as for `pictures_missing`). Tests:
`tests/unit/test_pictures_without_reference.py`, `tests/integration/test_pictures_without_reference_media.py`.

**Missing intervals** are first-class rows in `recording_gaps`, never inferred later by subtraction.

## 4. Timestamps

### 4.1 Clock source and UTC handling (E1)

All stored timestamps are **UTC, ISO-8601 with `Z`**, microsecond precision. The configured
display timezone (IANA name) is stored in each run and in export manifests.

**Clock source.** Segment times are the time the **recording PC received** the footage,
expressed on the PC's wall clock (UTC), which the operating system keeps synchronised (Windows
Time service / chrony / systemd-timesyncd, to the source the administrator configured — on an
isolated network, a local NTP server; docs/07). They are **not** the camera's capture time and
not the camera's on-screen (OSD) clock; camera-to-PC latency (encoder + network, typically
< 1 s on a LAN) is not corrected. Three clocks are involved:

| Clock | Used for | Weakness |
|---|---|---|
| Camera clock (stream time `t`, from FFmpeg `-progress` and `segments.csv`) | position within a run | free-running crystal: tens of ppm fast or slow (~4 s/day at 50 ppm) |
| PC monotonic clock `m` | intervals, anchoring | never steps; on **Windows not disciplined** by time sync (drifts vs UTC); on Linux slewed with NTP |
| PC wall clock `w` (UTC) | the reported time | disciplined by the OS, but can **step** (operator change, large NTP correction) |

### 4.2 Run anchor and drift-corrected segment times

Per run, at FFmpeg launch the supervisor records `(wall_launch, mono_launch)`. FFmpeg
`-progress` reports output stream time `t` at monotonic time `m` (once per second). Because a
packet at stream time `t` cannot be reported before it was received, `m − t` is an upper bound
on the reception offset; its minimum filters reporting and scheduling jitter. The run anchor is

```
anchor_mono = min over reports before the first segment closes (m − t)
anchor_utc  = wall_launch + (anchor_mono − mono_launch)
```

Phase 2 used `segment time = anchor_utc + stream time` for the whole run. That accumulates the
camera-vs-PC clock drift and, on Windows, the monotonic-vs-wall drift. Since `reception_tracking_v1`
(`recording_runs.time_method`) each segment boundary carries a **correction** `c`:

```
at each segment boundary b (stream time t_b, when FFmpeg closes the segment):
  points   = per bucket of stream time (30 s; t/10 but ≥ 2 s early in a run) over the last hour:
             (t at the minimum, min (m − t))                     -- lower envelope: reports are late, never early
  camera_b = TheilSen(points)(t_b) − anchor_mono                  -- median-of-slopes line, evaluated at t_b
  host_b   = median of the last 15 tight (wall, mono) samples of (wall − mono − detected steps)
             − (wall − mono at launch)                            -- tight: wall read between two mono reads ≤ 2 ms apart
  allow    = max_clock_drift_ppm·1e-6·(t_b − t_prev) + 0.02 s
  camera'_b = camera'_prev + clamp(camera_b − camera'_prev, ±allow)   -- clamped: segment flag time_correction_limited
  host'_b   = host'_prev   + clamp(host_b   − host'_prev,   ±allow)   -- clamped: clock anomaly (clock_slew)
  c_b      = camera'_b + host'_b
utc(t)     = anchor_utc + t + c(t),  c linear between the segment's start and end boundaries
segment.start_utc = utc(stream_start_s)      segment.end_utc = utc(stream_end_s)
```

A closed segment is timed only after a progress report *newer than its end* has passed the
lost-time check (so a segment closed by the first packet after a freeze cannot be sealed before
the freeze is noticed).

* **Contiguous.** A segment's start boundary *is* the previous segment's end boundary, and a
  boundary's correction is fixed once (write-once in the ledger), so `start_utc(N+1) ==
  end_utc(N)` exactly when FFmpeg reports no gap. `c = 0` at stream time 0, so the first segment
  starts at the anchor as before.
* **Tracks drift without accumulating error.** The estimate is an absolute measurement against
  reception, not a running sum, so after days the error is still the measurement error, not
  ppm × elapsed time. Measured bounds (see the tests listed in docs/05 row 30): synthetic 3 days
  at ±50-80 ppm < 0.1 s; the reviewer's model (300 s segments, 20 ms reporting jitter) ≤ 2 ms at
  0 and 50 ppm; synthetic 1 % drift ≤ 0.04 s; real FFmpeg + simulator at 1 % drift: segment ends
  −0.05 … −0.28 s from `observed_closed_utc`, which itself lags reception by up to one poll
  interval (so the true error is smaller than these figures but not separately measured).
* **Stalls do not move boundaries.** A disk, antivirus or CPU stall delays progress reports
  (raises `m − t`). A stall shorter than a bucket does not change that bucket's minimum; longer
  ones raise a minority of points that the median-based fit ignores. Tested: 0.35 s, 3 s and 60 s
  stalls at a boundary change it by ≤ 20 ms, with no flag. The PC-clock component uses only tight
  wall/monotonic pairs and a median, so a delayed reading thread does not become "drift" (tested
  with 0.25 s late reads: ≤ 20 ms).
* **Steps are not followed.** `host_b` excludes wall-clock steps (`ClockStepDetector`: a jump
  > `clock_step_tolerance_s` between two 0.5 s samples), which are still recorded as `clock_step`
  events with `clock_anomaly = 1` on the run's segments, as before. A new run re-anchors to the
  (stepped) wall clock. Gradual change (Windows monotonic drift, slow NTP slewing) is followed.
* **Nothing faster than drift is followed.** Each component may change per boundary by at most
  `max_clock_drift_ppm` (default 1000 ppm — ten times worse than a working clock) × interval
  + 20 ms. A camera-side change beyond that (e.g. real time lost below the 3 s lost-time
  tolerance) sets `time_correction_limited` on the segment (warning), a run counter and one
  event per run. A PC-clock change beyond it (a fast Windows Time slew, a step below
  `clock_step_tolerance_s`) is treated as a **clock anomaly**: `clock_anomaly = 1` on the run's
  segments, a `clock_slew` event and T-001. In both cases a change that persists is caught up
  at the limit rate only, i.e. it *is* spread over the following boundaries (bounded and
  flagged, never silent).
* **Absorbed discontinuities** (real time FFmpeg removed from the timeline, docs/PHASE2_REPORT.md §2) are
  unchanged: the supervisor measures the lost time, ends the run, and the finaliser records a
  `source_discontinuity_absorbed` gap and shifts later footage. The drift tracker is told the
  break (`set_break`), so reports after it are measured on the shifted timeline and the shift is
  never counted as drift. The lost time itself is now measured as min(m − t) after the break
  minus min(m − t) over the 4 s before it (`DriftTracker.measure_jump`); the previous
  lag-minus-slow-baseline figure (kept as fallback) overstated it by the baseline's lag behind
  drift (~0.3 s at 1 % drift, ~1 ms at 50 ppm). The supervisor's lag baseline already followed
  slow drift; at 1 % drift its excess stays < 0.3 s, far below the 3 s tolerance, so drift
  causes no false gaps (tested).
* **Segment 0 lead-in is measured, not assumed.** FFmpeg starts segment 0 at stream time 0 even
  when footage begins at the first keyframe later; a shortfall at segment 0 used to be assumed
  to be that lead-in, which could hide a real timestamp jump at its end (pre-existing). Now
  segment 1's first PTS calibrates the run's constant PTS offset (`-reset_timestamps 0`; measured
  constant with FFmpeg 9.0.1), the lead-in is `first_pts(seg 0) − offset`, and any remaining
  shortfall goes through the boundary-gap path. If segment 1 is not available (run ended) the
  lead-in is still assumed but flagged `lead_in_unverified`.
* **Interrupted segments** (no CSV entry) start at the previous segment's end (or 0 for the
  first); their end correction is measured at the run's last progress report. Segments closed by
  startup recovery after a crash (no in-memory reports) **hold** the run's last measured
  correction (warning `time_correction_held`). Runs recorded before this version have
  `time_method` NULL and keep their single-anchor times.
* Every segment also stores `observed_closed_utc` (PC wall time when the supervisor saw it close)
  as an independent sanity reference (it lags reception by up to one poll interval; for a run's
  first segment by ~1 s more, because FFmpeg buffers input while probing the stream).
* **Times from the file date** (`time_source = file_mtime`, warning `time_from_file_mtime`) are
  used only when the run has no stream timing at all: no progress report was ever read (FFmpeg
  killed before its first report, or a crash before the anchor was stored). Such a segment also
  gets `clock_anomaly = 1` (validation F-VID-1, 2026-12-12), so the export warns about it and the
  time statement (§4.5 step 3) lists it.
* **Connection attempts are not ended while FFmpeg analyses the stream** (F-VID-1). FFmpeg holds the
  first seconds of a new connection's media in memory (stream analysis, up to 5-7 s) and then writes
  them in one burst; its first progress report follows up to 1 s later. An attempt counts as having
  media once progress is reported *or* its files have grown, and it is ended as `connect_timeout`
  only if nothing was written by `connect_timeout_s` + 10 s. Ending it at `connect_timeout_s`
  could kill a connection that was already recording; its files were then timed from the file date
  and the gap before it overlapped their footage.

Ledger columns (added append-only by `src/sentinel/ledger_timing.py`):
`recording_runs.time_method, time_correction_s, camera_drift_ppm` (camera stream clock vs PC
monotonic, positive = camera fast), `host_clock_drift_ppm` (PC wall vs monotonic, steps
excluded, positive = wall faster), `drift_measured_over_s, time_correction_limited_count`;
`segments.time_correction_start_s, time_correction_end_s, time_correction_stream_s,
time_correction_limited, time_correction_detail` (JSON: measured, camera and PC components,
number of reports). Drift figures are reported once measured over ≥ 60 s.

#### 4.2.1 A camera whose time labels leap ahead (0.3.28)

**Found** on the deployed camera (KTNC KNC-HMSS347, firmware 3.1.3.344; field report 2026-11-20, two
recordings and a diagnostic report brought from the laptop). About 7 s after every new connection the
timestamps in the stream leap forward once, by between 25 minutes and 12.7 hours in the runs seen, and run on
smoothly from there. No picture is missing: the pictures either side of the leap are 1/30 s apart, and a 16 s
run holds 483 of them. It happened in 11 of the 17 recording runs made with the camera from 18 Nov on.

**Cause.** The size of the leap in every run fits `(C − 82000/90000 · t) mod (2³²/90000 s)` to within 3 s over
31 hours, with one reset when the camera was restarted. So the camera's RTCP sender reports for the video
stream count 8,000 ticks a second where its video packets count 90,000, and FFmpeg re-bases the timestamps on
the first report it receives. That is a fault of the camera's firmware.

**What it did until 0.3.28.** The run anchor is the smallest "reception minus stream time" seen (a report can be
late, never early). After the leap every report looks hours early, so the anchor moved hours into the past:
the first seconds of the recording were timed hours before the recorder had been started, the segment's start
(and its archive file name) with them, and a `within_segment` gap of hours was logged that never happened. The
rest of the run was timed correctly. Had the run's first file been closed before the leap (a start within 7 s
of a top-of-hour cut), the anchor would already have been fixed, and everything after the leap would have been
timed hours late instead.

**Since 0.3.28** (`recorder.timebase.StreamRelabel`):

1. *The recorder keeps one timeline.* Between two consecutive advancing progress reports, stream time that
   grew by at least 60 s more than the monotonic time that passed is a leap of the labels. Nothing honest looks
   like that: a stream cannot get ahead of real time. (Catching up after a stall, or a camera handing over the
   pictures since its last key picture, moves stream time forward by at most the real time those pictures
   took.) From then on the excess is taken off every later stream time: progress reports, and FFmpeg's segment
   list each time an entry is used. The anchor, the drift tracker and the lost-time check all see a continuous
   timeline on the run's first labels. One leap a run; the camera does one. The leap is logged
   (`camera_time_jump`, with its size and the raw stream time it applies from); the run goes on.
2. *The file keeps what the camera sent.* It is never rewritten, so its own timestamps still contain the
   leap. When it is sealed, a break in the file that the listed span has no room for is recognised as that
   leap: the pictures either side are one ordinary step apart, so no gap is recorded, and `duration_s` is the
   real length of the footage (the file's own span stays in `validation_detail`). The segment carries the
   warnings `internal_timestamp_gap` (true of the file) and `camera_time_jump`.
3. *Safety net.* Footage cannot have been received before its run was launched. Where a file would start more
   than 60 s before `launched_utc`, and a break in it accounts for that, the part before the break is moved
   up by the size of the break (`camera_time_jump_in_file`). This covers a recorder that was killed before it
   saw the leap (the file is then timed from its last write and its real length) and files of runs made
   before 0.3.28 that are sealed later.
4. *Startup recovery* reads the logged leap back and reads the crashed run's segment list on the same timeline.

Not handled: a leap of less than 60 s (it cannot be told from catching up; about 1 run in 800 with this
camera), and a second leap in one run. Both show as before: a break in the camera video. A file that holds
the leap plays, but a player that goes by the file's own timestamps may show it as hours long.

Tests: `tests/unit/test_camera_time_jump.py` (the numbers of the recording of 20 Nov 03:07 UTC),
`tests/integration/test_camera_time_jump_recorder.py` (the real recorder and FFmpeg against
`sentinel.sim.leap_camera`, which sends NUT over TCP with the leap added; FFmpeg passes a leap through from a
NUT input as it does from RTSP, and smooths it out of MPEG-TS). The new sealing step was also run on the two
recordings themselves: the 16 s run starts 0.10 s after its launch instead of 3 h 20 min before, 15.97 s long,
no gap; the 7 s run 0.22 s after its launch instead of 12 h 41 min before.

**With the real camera (owner, 2026-11-20).** 0.3.28 was installed on the laptop that evening, before it went
into real use. The check on its install sheet (restart the recorder; the newest recording starts at the time of
the restart, not hours earlier, and shows no gap inside; done twice) passed, by the owner's answer "Yes, it
passed". No recording or diagnostic report made there with 0.3.28 has been looked at here.

### 4.3 Alternatives considered

| Alternative | Why not chosen |
|---|---|
| Keep one anchor per run, restart FFmpeg every N hours to re-anchor | Each restart loses a GOP or more of footage and creates a gap; drift still accumulates within N hours. |
| Re-anchor each segment independently (`start = reception estimate`) | Breaks contiguity: boundaries jump by the measurement noise, creating tiny fake gaps/overlaps and making a real gap indistinguishable from noise. |
| Least-squares regression of `m − t` over the whole run | Pulled by every late report and by lost-time events; over days it reacts slowly to drift changes (temperature). Chosen instead: a robust (Theil-Sen) line through bucket minima over the last hour, plus the rate limit. |
| Minimum over a short window at each boundary (this branch's first version) | Rejected after independent review: a stall covering the ~10 reports of the window moved the boundary by up to the 0.1 s + ppm allowance (0.4 s per 300 s), sometimes unflagged. |
| Use wall-clock time of each progress report directly | Follows wall-clock steps and every scheduling delay; no immunity to steps. |
| Use the camera's own timestamps (RTCP sender reports / OSD) | Camera clock facts are unknown (docs/02 A6); RTCP is not exposed by FFmpeg `-c copy` progress; OSD is burned into pixels. Kept as **corroboration** (§4.5), not as the time source. |
| FFmpeg wall-clock timestamps (`-use_wallclock_as_timestamps`, `-copyts`) | Rewrites the evidential stream's timestamps or makes them depend on FFmpeg's internal clock handling; we keep the camera's stream untouched and record time alongside it. |

### 4.4 Clock observations (measured clock offset, E1)

The service writes a `clock_observations` row at start-up, every `clock_observation_interval_s`
(default 900 s) and after a detected clock step. Each row has the PC's UTC and monotonic time,
the raw wall-minus-monotonic offset, the PC's wall-vs-monotonic drift since service start
(steps excluded, ppm), the total of detected steps, the current run's camera drift (ppm) and
applied correction, and what the operating system reports about synchronisation
(`src/sentinel/timesync.py`, read-only commands, no administrator rights):

| OS | Command | Recorded |
|---|---|---|
| Windows | `sc query w32time`, `w32tm /query /status /verbose` (fallback `/status`), registry `W32Time\Parameters` | service state, synchronised, source, last good sync (UTC, from "Time since Last Good Sync Time"), `Phase Offset` as raw value (sign convention not documented clearly enough to normalise). **Synchronised = yes** only with leap indicator 0-2, stratum 1-15, `Last Sync Error` 0 **and** a last good sync younger than `max_sync_age_s` (default 2 × the reported poll interval); a failing or stale sync is "no" with a reason; without the sync age (non-verbose output) it is "unknown" |
| Linux | `chronyc tracking`, else `timedatectl show` + `show-timesync` | synchronised, source, offset (chrony: local minus NTP time, from the explicit fast/slow wording), frequency error |

On the development PC (Windows 11 Home) the Windows Time service is demand-start and was
stopped: `w32tm` returns "The service has not been started. (0x80070426)". This is recorded as
`synchronized = 0` with reason `windows_time_service_stopped` and the *configured* source
(`time.windows.com,0x9`), flagged as not confirmed. **Deployment must set the Windows Time
service to start automatically and point it at the approved time source** (docs/07). Field
labels in `w32tm` output are localised; on non-English Windows the raw text is kept and
`synchronized` is left unknown rather than guessed. Linux and successful-`w32tm` parsing are
implemented from the documented formats and are **not verified on a live system**.

**Measured offset from the reference (E1).** What the OS *reports* is not a measurement on
Windows (`os_offset_s` stays NULL: w32tm's phase offset sign is not normalised), and
`host_clock_drift_*` is the PC wall clock against its own monotonic clock, **not** an offset
from UTC. The measured offset comes from an SNTP query (RFC 4330, stdlib UDP socket, read-only,
one 48-byte request, nothing on the PC is changed) to `[service] time_reference_server` — the
**approved local time source**, which the administrator must set; **there is no default and
no Internet server is ever contacted unless configured**. Each observation records
`ref_server`, `ref_offset_s` (this PC's clock minus the reference) and `ref_delay_s` (round
trip; the offset's uncertainty is at most half of it). Replies are accepted only in server mode,
echoing our request, stratum 1-15 and not "unsynchronised". Unreachable/invalid → `ref_offset_s`
NULL with the error in `ref_detail`. **If `time_reference_server` is not set, E1's "measured
clock offset" is not met by the recorder** and must be supplied by the deployment procedure
(e.g. `w32tm /stripchart /computer:<approved source> /samples:1 /dataonly`, syntax checked
against `w32tm /?` on Windows 11; or `chronyc tracking`). Verified only against a local fake SNTP
responder in unit tests, not against a real NTP server.

The diagnostic report includes `clock_observations.csv`, the drift/correction columns in
`runs.csv`/`segments.csv`, and a "Time accuracy" section in `summary.txt`.

### 4.5 How an examiner states time accuracy

A defensible statement has four parts; the ledger and diagnostic report supply each:

1. **Clock source.** "Times are the recording PC's receipt time in UTC, from its system clock
   synchronised to *source* (clock_observations.sync_source); synchronisation was reported
   *yes/no* at *times*." Quote the observations spanning the footage; a gap in synchronisation
   (e.g. `synchronized = 0`) must be stated.
2. **Measured offset.** State `ref_offset_s` ± `ref_delay_s`/2 against `ref_server` at the
   observations before and after the footage (and chrony's `os_offset_s` on Linux). If no
   reference was configured, say that the recorder did not measure the offset and quote the
   deployment's own measurement; on Windows also state the last good synchronisation time.
3. **Drift and corrections.** From `recording_runs`: camera clock drift (`camera_drift_ppm`),
   PC monotonic drift (`host_clock_drift_ppm`) and from `segments`: the correction applied
   (`time_correction_end_s`). Any segment with `clock_anomaly = 1` (clock step, or times taken from
   the file date: warning `time_from_file_mtime`), warning
   `time_correction_limited`, `time_correction_held` or `lead_in_unverified`, or an adjacent
   gap row must be listed with its reason.
4. **Residual uncertainty.** Receipt time ≈ capture time + camera-to-PC latency (measure it once
   per installation with step 5 below; an unmeasured estimate for H.264 IP cameras is 0.2-1 s),
   plus the PC clock's offset from UTC (step 2), plus the recorder's own estimation error. That
   last term was measured in simulation only: ≤ 2 ms for a realistic model with stalls, ≤ 0.04 s
   at 1 % drift synthetic, and in end-to-end tests with real FFmpeg segment ends −0.05 … −0.28 s
   from the poll-delayed reference (the tests assert ±0.5 s). It has not been measured on the
   real camera. Express the result as e.g. "within ±1 s of UTC" only when steps 1-3 and step 5
   support it.

**OSD comparison procedure (real camera; corroboration, not the time source).**

5. *Installation / each drive swap:* hold a reference clock in view of the camera (a phone or
   GPS clock showing seconds, itself checked against an authoritative time source; note its
   offset). Record ≥ 30 s. On review, step frame by frame to a seconds rollover of the reference
   clock; the frame's ledger time is `segment.start_utc + (frame pts − first frame pts)`,
   **plus `recording_runs.timeline_shift_s` for frames after `timeline_break_stream_s`** if the
   segment contains an absorbed discontinuity (its `source_discontinuity_absorbed` gap row
   marks the place); internal timestamp gaps are already contained in the PTS difference. Within
   a segment the drift correction changes linearly by at most `max_clock_drift_ppm` × segment
   length + 20 ms (0.32 s for 300 s at the default; the real change is the measured drift, e.g.
   15 ms at 50 ppm); for the most exact figure interpolate between `time_correction_start_s` and
   `time_correction_end_s`. `ledger time − reference time` = capture-to-receipt latency + PC
   clock error.
6. *Camera OSD:* if the camera burns its own clock into the picture (OSD), note at ≥ 10 points
   spread over the recording (start, each day, either side of every gap and every
   `clock_anomaly` segment) `OSD time − ledger time`, converting the OSD to UTC (state the
   camera's configured timezone/DST). A constant difference is the camera clock's offset plus
   latency; a difference that changes steadily is camera clock drift (compare its slope with
   `camera_drift_ppm`); a sudden change marks a camera clock adjustment (camera NTP) or a PC
   clock step (cross-check `clock_step` events). Record the points and the camera's NTP
   configuration in the case notes.
7. Never "correct" exported footage to the OSD clock; report the comparison alongside the ledger
   times.

## 5. Ledger schema (SQLite)

Tables (see `src/sentinel/db.py` for DDL): `recording_runs`, `segments`, `recording_gaps`,
`events`, `schema_meta`; `clock_observations` and the time-correction columns of §4.2 are added
append-only by `src/sentinel/ledger_timing.py` (own `schema_meta` key `timing_schema_version`).
Phase 3 adds `drives`, `export_batches`, `export_items`.

Key `segments` columns: `segment_id` (UUIDv4), `camera_id`, `run_id`, `seq`, `rel_path`, `state`,
`stream_start_s`, `stream_end_s`, `start_utc`, `end_utc`, `duration_s` (measured), `size_bytes`,
`sha256`, `video_codec`, `width`, `height`, `packet_count`, `keyframe_count`, `max_pts_gap_s`,
`interrupted`, `clock_anomaly`, `validation_detail` (JSON), `sealed_utc`.

Gap rows: `camera_id`, `start_utc`, `end_utc` (NULL while open), `reason`, `prev_segment_id`,
`next_segment_id`, `kind` (`between_runs` | `within_segment`).

Native sound files (branch `feature/native-audio`): table `audio_files`, one row per `aud_NNNNNN.mka`, inserted
only once the file is sealed: `audio_id` (UUIDv4), `run_id`, `seq` (its own numbering), `rel_path`, `segment_id`
(the video file it is kept, archived, removed and exported with), `state` (FINALIZED / INTERRUPTED / CORRUPT),
`codec` (e.g. `pcm_s16be` for L16, `pcm_mulaw`), `sample_rate`, `channels`, `stream_start_s`, `stream_end_s`,
`start_utc`, `end_utc`, `duration_s`, `block_count`, `payload_bytes`, `payload_sha256` (the sound bytes alone; for
L16 the raw big-endian samples), `size_bytes`, `sha256`, `warnings`,
`validation_detail`, `sealed_utc`, `local_deleted_utc`. Chained in chain format 2 (docs/12).

Durability: WAL journal, `synchronous=FULL`, every state change in a transaction.

## 6. Retention (Phase 3; nothing deletes data in Phase 2)

* Default: **no automatic deletion.** When storage reaches the critical threshold the
  recorder stops cleanly and reports *Storage full — recording stopped*.
* Optional admin-enabled policy (requires administrator authorization and an audit event):
  delete a sealed segment only if (a) older than `retention_days`, (b) verified present on at
  least `min_verified_copies` export drives, and (c) not `CORRUPT` (quarantine is never auto-deleted).
  Native sound files (branch `feature/native-audio`) are removed with their video file, and only when each of
  them is itself verified on that many drives.
