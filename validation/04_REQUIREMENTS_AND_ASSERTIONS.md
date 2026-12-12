# Sentinel 0.3.33: forensic functional requirements and test assertions

Structure follows the CFTT General Test Methodology v1.9:
* requirements are grouped by function;
* each requirement is broken into test assertions, each "an independent, complete, testable statement" (§3.3);
* each assertion is realised by one or more test cases.

Each requirement cites the claim it supports (03_FORENSIC_CLAIMS.md) and the published guidance it answers
(02_STANDARDS_REGISTER.md). The status of each assertion is in 05_TRACEABILITY.md.

Requirement types:
* **M** (mandatory): the tool must do this for the claim to hold;
* **O** (optional feature): applies only when the feature is used;
* **D** (disclosure): the tool or its documentation must state a limitation.

## FR-ACQ Acquisition

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-ACQ-01 | M | Video coded pictures received from the camera are stored without re-encoding. | CL-01 | STD-SWGDE-V-08, STD-CFTT-08 |
| FR-ACQ-02 | M | Every picture received while a file is being written is stored. | CL-01, CL-05 | STD-CFTT-08 |
| FR-ACQ-03 | M | No picture is stored twice, and pictures are stored in their received order. | CL-05 | STD-CFTT-08 |
| FR-ACQ-04 | D | Any audio conversion is disclosed, and audio is labelled derived wherever it is presented. | CL-11 | STD-SWGDE-A-01, A-02, Q-04 |
| FR-ACQ-05 | M | The recorder never changes camera settings or the camera clock. | CL-04 | STD-CFTT-14, STD-SWGDE-V-06, STD-OSAC-02 |

Assertions:
* **A-ACQ-01:** each stored picture, decoded, is identical to the corresponding source picture (equal per-picture SHA-256).
* **A-ACQ-02:** within one run, the sequence of stored pictures has no missing source picture between its first and last.
* **A-ACQ-03:** across consecutive files of a run, the first picture of a file follows the last picture of the previous file, with none lost and none repeated.
* **A-ACQ-04:** no source picture appears more than once in the stored files.
* **A-ACQ-05:** the stored audio's measured fidelity is reported (offset, SNR, missing samples). Every place that presents audio says it is converted.
* **A-ACQ-06:** the recorder sends no command that changes camera configuration. Its camera requests are read-only: RTSP DESCRIBE/SETUP/PLAY, and ONVIF probe gets only on request.

## FR-INT Integrity of stored files

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-INT-01 | M | Each sealed file's SHA-256 and size are recorded and equal those of the file. | CL-02 | STD-SWGDE-Q-03, STD-CFTT-15 |
| FR-INT-02 | M | A change to a sealed file is detected and reported. | CL-02 | STD-CFTT-11 |
| FR-INT-03 | M | Each sealed file's per-picture hash list is correct and localises a changed picture. | CL-03 | STD-CFTT-12, STD-NIST-03 |
| FR-INT-04 | M | The SHA-256 implementation gives the published answers (known-answer test) before recording. | CL-14 | STD-SWGDE-Q-12, STD-CRYPTO-01 |
| FR-INT-05 | M | Sealed files are read-only and are re-hashed periodically (rolling audit). | CL-02 | STD-SWGDE-V-03 |

Assertions:
* **A-INT-01:** the logged SHA-256 equals the SHA-256 computed by an independent implementation (Windows `Get-FileHash`, `certutil`).
* **A-INT-02:** a one-bit change, and a same-size change, are reported by `ledger verify --check-files`, by the rolling audit and by the independent verifier.
* **A-INT-03:** the per-picture hashes equal hashes of independently generated reference pictures.
* **A-INT-04:** a changed picture is reported by picture index.
* **A-INT-05:** a wrong SHA-256, canonical-JSON, chain-hash, Ed25519 or picture-hash implementation fails its known-answer test, and the recorder then does not record.

## FR-TIME Time

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-TIME-01 | M | Each file's UTC times are the computer's receipt times, within the documented estimation error. | CL-04 | STD-CFTT-13 |
| FR-TIME-02 | M | Clock steps and corrections the recorder cannot follow are flagged on the affected files. | CL-04 | STD-CFTT-13 |
| FR-TIME-03 | M | The computer's clock state (synchronised, source, offset when measured) is recorded. | CL-04 | STD-SWGDE-V-06, STD-OSAC-02 |
| FR-TIME-04 | D | The documentation states that times are receipt times on the computer's clock, and how to state their uncertainty. | CL-04 | STD-SWGDE-V-06 |

Assertions:
* **A-TIME-01:** for a source with known send times, every stored picture's assigned time is within ±0.5 s of its send time, or the file is flagged.
* **A-TIME-02:** a wall-clock step during recording is flagged (`clock_anomaly`) on the affected run and files.
* **A-TIME-03:** clock observations record the synchronisation state truthfully. A free-running or local clock is recorded as not synchronised.

## FR-CONT Completeness and continuity

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-CONT-01 | M | Every interval without stored footage is recorded as a gap with a reason. | CL-05 | STD-CFTT-09 |
| FR-CONT-02 | M | No gap overlaps stored footage, and no footage is shown where there was none. | CL-05 | STD-CFTT-08 |
| FR-CONT-03 | M | Planned pauses (schedule, motion standby) are labelled as planned; outages as outages. | CL-05 | STD-CFTT-13 |
| FR-CONT-04 | M | Interrupted, damaged and clock-anomalous files are flagged. | CL-05 | STD-CFTT-09 |

Assertions:
* **A-CONT-01:** a source outage produces a gap covering it, with a non-planned reason.
* **A-CONT-02:** no gap overlaps a stored file by more than 0.5 s. No gap ends before it starts unless it is flagged as a clock problem.
* **A-CONT-03:** the stored pictures plus the recorded gaps account for the whole recording interval.

## FR-LOG Recording log

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-LOG-01 | M | Every protected row is entered in a SHA-256 hash chain whose format is published (docs/12). | CL-06 | STD-NIST-01, STD-SWGDE-V-09 |
| FR-LOG-02 | M | A change, deletion, reordering or truncation of the chain or of a protected row is reported. | CL-06 | STD-CFTT-11 |
| FR-LOG-03 | M | Verification against a fingerprint copied off the computer reports a log that does not match it as ALTERED or NOT CONFIRMED, never INTACT. | CL-06 | STD-NIST-02 |
| FR-LOG-04 | D | The limits of a key-less chain are stated: a full rebuild is detectable only against an external fingerprint. | CL-06 | STD-NIST-02, STD-SWGDE-V-04 |
| FR-LOG-05 | M | The chain can be recomputed by an examiner from the specification, without Sentinel's code. | CL-06 | STD-SWGDE-V-02 |

Assertions:
* **A-LOG-01:** each of the tampering cases in 06_TEST_PLAN.md gives its documented verdict, in Sentinel and in the independent verifier.
* **A-LOG-02:** a chain rebuilt without an external fingerprint verifies INTACT. This is the documented limitation, demonstrated.
* **A-LOG-03:** a chain rebuilt after a fingerprint left the computer verifies ALTERED or NOT CONFIRMED against that fingerprint.
* **A-LOG-04:** entry hashes recomputed with standard tools (SQLite plus `Get-FileHash` or .NET SHA256) equal the stored ones.

## FR-COPY Archive copies

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-COPY-01 | M | A copy is counted as verified only after it is read back from the drive and equals the sealed SHA-256. | CL-07 | STD-SWGDE-V-03 |
| FR-COPY-02 | M | Write or read-back errors, and a full drive, are reported to the user. | CL-07 | STD-CFTT-10 |
| FR-COPY-03 | M | The drive's lists match its files, so the office check passes for a genuine drive and fails for a manipulated one. | CL-07 | STD-SWGDE-V-03 |
| FR-COPY-04 | M | Local originals are removed only when their verified copies are on drives that have left. | CL-12 | STD-SWGDE-V-01 |

Assertions:
* **A-COPY-01:** injected corruption of a copy is never recorded as VERIFIED.
* **A-COPY-02:** the independent verifier reports each manipulation of an archive drive in the test plan, and reports a genuine drive CONSISTENT.
* **A-COPY-03:** in the missed-scan scenario, no local original is removed.

## FR-EXP Review export and custody

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-EXP-01 | M | Every exported file is listed with its SHA-256, and each original's SHA-256 equals its sealed value. | CL-08 | STD-SWGDE-V-01, V-03 |
| FR-EXP-02 | M | Derived files (MP4, AAC audio) are labelled derived and linked to their original. | CL-08, CL-11 | STD-SWGDE-V-01, A-02 |
| FR-EXP-03 | M | The hashes of the lists are recorded in the log, and on the custody form. | CL-08, CL-09 | STD-NIST-01 |
| FR-EXP-04 | D | The documentation states that the lists themselves are not covered by any list on the drive. | CL-08 | STD-NIST-01 |

Assertions:
* **A-EXP-01:** every single-file manipulation (missing, added, changed, renamed, truncated, duplicated) is reported.
* **A-EXP-02:** a consistent rewrite of a file, SHA256SUMS.txt and the manifest is detected against the log's `export_complete` hashes and against the custody form.
* **A-EXP-03:** a custody form whose stated values disagree with the drive is reported.

## FR-PROV Provenance

| ID | Type | Requirement | Claim | Reference |
|---|---|---|---|---|
| FR-PROV-01 | M | The software version, the FFmpeg version and the SHA-256 of the FFmpeg/FFprobe binaries used are recorded for every recording period. | CL-10 | STD-SWGDE-V-11, STD-CFTT-13 |
| FR-PROV-02 | M | The program files can be checked against the build manifest. | CL-10 | STD-CFTT-13 |
| FR-PROV-03 | M | Updates are accepted only with a valid Ed25519 signature. | CL-13 | STD-CRYPTO-02, 03 |

Assertions:
* **A-PROV-01:** the logged binary hashes equal `Get-FileHash` of the binaries that ran.
* **A-PROV-02:** `about --verify` reports a changed program file.
* **A-PROV-03:** an update file with a changed byte or signature is refused, and the RFC 8032 vector verifies.

## FR-DISC Disclosures

| ID | Requirement | Where it is met |
|---|---|---|
| FR-DISC-01 | Sentinel is not described as validated, certified, compliant or approved. | all documents; checked by review |
| FR-DISC-02 | Every known limitation that affects a claim is listed with the claim. | 03_FORENSIC_CLAIMS.md, 10_LIMITATIONS_AND_FINDINGS.md |
| FR-DISC-03 | Findings that affect evidence made by earlier versions are listed. | 09_HISTORICAL_IMPACT.md |
