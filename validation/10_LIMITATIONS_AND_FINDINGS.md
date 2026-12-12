# Sentinel 0.3.33: unresolved findings and known limitations

Found by the readiness assessment of 2026-12-11/12. None is fixed in 0.3.33; this assessment documents and
does not change the tool. Severity is for the purpose of recommending external evaluation:
* **Blocking:** a claim fails under conditions the tool must handle, or an assurance it offers does not hold.
* **Major:** a claim is weakened or under-disclosed.
* **Disclosure:** a limit that is real and must be stated, but does not by itself contradict a claim.

## 1. Unresolved findings

### Blocking

| ID | Finding | Claims | Evidence | Evidentiary significance |
|---|---|---|---|---|
| F-VID-1 | With the shipped timeouts, after a camera freeze, the recorder can end a connection that is in fact recording (`connect_timeout` 20 s after the attempt began). Pictures are lost, two files of one run overlap by 1.21 s, 60 pictures are timed +1.27 s and flagged only `time_from_file_mtime`, and a gap covers 1.28 s of stored footage | CL-04, CL-05 | TC-VID / TC-TIME stall_defaults, 2 of 3 runs, **reproduced** | recorder-caused loss, wrong times and a gap over footage, from a realistic network fault, with default settings |
| F-VID-2 | Pictures after a freeze that ends mid-group decode to concealed (wrong) content. Sentinel stores the coded bytes exactly, but its per-picture hashes then seal the concealed decode, and nothing flags it | CL-01, CL-03 | TC-VID freeze, 3 of 3, **reproduced** | an examiner is not told that these pictures do not show what the camera saw; with a real camera's longer key-picture interval, there are more such pictures per interruption |
| F-LOG-1 | The independent verifier lacks six rules of the normative specification (docs/12 8.2, 8.4, 8.10; §7 true/false and gap-detail comparison). It reports CONSISTENT where Sentinel and the specification say ALTERED, including a changed covered gap detail | CL-06, FR-LOG-05 | TC-LOG-22..27, **reproduced** | the claim that a second implementation confirms Sentinel's verdicts does not hold for these cases |
| F-AUD-3/4 | The conversion of the camera's sound is not recorded or disclosed where it matters. The recording log never records the source format (L16 or G.711), and the export describes the sound as "copied unchanged" with no mention that Sentinel made it from the camera's PCM | CL-11, FR-ACQ-04 | TC-AUD-12, code (export/manifest.py) | the field office's primary interest is audio; a reader is not told that the stored sound is a lossy copy made by the recorder (STD-SWGDE-A-01/02) |

### Major

| ID | Finding | Claims | Evidence |
|---|---|---|---|
| F-VID-3 | Pictures delivered during a reconnect attempt that is later ended are discarded. The gap blames the camera (`source_ended`, 16.1 s) for a 10.0 s freeze | CL-05 | TC-VID stall, 3 of 3 |
| F-PROV-1 | The recording log identifies Sentinel itself only by its version string. FFmpeg and FFprobe are identified by SHA-256; Sentinel's program, commit or build manifest are not | CL-10 | TC-PROV, code |
| F-EXP-3 | Sentinel never re-checks a finished review drive: `export verify-content` reports "already checked" | CL-08 | TC-EXP, 16 cases |
| F-EXP-4 | Sentinel's archive re-attach compares sizes, not hashes; a same-size change stays VERIFIED in the log | CL-07 | TC-EXP-25/27 |
| F-AUD-6 | Converting a lossless source costs: about 192 ms of degraded sound after each (re)connection, 64 ms before a stop, up to 256 samples not stored | CL-11 | TC-AUD |
| F-AUD-7 | In review MP4s, sound is up to 64 ms early around some file joins (FFmpeg's concat), above the 45 ms detectability threshold (ITU-R BT.1359), undisclosed | CL-08, CL-11 | TC-AUD-13 |
| F-AUD-8 | With sound on, every file after the first in a connection has a start time about one AAC frame late (+70–114 ms against the first picture, against +15–24 ms without) | CL-04 | TC-AUD-14 |
| F-AUD-1/2 | The picture hashes, the content hash, the independent verifier and the self-test do not cover sound; only the file SHA-256 does. docs/04 and docs/13 and the manifest wording do not say so | CL-03, CL-11 | TC-AUD-11, TC-EXP-11, IND-03 |

### Disclosure

| ID | Limit |
|---|---|
| F-VID-5 | On loopback, assigned times are consistently 68–127 ms late against the send time; `time_correction_limited` is set on healthy streams (25 of 198 files), so it does not single out genuine timing problems |
| F-EXP-1 | A drive whose files and lists were rewritten consistently is indistinguishable on the drive alone; only the recording log (and an unchanged custody form) shows it |
| F-EXP-2 | The content hash covers decoded pictures only: re-timing (IND-03) or adding sound (TC-EXP-11) is not detected by it |
| F-PROV-2 | `about --verify` does not report added files, or a file changed together with a rewritten manifest |
| F-LOG-2 | Key-less chain: a rebuilt log verifies INTACT without an external fingerprint (demonstrated, TC-LOG-14) |
| F-AUD-5 | Stale documentation: the audio design note assumes G.711 and 48 kbit/s; the stored AAC measures 48.5–60.5 kbit/s (16 kHz) and about 32 kbit/s (8 kHz) |
| IND | The independent verifier is a second code base only: same author (an AI assistant), same libraries (Python, OpenSSL, SQLite), same decoder (FFmpeg), tables copied from the code. Nobody external has evaluated it or Sentinel. See results/independence/REPORT.md |

## 2. Known limitations (by design or environment)

| ID | Limitation | Source |
|---|---|---|
| G1 | The deployment computer's clock is free-running and air-gapped; times are "PC time, offset unknown" between reference-clock checks | docs/11; 03 CL-04 |
| G2 | Sound is converted to AAC; the camera's sound is not kept. A native-audio design exists on branch `feature/native-audio`, outside this candidate | docs/11; STD-SWGDE-A-01/02 |
| G3 | Without the Windows services, the signed-in user controls the recordings and the log | docs/11 |
| G5 | 0.3.18–0.3.28 were installed without a signature check | docs/11 |
| G6 | The cryptographic modules are not FIPS 140-3 validated | docs/11; STD-CRYPTO-05 |
| NIST-01 | Hashes are stored with the evidence (the chain is in the same database); only fingerprints that left the computer meet NIST IR 8387 §3.2 | STD-NIST-01 |
| CAM | The camera is custom (ESP32-P4 "SentinelCam"): its firmware, processing (48 kHz to 16 kHz, gain, limiter, noise reduction) and clock are outside Sentinel and need their own documentation | owner, 2026-12-11 |
| TS | NISTIR 8161r1 asks for a UTC time on every exported frame; Sentinel's own time display is an option pending the field office's decision | standards register |

## 3. Not tested, and what it needs

See 06_TEST_PLAN.md §4:
* the real camera over RTSP;
* 72-hour runs;
* administrator-rights operations;
* real USB drives and power loss;
* the air-gapped clock;
* Python 3.8;
* a second laboratory.
