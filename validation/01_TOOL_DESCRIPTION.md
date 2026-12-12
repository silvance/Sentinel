# Sentinel 0.3.33: tool description, scope, architecture and data flow

## 1. What the tool is

Sentinel is an open-source recorder for one IP camera, running on a Windows computer.
* It records the camera's video continuously, or by schedule, or when motion is detected, into files on the
  computer.
* It seals each file with hashes and keeps a hash-chained recording log.
* It copies the recordings to removable archive drives, checking each copy.
* It makes review drives that people with little technical skill can play in an ordinary video player.

Nobody watches it live. Its users are:
* the **operators**, who keep it running and swap drives;
* an **administrator**, who sets it up;
* **reviewers and examiners**, who work from the drives elsewhere.

* Source: https://github.com/silvance/Sentinel. The validation candidate is commit dc33229, version 0.3.33.
* Language and libraries: Python 3.14, PySide6 (Qt 6) for the window, SQLite for the recording log, FFmpeg
  (bundled, LGPL build) for all media work. The dependency inventory is in
  `results/inventory/INVENTORY.md`.
* Intended scope and claims: `03_FORENSIC_CLAIMS.md`.

## 2. Processes

| Process | Started by | What it does | Code |
|---|---|---|---|
| Recorder (`Sentinel.exe recorder run`, or the Windows service `SentinelRecorder`) | the window, or Windows | Runs FFmpeg against the camera, seals files, keeps the recording log, writes the status file, runs retention and the rolling audit | `service.py`, `recorder/` |
| Archive copier (`Sentinel.exe archive run`, or the service `SentinelArchive`) | as the recorder | Copies sealed files to archive drives and reads them back; keeps the drive's index, journal and fingerprint log | `archive/` |
| Window (`Sentinel.exe`) | a person | Shows status; operators swap drives and make review drives; the administrator changes settings. Never records itself | `gui/` |
| Review export (`Sentinel.exe export run`) | the window | Writes a review drive: original files, MP4 copies, lists, summary, custody form | `export/` |
| Command-line tools | the administrator or examiner | `ledger verify` / `ledger head`, `self-test`, `about --verify`, `diagnostics`, `update`, `new-recording-log` | `launcher/cli.py`, … |
| Independent verifier (`tools\sentinel_verify.py`) | an examiner, on any computer with Python 3.8+ | Checks a drive or a recording log without Sentinel | `tools/sentinel_verify.py` |

The recorder and the copier are separate processes, so closing the window or pulling a drive never stops
recording.

## 3. Data flow of the evidence

```mermaid
flowchart LR
    CAM[IP camera<br/>H.264/H.265 + G.711 over RTSP] -->|network| FF[FFmpeg<br/>video: stream copy<br/>audio: G.711 to AAC]
    FF -->|MPEG-TS files, cut at keyframes| SPOOL[(Recordings folder<br/>spool)]
    FF -->|progress, file list| SUP[Supervisor<br/>times, gaps]
    SUP --> FIN[Finaliser<br/>validate, SHA-256, read-only]
    FIN --> LOG[(Recording log<br/>SQLite + hash chain)]
    SPOOL --> INT[Integrity worker<br/>per-picture hashes,<br/>rolling audit]
    INT --> LOG
    SPOOL --> ARC[Archive copier<br/>copy, read back, compare]
    ARC --> AD[(Archive drive<br/>originals, index,<br/>SHA256SUMS, journal,<br/>log fingerprints)]
    ARC --> LOG
    SPOOL --> EXP[Review export<br/>copy originals,<br/>MP4 remux, lists]
    EXP --> RD[(Review drive<br/>originals, MP4,<br/>SHA256SUMS, manifests,<br/>summary, custody form,<br/>log fingerprint)]
    EXP --> LOG
    LOG --> RET[Retention<br/>removes local originals<br/>only when archived]
    RET --> SPOOL
```

Step by step:
1. **Acquisition.** FFmpeg connects to the camera (RTSP over TCP) and writes the stream into MPEG-TS files of a
   set length (default one hour), cut at the next keyframe. The video is stream-copied; the coded pictures are
   not changed. Sound, when switched on (off by default), is converted from G.711 to AAC.
2. **Timing.** The supervisor reads FFmpeg's progress. It anchors each run to the computer's clock and assigns
   each file a UTC start and end: the computer's receipt time, with drift correction (docs/03 §4). Every
   interval without footage becomes a gap row with a reason.
3. **Sealing.** When FFmpeg closes a file, the finaliser checks it (packets, duration, damage), computes its
   SHA-256, makes it read-only and writes a sealed row. Each protected row goes into the hash chain.
4. **Content hashing.** Later, a low-priority worker decodes each file, writes a per-picture SHA-256 list
   (sidecar) and a content hash. Every day it re-hashes every stored original (the rolling audit).
5. **Archive.** The copier copies each sealed file and its sidecar to the archive drive, reads them back and
   compares them with the sealed SHA-256, then records the copy as VERIFIED. It keeps on the drive an index,
   a SHA256SUMS list, a verified-copies journal and a log of recording-log fingerprints.
6. **Review export.** On an operator's request, the original files and MP4 copies (a remux of the same video)
   go to a review drive, with SHA256SUMS, manifests, a summary, a README and a chain-of-custody form. The hashes
   of the lists are recorded in the log.
7. **Retention** (switched on by first-run setup). A local original is removed only when it is sealed, old enough and has its
   verified archive copies on drives that have left the computer. Each removal is logged.
8. **Verification.** `ledger verify` (Sentinel) and `sentinel_verify.py` (independent) recompute the chain and
   compare it with the fingerprints saved on drives. Files are checked against their lists with any SHA-256
   tool.

## 4. Trust boundaries

| Boundary | What crosses it | What protects it | What does not |
|---|---|---|---|
| Camera to computer | RTSP/RTP stream | Nothing cryptographic. RTSP over TCP on a local network; the camera account is view-only | The camera's own integrity; a device posing as the camera |
| FFmpeg to the recorder | files, progress | the finaliser's checks; per-picture hashes; known-answer self-test of the picture hash | the seconds between FFmpeg closing a file and its SHA-256 |
| Recordings folder and recording log on the computer | everything | Windows permissions (with the services installed): SYSTEM, Administrators and the service only; read-only files; the hash chain | an administrator, or the signed-in user when the services are not installed (G3); the chain has no key |
| Computer to archive and review drives | copies, lists, fingerprints | read-back comparison; SHA256SUMS; fingerprints of the log | the lists themselves (not covered by any list on the drive); someone with the drive and the computer |
| The examiner's check | drives, a copy of the log | Sentinel's verify, the independent verifier, standard SHA-256 tools | a log rebuilt before any fingerprint left the computer |

## 5. Configuration that affects evidence

| Setting | Default | Effect |
|---|---|---|
| `[camera] include_audio` | off | sound recorded, converted to AAC (logged when on) |
| `[recording] segment_seconds` | 3600 | file length |
| `[schedule]`, `[motion]` | none | planned pauses: recorded as planned gaps |
| `[retention] enabled` | off in the code; **on** after first-run setup (owner decision 2026-11-10) | local originals removed once archived |
| `[archive] day_clock` | off | a date-and-time caption for viewing, drawn by the player; never changes a recording |
| `[service] time_reference_server` | none | measures the computer's clock offset |
| `[service] audit_period_hours` | 24 | every original re-hashed within this period |
| `development_source` | false | allows a test source; raises the permanent alert Z-001 ("not evidence") |

Every start writes the SHA-256 of the configuration file into the recording log (`service_start`). A change of
configuration is logged as `config_changed`.
