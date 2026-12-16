# Sentinel: plan toward a DC3 tool-validation submission

Written 2026-12-13, while 0.3.37 was being prepared for the go-live of 2026-12-14.

**Status: a plan by the developer's assistant (an AI model), for the owner.** Sentinel is not validated,
certified, approved or compliant with any standard, and nothing in this plan says that it will be. A
submission asks a laboratory to test the tool; the laboratory decides the result.

This plan builds on the readiness package in this folder (01 to 13). It does not repeat it. Where a finding or
gap is named by its ID (F-VID-1, G1, CL-04), the detail is in 10, 12 and 13.

## 1. Where things stand

**What is ready to be evaluated** (12 §2.1, 13 §4): the integrity core. That is file hashing, the recording
log as Sentinel verifies it, verified archive copies and review exports, the custody form's values, and the
self-tests. The four blocking defects of 0.3.33 are fixed or disclosed in 0.3.34, with the same acceptance
criteria.

**What is not ready:**

1. **The real camera path is untested.** Every recording test used simulated cameras. This is the remaining
   blocker (13 §4).
2. **The major findings of 10 are still open:** F-VID-3, F-PROV-1, F-EXP-3, F-EXP-4, F-AUD-6, F-AUD-7, F-AUD-8,
   F-AUD-1/2.
3. **Tests that need hardware or people have not been run:** the 72-hour soak, the archive dock, the air-gapped
   clock, the Windows services as SYSTEM, Python 3.8 for the verifier, and a second operator (06 §4).
4. **The package describes 0.3.33 with addenda.** A laboratory needs one set of documents for one version.
5. **Nobody outside the development has looked at it.** Code, tests, verifier and this assessment share one
   author (10, row IND).

**What is not known: what DC3 asks for.** No public document was found that says how DC3 accepts, specifies or
tests a tool (02 §4). Its web pages refuse automated access. One search result on 2026-12-13 described DC3's
public "DC3 Validations" page as a list of tools with versions and dates, with some entries marked as conducted
and provided by another agency (Army CID was named). Only the search snippet was seen, not the page. If that is
right, a validation carried out by a using agency is a second route, and section 2 asks about it.

So the plan has two tracks. Track A finds out what DC3 wants, and only the owner can do it. Track B does the
work that any laboratory would need (CFTT and SWGDE shaped, 02 §3), so that no time is lost while waiting.

## 2. Track A: ask DC3 first (owner, through official channels)

This comes first because the answers change the scope, the version to freeze, and the form of the package.

Questions to put to DC3 (Cyber Forensics Laboratory, or whichever part of DC3 runs validations today):

1. **Who may ask.** Does a request have to come from a DoD investigative or laboratory organisation as the
   sponsor? Can a developer submit directly?
2. **Is this kind of tool in scope.** Sentinel is a recorder that makes the evidence, not an imager or an
   analysis tool. No CFTT specification covers it (02, overall finding). Will DC3 test it, and against what
   requirements: its own, or ones the submitter proposes (04 has a proposal)?
3. **Whole tool or part.** Recording, sound, log, archive and export together, or the integrity functions alone
   (12 §2.6 describes that narrower scope)?
4. **What to hand over.** Built program, source, documents, test data with expected results, test tools,
   hardware. Does the laboratory want the custom camera, or its own RTSP source?
5. **Which version.** Is one frozen version tested? What happens to the result when the tool changes?
6. **Validation by the using agency.** Can the owner's organisation carry out the validation itself to DC3's
   method and have it accepted or listed?
7. **What may be said afterwards.** Who may see the report, and what may the owner cite (02 §5 item 11)?
8. **Open source.** The source is public. Does that change how the tool is handled or what is asked?
9. **How long, and who is the contact.**

Two questions for the owner's own organisation, in the same weeks:

* **Who approves a tool for casework there,** and what does that person need? Under ISO/IEC 17025 the laboratory
  that uses a method confirms it for its own use (02 §5 item 1). A DC3 result would support that, not replace
  it.
* **Who are the named people on a test report:** author, reviewer and approver (02 §3 F). An AI assistant
  cannot be any of them.

**Result of Track A:** a written answer from DC3, kept with the package, and a decision on scope and route.

## 3. Track B: the work, in order

Each phase has a result that can be checked. Sizes are rough estimates of working time, not dates.

### Phase 1. Go-live and the facts that only exist once (from 2026-12-14)

* **Before anyone corrects the laptop's clock:** measure its offset against a trusted reference and keep the
  record (09, G1). It is the only drift measurement that applies to the evidence already made.
* Settle the four facts about the laptop (09): which camera recorded, whether sound was on, whether retention
  was on, which versions wrote the earlier log.
* The minimum real-camera check of 13 §4: ten minutes from the SentinelCam, the `audio_files` rows, no sound
  warnings, the log INTACT, the `.mka` plays.
* Keep the go-live record: versions, hashes of what was installed, who did it, what was seen.

**Result:** the first real-camera recording, checked, and the laptop facts written down. Size: the go-live
evening.

### Phase 2. The real-camera test campaign (the remaining blocker)

On a closed network with the SentinelCam, re-run this package's ground-truth tests with the criteria already
fixed:

* video: every coded picture stored byte for byte, times, gaps (`results/video*`);
* sound: the camera's L16 kept byte for byte in the `.mka`, format rows, alignment and drift
  (`results/native-audio-l16`, `results/audio*`);
* faults: unplug, freeze, camera reboot, PC power loss;
* the camera's clock, served by the PC;
* a 72-hour soak on the deployment computer with one-hour files;
* the archive dock with real drives: copy, unplug, "not ready", swap, return, power loss.

A known source is needed beside the live camera, because a live camera has no ground truth for what it sent.
Either the camera firmware gets a test mode that sends a known pattern, or a second device replays a reference
stream over RTSP in the camera's exact format (02 §3 D).

The second is built: `validation/tests/reference` (procedure in its README), tried on one computer on
2026-12-14 (`results/reference-stream/RESULT.md`). Still to do with it: the format probe of the real camera,
and the runs on the test network.

**Result:** reports in `results/` for the real camera, with every anomaly recorded. Size: about two weeks with
the hardware at hand, of which the soak alone is three days.

### Phase 3. Close or disclose the open findings

| Finding | Proposed action | State in 0.3.38 (built 2026-12-16, `results/rehearsal-0.3.38`; not yet installed on the field laptop) |
|---|---|---|
| F-PROV-1 | record Sentinel's build-manifest hash and commit in the log at every start | done: the start-up self-test's log entry names the build (manifest SHA-256, commit, build time, program file SHA-256); a build that differs from its manifest is a warning in the log. Unit tests; seen in the log of a run of the built program |
| F-EXP-3 | let `export verify-content` re-check a finished review drive | done: every exported file is read again and compared with the export record. TC-EXP re-run 24 of 24 (`results/integrity-0.3.38-dev/RESULT.md`) |
| F-EXP-4 | compare hashes, not sizes, when an archive drive is attached again | done: each copy is read again in the background after the attach. Same re-run; limits in its section 6 |
| F-AUD-1/2 | say plainly in docs, manifest and self-test that picture hashes do not cover sound; the file hash does | docs/04, docs/13 and the manifest say it since 0.3.34; the self-test's result line says it now. The independent verifier's `frames` report was left as it is (the same file since 0.3.34); docs/13 section 4 says it for the verifier |
| F-VID-3 | name the recorder, not the camera, as the cause of that gap; or disclose | disclosed in the export: each gap lists the connection attempts inside it and says in words which the recorder ended itself (docs/04 section 6). The log's reason is not changed. The measured case no longer occurs since 0.3.34 |
| F-AUD-6, F-AUD-7, F-AUD-8 | measure again with native sound; disclose in the export what remains | open |
| F-VID-1 residual window, O-1 | disclose (13 §3); fix only if the real camera shows them | open |
| F-REF-1 (reference stream, 2026-12-14) | the first picture of a connection gets no time stamp from FFmpeg: see whether the real camera shows it; disclose, or change how the stream is read | open |
| F-REF-2 (reference stream) | list a gap when a file of a run starts later than the file before it ended | done: unit tests and trial `freeze-boundary-2` (`results/reference-stream/RESULT.md` section 7) |
| F-REF-3 (reference stream) | state the start of a run's first sound file as the time of its first sound | done: unit tests and trial `reconnect-2` (same section) |
| F-REF-4 (reference stream) | the cause of F-AUD-8: disclose, or keep the video file's time stamps where the native sound file's are | open |
| O-2 (2026-12-14, full test run on `cc3b796`) | `tests/integration/test_audio_recording.py::test_review_drive_videos_have_the_sound` failed once in the full run and once in 3 runs alone, then passed 45 times in a row (30 alone, 15 run five at a time); run five at a time again it failed in 2 of 10 runs, with the files kept. The export's manifest said for one video file that the camera's own sound was not kept. Cause (from the two kept runs): sound file 4 was sealed 0.2 s before video file 4 was in the recording log, so it was tied to video file 3 and video file 4 had no sound file (`native_audio.associated_segment` is asked when the sound file is sealed). No sound was lost and every sound file was exported; the sentence for that video file was wrong, and an export of that video file alone would have left its sound file out. FFmpeg writes the sound output at once and the video output a moment later; with the test's 2-second files the two events are 0.4 s apart, with files of a minute or more nearly a whole file apart, so it is not expected with the recorder's usual file lengths (not measured there) | fixed in the development of 0.3.38: a closed sound file is sealed once the video file of its number, or a later one, is in the log; the wait ends when the next sound file has closed too (`native_audio.tie_is_settled`, `tests/unit/test_sound_file_tie.py`, which fails without the fix). After it 60 of 60 runs passed (five at a time) and in all 60 every sound file was tied to the video file of its number. Not removed by that: a run that ends after a video file has begun and before the sound file of the same number has leaves that last video file without a sound file of its own. For it the export now names the run's sound files that cover its time (SHA-256, and their path if they are part of the export) instead of saying the camera's own sound was not kept (`planner._sound_elsewhere`, `audio.elsewhere_words`, `originals[].sound.camera_sound_in`; docs/04; seven tests in the same test file). Open: an export of that video file alone does not carry its sound file, which is exported with the video file it goes with; the manifest says that it is not part of the export |
| O-3 (field report 2026-12-15) | the window's Recordings page showed time as "no information" while the recorder was recording: after a restart, the file that was open when the window's copy of the log was made. Display only: the recordings, the log and exports are not affected | fixed in the development of 0.3.38: such time is shown as "still being checked", only as far as the log has evidence of it (`tests/unit/test_timeline_unsealed_files.py`; `docs/branches/req-operator-gui.md`). Open: a second reported gap, about 03:00 to 06:15, is not explained by this; the recorder's log has not been read |
| O-4 (2026-12-15, full test run on `47865b9`) | `tests/integration/test_service_process.py::test_credentials_never_leak` failed once: `no such table: recording_runs`. The test asks the recording log again and again while the recorder starts, and asked in the moment between the log's file being created and its tables being added. The failure is in the test's own reading, before any of its checks; the password check itself was not reached in that run | the test's reader (and the same one in `test_launcher_process.py`) now treats a log without any table like a log that is not there yet, and goes on waiting; a missing table in a log that has others still fails. No check was changed |
| Findings from Phase 2 | fix or disclose, each with its test | (Phase 2 not run) |

Rules for this phase: defects and disclosures only, no new features; each fix keeps or tightens its acceptance
criterion; a finding that cannot be removed is disclosed where an examiner will read it.

**Result:** 10 rewritten for the candidate, each finding fixed with proof or disclosed. Size: one to two weeks.

### Phase 4. Decide and freeze the submitted configuration

Decisions for the owner (recommendations in section 5), then one candidate version:

* frozen source commit, build record, SBOM, hashes, the signed update file;
* a written change rule: after the freeze, only fixes for findings, each re-tested;
* the configuration that is submitted: services or not, sound settings, file length, retention, time display;
* the camera: firmware version and its processing chain documented (10, row CAM), in or out of scope.

**Result:** a named candidate (for example 0.4.0) with `build-identification.json`. Size: a few days.

### Phase 5. Re-run everything on the candidate and make one document set

* the full suite, the ground-truth tests and the built program's self-test on the candidate;
* the elevated tests on a separate Windows machine: service install and repair, owners and permissions,
  `update recover`. (The update as administrator was rehearsed on 2026-12-13, see
  `results/admin-rehearsal-0.3.36`; it has to be repeated on the candidate.)
* the independent verifier under Python 3.8;
* documents 01 to 13 rewritten as one set for the candidate, with the addenda folded in;
* two documents that do not exist yet: an **error mitigation analysis** (sources of error for each process and
  what limits them, 02 §3 F) and a short **performance-verification suite** that an adopting laboratory can run
  in its own environment (02 §3 G);
* the test records hashed, with a copy kept off the test machine (02 §3 E).

**Result:** the package, complete for one version. Size: about a week.

### Phase 6. A second person repeats it

Someone who did not write Sentinel follows `README.md` and the test procedures on a second computer, without
help, and records what happened (06 §4, last row). A human reviewer reads the code paths that carry evidence:
recording, sealing, the log, the verifier.

This is the cheapest way to find what a laboratory would find first: steps that only work with the
developer's knowledge.

**Result:** a reproduction record signed by that person, and the fixes it leads to. Size: one week of that
person's time.

### Phase 7. Submit, and support the laboratory

* the package in the form DC3 asked for (Track A), with the named author, reviewer and approver;
* the hardware kit if wanted: camera, power, reference source, an archive dock and drives;
* a contact for questions, and a log of every question and answer;
* findings from the laboratory handled as in Phase 3: fix or disclose, re-test, new version only by the change
  rule;
* afterwards: say only what the written result permits (02 §5).

## 4. What a submission package would hold

Drawn from SWGDE 18-Q-001-2.1 §6 and the CFTT report structure (02 §3), until DC3 says otherwise:

| Part | Exists today |
|---|---|
| Tool description, scope, data flow, trust boundaries | 01 (for 0.3.33) |
| Claims, assumptions, limits, what is not claimed | 03 |
| Requirements and test assertions; traceability matrix | 04, 05 |
| Test plan, design, procedures, environment | 06 |
| Test data with hashes and expected results; generators and test cameras | `tests/`, partly; no real-camera set |
| Results by case, expected against actual, anomalies | `results/`, simulated cameras only |
| Findings and limitations | 10, 13 |
| Impact on evidence made with earlier versions | 09 |
| Error mitigation analysis | **no** |
| Performance-verification suite for an adopting laboratory | **no** (the self-test covers part) |
| Build identification, SBOM, key hashes, licences of bundled software | `results/inventory` |
| Log specification and the independent verifier | docs/12, docs/13, `tools/sentinel_verify.py` |
| User guide and administrator procedures | docs/user-guide; procedures spread over docs |
| Camera documentation (hardware, firmware, processing) | **no** |
| Named author, reviewer, approver; reproduction by a second person | **no** |

## 5. Decisions for the owner

| Decision | Why it matters | Recommendation |
|---|---|---|
| Scope: whole tool, or integrity functions alone | decides whether Phase 2 gates the submission | whole tool with native sound, because sound is the field office's priority; integrity alone only if DC3 or time forces it |
| Windows services in the submitted configuration | without them the signed-in user controls the evidence (G3) | submit and deploy with the services |
| Fingerprints kept off the computer | the log is tamper-evident only against them (F-LOG-2, NIST-01) | make it a written site procedure, and submit the procedure |
| Time shown on exported pictures | NISTIR 8161r1 asks for it; the field office has not decided (10, row TS) | get the field office's decision before the freeze |
| Clock procedure for the air-gapped laptop | every time is "PC time, offset unknown" without it (G1) | scheduled reference-clock checks, recorded |
| The camera: in scope or out | a laboratory will ask what happens before the stream reaches Sentinel | document it either way; ask DC3 (section 2, question 4) |
| Who signs | reports need accountable people | name them early; they should follow Phase 5 and 6 |
| Custody of the update-signing key | provenance of every installed version rests on it | written down before the freeze |

## 6. Order and dependencies

```
Track A  ask DC3 ............ answer ......................................... form of the package
                                 \
Track B  1 go-live -> 2 real camera -> 3 findings -> 4 freeze -> 5 re-run -> 6 second person -> 7 submit
```

* Phases 1 to 3 do not wait for DC3. Phase 4 should: the answer decides the scope and what to freeze.
* Phase 2 needs the camera, the dock and a reference source. It is the longest wait on hardware.
* Phase 6 needs a person. Finding that person is worth starting now.
* Rough total for Track B with hardware and people available: six to eight weeks of work. The calendar time
  depends on DC3's answer and on access to the camera and the laptop.

## 7. What must not be said in the meantime

02 §5 lists the claims Sentinel must not make. The ones most likely to slip out while a submission is being
prepared: "submitted to DC3" read as "approved by DC3"; "validated"; "meets CFTT". Until there is a written
result that the owner may cite, the accurate statement is: "tested by the developer against the requirements in
this package; results and limitations attached; not independently evaluated".
