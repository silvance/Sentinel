# Historical version impact: summary

The full analysis is in `results/history/REPORT.md`, with its reproductions, the examiner check scripts
(`tests/history/examiner_checks.py`, `build_identity_check.py`) and two appendices for the reviews of 2026-11-10
and 2026-11-12. This page lists what an examiner, or a lawyer, must know about evidence made with versions
before 0.3.33.

**A correction in a later version never corrects evidence, or log rows, made by an earlier one.** Every finding
below must be assessed against the version that made the evidence.

Statuses:
* **ESTABLISHED:** reproduced on that version.
* **HYPOTHETICAL:** the defective code is in that version, but the defect was not demonstrated.
* **UNKNOWN:** depends on facts about the deployment that are not available here.

## Findings that reach the field laptop's versions (0.3.27 / 0.3.28)

| ID | Defect | Affected versions | What it can mislead about | Status | Examiner check |
|---|---|---|---|---|---|
| H-01 | A change of gap reason written ahead of files still being sealed | before 0.3.0 – 0.3.31 | a "planned" gap over real footage; a negative gap flagged as a clock change | ESTABLISHED on 0.3.27 and 0.3.28 | X02, X03 |
| H-02 | A log rebuilt after alteration verified INTACT against its own drive | 0.3.13 – 0.3.31 | an INTACT result with the note "another recording log … earlier installation" is not a confirmation | ESTABLISHED on 0.3.13, 0.3.27, 0.3.28 (**reproduced**), 0.3.31 | re-verify with 0.3.33 and the independent verifier |
| H-03 | Forged appended entries accepted by verification (six kinds) | 0.3.0 – 0.3.32 (no released build has the fix) | an INTACT result does not exclude them | ESTABLISHED on 0.3.28 | re-verify with 0.3.33 |
| H-04 | A false "changed outside the recorder" when two programs write at once | ≤ 0.3.32 | a genuine log permanently reported ALTERED | ESTABLISHED on 0.3.28 | X10 |
| H-05 | Camera time-label leap: first file timed hours early, a gap logged inside it | before 0.3.0 – 0.3.27 (one leap ≥ 60 s fixed in 0.3.28; smaller or repeated leaps in no version) | times and a false gap | ESTABLISHED on 0.3.27 | X04 |
| H-06 | Files with missing pictures (holes up to 2 s) not flagged | ≤ 0.3.28 (fixed in 0.3.29, released in 0.3.30) | a file presented as complete | ESTABLISHED on 0.3.28 (5/5) | X05, then ffprobe |
| H-07 | The new-log step empties every camera's folder on a plugged-in archive drive | 0.3.27 – 0.3.31 | lost copies of another camera | as designed for drive B on the laptop; other cameras UNKNOWN | X13 |
| H-09 | An archive drive's index can lag its files | ≤ 0.3.32 | the office check of SHA256SUMS flags genuine copies | ESTABLISHED for 0.3.28 | `sentinel_verify.py drive` |
| H-10 | Retention can delete local originals whose only copy is on a drive still in the dock | ≤ 0.3.32 | originals deleted while the only copy was beside the laptop | HYPOTHETICAL; laptop UNKNOWN | X09 |
| H-13 | Motion defects fixed in 0.3.31 (restart drops the keep-recording timer, fail-safe stops early, a failing stream looks healthy, decoder delay, a dead detector reported only in motion periods) | ≤ 0.3.30 | starts of events not recorded; no trace of a dead detector | ESTABLISHED on 0.3.30; same code in 0.3.28; laptop UNKNOWN | X02, X11 |

Other rows (H-08, H-11, H-12, H-14 to H-20) are in the full report. They are hypothetical, or affect only
wording and log volume.

## Conditions on the field laptop that affect all its evidence

| Gap | Effect | What to do |
|---|---|---|
| G1: free-running clock, air-gapped, no reference | every time is "PC time, offset unknown" | **before anyone corrects the clock**, measure its offset against a trusted reference and keep that record; correcting it first destroys the only drift measurement that applies to the existing evidence |
| G2: sound converted to AAC | if sound was on, the camera's sound was not kept. With the SentinelCam, a lossless 16 kHz PCM source was replaced by a lossy copy, and the log does not say what the source was | label every sound track as a converted copy; check whether sound was on (X08, ffprobe) |
| G3: Windows services not installed | the signed-in user could change recordings and rebuild the log without administrator rights; combined with H-02 and H-03, the laptop's own INTACT results are uninformative | verify against fingerprints that left the laptop (drives at the office, review exports, custody forms, diagnostic reports) |
| G5: installs without a signature check (0.3.18–0.3.28) | the program's identity rests on the developer's release records | `build_identity_check.py` on a copy of the program folder |

## Facts that must be settled about the laptop

1. **Which camera recorded:** docs/03 §4.2.1 names a KTNC KNC-HMSS347 in November; the owner names the ESP32-P4
   SentinelCam. This decides whether H-05 applies and what the sound was before conversion.
2. **Whether sound was on.**
3. **Whether retention was on.** First-run setup in 0.3.27/0.3.28 switches it on (owner decision 2026-11-10), so
   unless it was switched off, it was on.
4. **Which versions wrote the set-aside earlier log.**

## Examiner procedure (on copies only)

1. Copy `sentinel.db` with its `-wal` and `-shm` files, the recordings folder and each drive, and hash each copy.
2. Run `python validation/tests/history/examiner_checks.py <db copy> --spool <spool copy>` (Python 3.8+, standard
   library only, read-only). Its findings are leads, not verdicts.
3. Re-verify with 0.3.33 (`Sentinel.exe ledger verify --anchors-from <drive>`) and with
   `tools/sentinel_verify.py ledger --anchors-from <drive> --no-local-anchors <db>`. Then run
   `tools/sentinel_verify.py drive` on each drive.
4. Run `build_identity_check.py` on a copy of the program folder.
5. Run ffprobe on every file that check X05 flags.
6. Measure the clock offset (G1).
