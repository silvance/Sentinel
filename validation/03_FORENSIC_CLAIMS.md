# Sentinel 0.3.33: specification of forensic claims

Version-specific: Sentinel 0.3.33, source commit dc33229 (`hardening/2026-12-11`). A claim stated here is
supported by this version only. It is not supported by any earlier version unless the historical impact
assessment (09_HISTORICAL_IMPACT.md) says so.

This document states what Sentinel claims, under which assumptions, how each claim can be tested, and when it
no longer holds. It is the developer's statement of claims. It is not a validation; nothing here has been
evaluated by an independent laboratory. Requirement and standard references (STD-…) are in
02_STANDARDS_REGISTER.md. Requirement IDs (FR-…) and their test status are in 05_TRACEABILITY.md.

## 1. Terms, and what each kind of claim can and cannot show

These terms are used narrowly. A claim of one kind never implies another.

| Term | Meaning here | Example of what it does NOT imply |
|---|---|---|
| **File integrity** | The bytes of a file equal the bytes that a reference hash was computed from. | That the bytes are what the camera sent, or are true. |
| **Content integrity** | The decoded pictures of a file equal those a reference per-picture hash list was computed from (independent of container). | That the pictures show what happened, or that the audio is unchanged. |
| **Accuracy (fidelity)** | What is stored equals what the source delivered: bit-exact for video (stream copy); measured and bounded for anything converted (audio). | That the camera's own encoding is faithful to the scene. |
| **Completeness** | Every unit the source delivered while recording is stored, and every interval without stored footage is recorded as a gap with a reason. | That the camera delivered everything it saw, or that nothing happened in a gap. |
| **Time accuracy** | The UTC time assigned to footage is the recording computer's receipt time, within a stated uncertainty. | Capture time, or the camera's on-screen clock. |
| **Provenance** | The record names the camera, the recorder software (version and binary SHA-256), and the run that produced each file. | That the named camera is physically the one at the scene. |
| **Tamper evidence (recording log)** | A change to the recording log after a fingerprint of it was copied off the computer is detectable against that copy. | That the log was never changed before the first copy left, or that whoever controls the computer cannot rewrite it unnoticed. |
| **Authenticity** | NOT CLAIMED. Sentinel does not establish that footage depicts real events or comes from a particular device; there is no key and no signature on recordings. | — |
| **Chain of custody** | Sentinel provides records that support custody (hashes, times, operator, fingerprints, a pre-filled form). Custody itself is a human process; Sentinel does not establish it. | That a drive was in anyone's control at any time. |

**A matching SHA-256 shows only that the data equals the data the reference hash was computed from.** It says
nothing about where the reference came from. Every claim below names its reference hash and where that
reference is kept.

## 2. Scope

In scope, for this version, on Windows 10/11 x64 as delivered (program folder from the signed update file, the
bundled FFmpeg n9.0.2):
* recording;
* sealing;
* the recording log;
* archive copying;
* local retention;
* review export;
* the chain-of-custody form;
* self-tests;
* signed updates;
* the independent verifier.

Out of scope:
* the camera (its clock, encoder, firmware, configuration);
* the network between camera and computer;
* Linux builds;
* live viewing;
* the optional date-and-time caption for viewing (off by default; an organisational decision is pending);
* the examiner's processing of exported media;
* physical security of the computer and drives.

## 3. Claims

Each claim lists:
* **Function**, and the code that implements it;
* **Assumes**: conditions the claim depends on;
* **Expected**: behaviour;
* **Limits**: known limitations;
* **Not supported when**: conditions under which the claim no longer holds;
* **Accept**: objective acceptance criteria;
* **Evidence**: what substantiates it independently.

### CL-01 Video is stored without re-encoding (accuracy)
* **Function:** the camera's video elementary stream is copied into MPEG-TS files (`-c:v copy`).
  `recorder/ffmpeg_cmd.py`.
* **Assumes:** the camera's stream is H.264 or H.265 in RTP; FFmpeg's demuxer and muxer do not alter coded
  pictures.
* **Expected:** every coded picture received is written unchanged. Decoding a stored file gives pictures
  identical to decoding the source.
* **Limits:**
  * The container is repackaged (RTP to MPEG-TS), so packet timing and container metadata are not the camera's.
  * The network stream may be lower quality than the camera's internal recording (STD-SWGDE-V-07).
  * Pictures damaged in transit are stored as received.
* **Not supported when:**
  * the camera sends a codec other than H.264/H.265;
  * `development_source` is used (alert Z-001);
  * the configuration is changed to transcode (not offered).
* **Accept:** for a reference stream with known decoded pictures, every stored picture decodes to exactly the
  reference picture (per-picture SHA-256 equal) for all pictures between the first and last stored picture of
  each run, apart from pictures lost while no file was being written, which must be inside a recorded gap
  (CL-05).
* **Evidence:** ground-truth test TC-VID (validation/tests/video), following the SWGDE stream-copy verification
  method (STD-SWGDE-V-08: per-picture hash comparison between source and stored file).

### CL-02 Each stored file's bytes are sealed (file integrity)
* **Function:** at sealing, SHA-256 and size of the file are recorded in the recording log, and the file is
  made read-only. `recorder/finalizer.py`, `hashing.py`.
* **Assumes:** SHA-256 is correctly implemented (start-up known-answer test, FIPS 180-4 vectors), and the file
  is not changed between closing and hashing.
* **Expected:** recomputing the file's SHA-256 with any correct implementation gives the logged value, as long
  as the file is unchanged.
* **Limits:**
  * The window between FFmpeg closing the file and the hash is not covered (seconds).
  * Read-only is a file attribute, not protection against an administrator.
* **Not supported when:** the known-answer self-test failed (the recorder then refuses to record).
* **Accept:** logged SHA-256 equals the SHA-256 computed by an independent implementation (Windows
  `Get-FileHash`/`certutil`) for 100 % of sealed files; a one-bit change is detected 100 %.
* **Evidence:** TC-INT (validation/tests/integrity); self-test report; CFTT hash-tool assertions by analogy
  (STD-CFTT-15).

### CL-03 Each stored file's pictures are sealed (content integrity, localisation)
* **Function:** a per-decoded-picture SHA-256 list (sidecar) and a content SHA-256 over it.
  `media/videohash.py`, `recorder/integrity.py`.
* **Assumes:**
  * FFmpeg's decoder is bit-exact for conforming streams (H.264/H.265 decoding is specified bit-exactly);
  * the decoder output pixel format is recorded in the method string.
* **Expected:** recomputing the list from the file reproduces it. A change to a picture is localised to that
  picture. An MP4 remux of the same stream gives the same content SHA-256.
* **Limits:**
  * Error concealment of damaged streams may differ between decoder versions.
  * The content hash is computed later, by a background worker; until then only CL-02 protects the file.
* **Not supported when:**
  * the stream is damaged (see V-002);
  * a different decoder or pixel format is used to recompute it.
* **Accept:** the per-picture hashes equal hashes computed from the known reference pictures (generated
  independently, not by FFmpeg), for every picture.
* **Evidence:** TC-VID (ground truth); start-up self-test `picture_hash`; independent verifier `frames`
  (consistency only: same decoder).

### CL-04 The time assigned to footage is the computer's receipt time (time accuracy)
* **Function:** each file gets UTC start and end times, derived from the run anchor and the stream time with
  drift correction. `recorder/timebase.py`, docs/03 §4.
* **Assumes:**
  * the computer's clock is correct (synchronised, or its offset measured: clock observations);
  * camera-to-computer latency is small and stable.
* **Expected:** the assigned time of a picture is the time the computer received it, within the recorder's
  estimation error.
* **Limits:**
  * Not the capture time.
  * The latency is not corrected (unmeasured; estimated at 0.2–1 s for H.264 IP cameras).
  * The estimation error was measured in simulation and in end-to-end tests on loopback only.
  * On the deployment computer the clock is not synchronised (gap G1).
* **Not supported when:**
  * the computer's clock is wrong and its offset was not measured;
  * a clock step occurs (flagged `clock_anomaly`);
  * a segment carries `time_correction_limited` (flagged; the time is held, not corrected).
* **Deployment note (field laptop, stated by the owner on 2026-12-11):**
  * The recording computer is air-gapped and serves its own free-running clock to the camera (NTP). It has no
    outside time source; it was last on a network at an unknown time.
  * Sentinel therefore reports the clock as not synchronised (T-002), which is correct.
  * The camera's on-screen clock follows the computer's clock, so it corroborates consistency between picture
    and log, not accuracy against UTC (a common-mode error is invisible to that comparison).
  * Under these conditions CL-04 is supported only as "PC time", with the offset from UTC known only between
    documented reference-clock checks. Such checks are recorded as Notes in the recording log (docs/03 §4.5 step
    5), and the measured drift between them is the stated uncertainty. Without such checks, the offset from UTC
    is unknown and must be stated as unknown.
* **Accept:** for a source whose emission time of every picture is known on the same computer's clock, the
  assigned time of each picture is within ±0.5 s of its emission time (docs/03 §4.5: "the tests assert ±0.5
  s"); every exceedance is either flagged on the file or is a FAIL. This tests the recorder's timing against
  the computer's own clock only; the computer's offset from UTC is a deployment matter, outside this test.
* **Evidence:** TC-TIME (validation/tests/video); clock observations in the log; the self-test's "recording
  times" check (coarse).

### CL-05 Interruptions are recorded, never presented as footage (completeness, continuity)
* **Function:** every interval without stored footage between runs is a gap row with a reason. Interruptions
  inside a file are within-segment gaps. Interrupted, damaged and clock-anomalous files are flagged.
  `db.py`, `recorder/supervisor.py`, `recorder/finalizer.py`.
* **Assumes:** the recorder process runs; a gap's start and end are known to the recorder.
* **Expected:**
  * no stored file overlaps a gap;
  * consecutive files of a run are contiguous;
  * an outage of the source produces a gap covering it, with a camera-related reason;
  * planned pauses (schedule, motion) are labelled as planned.
* **Limits:**
  * A gap that ends before it starts (clock step) is flagged, not corrected.
  * Pictures lost inside the camera are invisible to the recorder.
  * Motion standby is a planned gap.
* **Not supported when:**
  * the recorder was not running (the gap is then reconstructed from the last sign of life, reason
    `recorder_not_running`);
  * in versions before 0.3.32, a planned-gap reason could cover footage (see 09_HISTORICAL_IMPACT.md).
* **Accept:**
  * for a reference stream with an outage, the stored pictures plus the recorded gaps account for the whole
    recording interval;
  * no stored picture is duplicated;
  * no gap overlaps stored footage by more than 0.5 s;
  * the outage is covered by a gap with a non-planned reason.
* **Evidence:** TC-VID completeness cases; self-test "camera-off time is a gap" and "no gap over footage".

### CL-06 The recording log is tamper-evident against fingerprints copied off the computer
* **Function:**
  * every protected row is entered in a SHA-256 hash chain (format 1, docs/12);
  * fingerprints (chain heads) are written to archive drives, review exports, diagnostic reports and the
    custody form;
  * `ledger verify` and the independent verifier recompute the chain and compare.
* **Assumes:** at least one fingerprint left the computer AFTER the entries in question were written, and was
  kept where the person who controls the computer cannot change it (STD-NIST-01).
* **Expected:**
  * a change, deletion, reordering or truncation of chain entries is reported ALTERED;
  * a log rebuilt from its first entry is reported ALTERED against a drive fingerprint of it, or NOT
    CONFIRMED;
  * a row changed after its entry was written is reported ALTERED.
* **Limits:**
  * The chain has no key. Anyone who can write the database can rebuild a consistent chain; this is detectable
    ONLY against a fingerprint copied off the computer before the rebuild.
  * Changes before the first such copy, and rule-conforming entries appended after the last copy, are not
    detectable.
  * It is not a signature and gives no attribution (STD-SWGDE-V-04).
* **Not supported when:**
  * no fingerprint has left the computer;
  * the fingerprints were kept where the same person could change them;
  * the log was rebuilt and no older external fingerprint exists.
* **Accept:** each tampering case in 06_TEST_PLAN.md gives the documented verdict, in Sentinel and in the
  independent verifier, and the verdict is ALTERED or NOT CONFIRMED (never INTACT) whenever an external
  fingerprint contradicts the log.
* **Evidence:** TC-LOG (validation/tests/integrity); independent verifier tests; chain recomputation with
  standard tools (TC-LOG-std).

### CL-07 Archive copies are verified before they count (copy integrity)
* **Function:** each file copied to an archive drive is read back from the drive and compared with the sealed
  SHA-256 before the copy is recorded as VERIFIED. The drive's index, SHA256SUMS and journal list the copies.
  `archive/worker.py`.
* **Assumes:** the read-back reaches the drive, not only a cache. The copier asks the operating system to bypass
  it; on Linux the fallback is not proven.
* **Expected:**
  * a copy whose bytes differ is never VERIFIED;
  * the drive's lists match the files on it;
  * the office check finds every listed file present and unchanged.
* **Limits:**
  * An index can lag the files until the copier writes it (it does so at attach, swap and stop).
  * Drives used with 0.3.28 or earlier and never swapped can carry an index listing nothing; the journal lists
    them.
* **Accept:** 100 % of VERIFIED copies have the sealed SHA-256 on the drive; injected write corruption is never
  VERIFIED; the independent verifier's drive check is CONSISTENT for genuine drives and ALTERED for each
  manipulation in the test plan.
* **Evidence:** existing archive tests; TC-INT drive cases; independent verifier.

### CL-08 Review exports carry their own verification data (export integrity)
* **Function:**
  * SHA256SUMS.txt, Export_Manifest.json/.csv, a summary and a README on the drive;
  * the SHA-256 of SHA256SUMS and of the manifest recorded in the log (`export_complete`);
  * originals copied unchanged, with their sealed SHA-256 in the manifest.
* **Assumes:** the drive is checked against the log's recorded hashes, or against the custody form, by someone
  independent of whoever could have changed the drive.
* **Expected:**
  * every file listed is present with its listed SHA-256;
  * an original's SHA-256 equals its sealed value;
  * a derived MP4 is labelled derived and linked to its original by content SHA-256.
* **Limits:**
  * SHA256SUMS.txt and the manifests are not covered by any list on the drive. Someone who changes a file and
    rewrites SHA256SUMS and the manifest consistently is detected only against the log's `export_complete`
    hashes, the custody form, or (for an MP4) by recomputing its content hash against its original.
* **Accept:**
  * a genuine export verifies CONSISTENT in both implementations;
  * every single-file manipulation is detected;
  * a consistent rewrite of the lists is detected against the recorded list hash or the custody form.
* **Evidence:** TC-EXP (validation/tests/integrity).

### CL-09 The chain-of-custody form states what the drive held when made (custody support)
* **Function:** a pre-filled printable form at the top of each review drive: batch, camera, operator, time
  span, file count, the SHA-256 of SHA256SUMS.txt, the recording-log fingerprint, and blank hand-over blocks.
  `export/manifest.py`.
* **Assumes:** the form is printed or its hash recorded when the drive changes hands.
* **Expected:** the SHA-256 written on the form equals that of SHA256SUMS.txt on the drive while the export is
  unchanged.
* **Limits:**
  * The form's own bytes are not protected (it is in no list).
  * It records nothing after it is made; the hand-overs are written by hand.
  * An agency may use its own form.
* **Accept:** the form's stated values equal the drive's and the log's values; the independent verifier reports
  a form that disagrees.
* **Evidence:** TC-EXP custody cases; verifier test `test_the_custody_form_is_checked_against_the_drive_not_ignored`.

### CL-10 The software that made the recordings is identified (provenance)
* **Function:** each run records the Sentinel version, the FFmpeg version and the host. Each start records the
  SHA-256 of the FFmpeg and FFprobe used (event `self_test`). The build manifest lists the SHA-256 of every
  program file (`about --verify`).
* **Assumes:** the recording log is genuine (CL-06).
* **Expected:** the logged FFmpeg SHA-256 equals the SHA-256 of the binary that ran; a bundled binary that
  differs from the manifest stops the recorder.
* **Limits:** versions before 0.3.33 log the version string only, not the binary's hash.
* **Accept:** the logged hashes equal hashes computed independently (`Get-FileHash`) of the binaries used.
* **Evidence:** TC-PROV.

### CL-11 Audio, when switched on, is a derived copy (accuracy: measured, not claimed exact)
* **Function:** the camera's audio is converted to AAC in the MPEG-TS file. `recorder/ffmpeg_cmd.py`,
  `recorder/audio.py`.
* **Deployment note (stated by the owner on 2026-12-11, from the camera firmware):**
  * The deployed camera is a custom ESP32-P4 device ("SentinelCam" firmware 0.17.0, INMP441 microphone). By
    default it sends uncompressed 16-bit PCM at 16 kHz (RTP `L16/16000/1`); G.711 at 8 kHz is an option.
  * With the default, the audio Sentinel receives is lossless, and Sentinel's AAC conversion is the only lossy
    step between the camera and the stored file. The firmware's own processing (48 kHz to 16 kHz, gain,
    limiter, optional noise reduction) comes before that and is outside Sentinel's scope.
  * The field office's primary interest is the audio. This makes CL-11 the claim with the largest gap between
    what is needed and what this version provides.
* **Claim:** only that the AAC track is a lossy derived copy of the camera's audio, aligned with the video to
  within a measured offset. Sentinel does NOT claim that the stored audio equals the camera's audio, and the
  picture hashes do not cover audio.
* **Limits:**
  * The camera's original audio is not kept (gap G2), contrary to SWGDE audio guidance (STD-SWGDE-A-01/02).
  * Native audio is being developed separately (branch `feature/native-audio`) and is not part of this
    version.
* **Accept:** fidelity is MEASURED and reported against a known reference (offset, signal-to-noise ratio,
  missing or extra samples, drift, audio-to-video offset). There is no pass threshold for exactness, because
  none is claimed. The measured values must be disclosed with every audio claim.
* **Evidence:** TC-AUD (validation/tests/audio).

### CL-12 Local recordings are removed only when preserved elsewhere (retention safety)
* **Function:** retention removes a local original only when it is sealed, old enough, and
  has the required verified archive copies on drives that have left the computer; each removal is logged.
  `retention/manager.py`.
* **Default:** off in the code, but first-run setup switches it on (owner decision 2026-11-10), so a computer
  set up with Sentinel normally has it on.
* **Expected:** no local original is removed while its only verified copy is on a drive that is still
  connected or whose presence is uncertain.
* **Limits:**
  * A drive invisible to the computer for 5 minutes or more counts as gone.
  * In 0.3.32 and earlier, one missed scan sufficed (09_HISTORICAL_IMPACT.md).
* **Accept:** the unit and integration cases in the hardening package A pass; no removal happens in the
  missed-scan scenario.
* **Evidence:** tests/unit/test_hardening_2026_12_11_archive.py; existing retention tests.

### CL-13 Updates are authentic and fail safe
* **Function:** update files are signed with Ed25519 (RFC 8032; FIPS 186-5) and checked before anything is
  changed. A new version that fails its check or cannot start is replaced by the previous one.
  `update/`.
* **Limits:**
  * The cryptographic modules are not FIPS 140-3 validated (CMVP).
  * The signing key is held by the developer.
* **Accept:** the RFC 8032 test vector verifies; changed messages or signatures are refused; the rollback test
  in Windows PowerShell passes.
* **Evidence:** start-up self-test `ed25519`; tests/unit/test_update_*.py; test_review_2026_12_10.py.

### CL-14 Self-tests detect a broken hashing implementation before recording
* **Function:** known-answer tests at every recorder start and in `Sentinel.exe self-test`. `selftest.py`,
  `selftest_run.py`.
* **Limits:**
  * A known-answer test detects implementations that give wrong answers for the test inputs; it cannot prove
    correctness for all inputs.
  * The self-test's recording uses a loopback test source, not the camera.
* **Accept:** each known-answer test fails when its implementation is replaced by a wrong one (tested); the
  recorder does not record after a failure (tested).
* **Evidence:** tests/unit/test_selftest.py; tests/integration/test_self_test_command.py.

## 4. Assumptions common to all claims

1. The program folder is the one built and signed by the developer (`about --verify` OK). Installs from
   0.3.18 to 0.3.28 were made without a signature check (gap G5).
2. The Windows services are installed, so only SYSTEM, Administrators and the service can change the
   recordings and the log. On the deployment laptop they are not yet installed (gap G3): until then the
   signed-in user can change them.
3. The computer's clock is synchronised or its offset is measured (gap G1).
4. At least one recording-log fingerprint leaves the computer regularly, by archive drive swap, review
   export, custody form or diagnostic report, and is kept by someone else.

## 5. What Sentinel does not claim

* Not "validated", "certified", "approved" or "compliant" with any standard, programme or laboratory.
* Not authenticity of the content, nor identity of the camera.
* Not tamper-proof: tamper-evident only, against fingerprints copied off the computer (CL-06).
* Not lossless audio, and not "identical to the camera's internal recording".
* Not capture time: receipt time.
* Not an error rate of zero.
