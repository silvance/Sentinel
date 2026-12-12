# Sentinel 0.3.33: validation-readiness report

Candidate:
* Sentinel 0.3.33, source commit dc33229;
* build 2026-12-12T05:21:31Z, 1,172 files, build manifest SHA-256 `22e0a49c…420aeb`;
* signed update file SHA-256 `49dc6439…2c2754` (`results/inventory/build-identification.json`).

Assessment: 2026-12-11/12. It was carried out by the developer's assistant (an AI model) for the developer. **It is
not an independent evaluation, and Sentinel is not validated, certified, approved or compliant with any
standard.** The purpose is to make the tool's capabilities, deficiencies and limitations measurable, so that an
independent laboratory can decide what to evaluate.

## 1. What was done

* **Baseline.** The six hardening packages were integrated. The full automated suite on dc33229: 2018 passed, 0
  failed (`results/baseline/`). An upgrade test from the field laptop's version 0.3.28 passed 11/11. The built
  program's self-test passed 21/21 (`results/selftest/`).
* **Standards.** A register of about 60 requirements from CFTT, SWGDE, OSAC, NIST, FIPS and the RFCs, each marked
  applicable, partly applicable or out of scope. The key citations were re-checked against the source texts
  (`02_STANDARDS_REGISTER.md`). No public description of DC3's tool-evaluation requirements was found.
* **Claims and requirements.** 14 version-specific claims with acceptance criteria fixed before testing (03). 41
  test assertions in the CFTT structure (04).
* **Ground-truth testing.** Reference data generated independently of the tool:
  * video: 18 recordings, 16,032 pictures;
  * audio: L16 16 kHz as the deployed camera sends it, plus G.711;
  * integrity: Windows' own SHA-256 implementations, and 28 recording-log tampering cases;
  * 27 drive manipulations, 8 provenance cases.
* **Independence.** The verifier's independence was evaluated (`results/independence/`).
* **History.** The impact on earlier versions was assessed, with reproductions on 0.3.12, 0.3.13, 0.3.27, 0.3.28
  and 0.3.31, and examiner check scripts (09).
* **Re-checks.** Every reported failure was re-run once more by the coordinating assistant, and reproduced.
* **Traceability matrix:** 05. **Findings:** 10.

## 2. Final assessment

### 2.1 Claims adequately supported (within the stated scope and assumptions)

* **CL-02, file integrity.** Logged SHA-256 values equal those of Windows' independent implementations for every
  file tested, and every one-bit and same-size change was detected.
* **CL-06, recording-log tamper evidence, as checked by Sentinel itself.** All 28 tampering cases gave the
  documented verdict. A log that contradicts a fingerprint saved off the computer was never reported INTACT. The
  chain hashes are reproducible with standard tools. The stated key-less limit was demonstrated, not hidden.
* **CL-07 and CL-08, archive and export integrity on the drive,** for single-file manipulations, with the
  documented limit that a consistent rewrite is only visible against the log.
* **CL-09, the custody form's stated values,** checked against the drive.
* **CL-14, the self-tests.**
* **CL-01, stream copy of video, at the level of coded data.** Every coded picture received was stored byte for
  byte in all 18 runs.

### 2.2 Claims that need more testing, or do not hold as stated

* **CL-04, time.** It holds in normal operation on loopback (+0.068 to +0.127 s). It **fails under a camera
  freeze with the shipped timeouts** (F-VID-1). It has not been tested with the real camera, over a network, or
  over long runs, and the deployment clock's offset is unknown (G1).
* **CL-05, completeness.** **Fails** under the same fault (F-VID-1, F-VID-3).
* **CL-03, per-picture seal.** It is correct for what the decoder produces. But it **silently seals concealed
  pictures** after a freeze (F-VID-2).
* **CL-11, audio.** The fidelity is measured (SNR about 50 dB for L16 16 kHz, flat to 7.8 kHz, alignment and
  drift exact). But the **conversion is not disclosed** in the log or the export (F-AUD-3/4), and the camera's
  lossless sound is not kept (G2). For an audio-first deployment this is the weakest claim.
* **CL-10, provenance.** Partly: FFmpeg is identified by hash, Sentinel itself only by its version string
  (F-PROV-1).
* **CL-12 retention, CL-13 updates, the motion detector, the schedule.** Supported by the project's own tests
  only (self-consistency). They need ground-truth or hardware testing.
* **The independent verifier.** It does not implement six normative rules (F-LOG-1). It shares an author,
  libraries and the decoder with Sentinel.

### 2.3 Findings that would prevent a recommendation for external evaluation now

1. **F-VID-1**: recorder-caused loss, wrong times and a gap over footage under a realistic fault, with default
   settings.
2. **F-VID-2**: concealed pictures sealed without any flag.
3. **F-LOG-1**: the independent verifier disagrees with the specification in six cases.
4. **F-AUD-3/4**: the audio conversion not disclosed in the evidence. This is decisive for an audio-first
   deployment.
5. **The real camera path is untested.** All video tests used MPEG-TS over TCP; the deployed camera uses RTSP.
   An evaluation laboratory would test exactly that path first.

None of these needs new features: they are defects to fix (1–4), or tests to run (5). After the fixes, the same
ground-truth tests in this package can be re-run unchanged, because their acceptance criteria are already fixed.

### 2.4 Limitations that must be disclosed to an examiner

* Times are the computer's receipt times, not capture times. On the field laptop, the clock is free-running,
  so offset from UTC is unknown except between documented reference-clock checks (G1).
* The recording log is tamper-evident only against fingerprints that left the computer. It is not tamper-proof,
  and gives no attribution (key-less chain).
* The stored sound is a lossy copy made by the recorder (G2), and nothing in Sentinel vouches for its content
  beyond the file hash.
* Hashes are kept with the evidence; only copies that left the computer meet NIST IR 8387 §3.2.
* Without the Windows services (the field laptop today), the signed-in user controls the evidence (G3).
* The content hash covers pictures only, not sound or timing.
* The independent verifier is not independent of the developer.
* Earlier versions carry their own established defects (09). In particular, an INTACT result from 0.3.13–0.3.31
  is not a confirmation on its own (H-02), and no released version rejects the forged entries of H-03.
* The camera is custom-built; its firmware and processing must be documented separately.

### 2.5 Tests that need physical hardware or a separate Windows test environment

* **The real SentinelCam on a closed network:** RTSP/RTP video and L16 audio, its key-picture interval, its clock
  via NTP from the PC, faults (unplug, freeze, reboot).
* **A 72-hour soak on the deployment computer,** with one-hour files.
* **A separate Windows machine, elevated:**
  * Install / repair service, ACLs and owners;
  * `update recover`;
  * updates in a protected folder;
  * the administrator re-lock with a real UAC prompt and a real Windows lock.
* **The Sabrent dock with real archive drives:** copy, unplug, "not ready", Swap, Return, power loss.
* **The air-gapped clock:** reference-clock checks on site (docs/03 §4.5 step 5).
* **Python 3.8** for the independent verifier.
* **A second laboratory and operator,** for reproducibility (CFTT General Test Methodology §4).

### 2.6 Is Sentinel ready for independent evaluation within its defined scope?

**Not yet.**
* **The integrity core is ready to be evaluated:** file hashing, the recording log as Sentinel verifies it, and
  verified copies and exports. It is well supported and measurable with this package.
* **The recording function itself is not ready:** completeness and time under faults, and the per-picture seal
  after a freeze. Audio as the field office needs it is not ready either.
* The four blocking defects should be fixed and the real-camera tests run first. Then re-run this package's
  ground-truth tests on the new version, with the same criteria, before submission.
* If an evaluation of the integrity functions alone is wanted sooner, the scope can be narrowed to CL-02, CL-06,
  CL-07, CL-08 and CL-09. In that case the recording and audio claims must be stated as out of scope, not
  implied.
