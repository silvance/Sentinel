# Sentinel: register of public forensic tool-testing standards

Compiled 2026-12-11. This is a research register, not legal or accreditation advice. Every requirement below is paraphrased from the cited section unless it appears in quotation marks. Where a document could not be opened, only its public listing or abstract is used, and the entry says so.

**Scope of the subject tool, used for the applicability marks.** Sentinel is a single-camera evidence recorder for Windows. It records an IP camera's H.264/H.265 stream by stream copy (no re-encoding) into MPEG-TS files. When sound is on, it converts G.711 to AAC (a lossy re-encode). It seals each file with a SHA-256 of the file and a SHA-256 over per-decoded-picture SHA-256s. It keeps a key-less SHA-256 hash-chained SQLite recording log, copies to archive drives with read-back verification, makes review exports with SHA256SUMS and manifests, and signs update files with Ed25519.

**Overall finding.** No published CFTT specification, SWGDE document or OSAC standard covers a *network video recorder used as an evidence tool* directly. The nearest fits are:

* SWGDE 18-Q-001-2.1 §5.1.2.5 (Other Acquisition Tools), §5.1.3 (Hashing Tools), §5.4.2 (Multimedia Transcoding, for the audio) and §5.6 (In-house Developed Tools);
* CFTT's Digital Data Acquisition (disk imaging) specification and assertions, by analogy;
* the SWGDE video and imagery-integrity best practices for what an examiner expects from the files.

Testing would therefore be a *non-standard method*, which under ISO/IEC 17025 needs validation by the lab that uses it (see STD-ISO-01).

---

## 1. Documents found

Status key: **Full** = whole document read; **Part** = the named sections were read from the document's own text; **Listing** = only a catalogue page, abstract or search snippet was seen; **Blocked** = the site refused automated access.

| # | Identifier | Title | Version / date | URL | Read |
|---|---|---|---|---|---|
| D1 | NIST CFTT "Methodology Overview" web page | CFTT General Information: Methodology Overview | Page created 2017-05-08, updated 2026-05-01 | https://www.nist.gov/itl/csd/secure-systems-and-applications/computer-forensics-tool-testing-program-cftt/cftt-general-0 | Full |
| D2 | NIST CFTT | General Test Methodology for Computer Forensic Tools | Version 1.9, 2001-11-07 | https://www.nist.gov/document/test-methodology-7doc | Full |
| D3 | NISTIR 7103-A | Forensic Software Testing Support Tools: Test Plan, Test Design Specification, Test Case Specification (Gavrila, Fong) | April 2004 | Page: https://www.nist.gov/publications/forensic-software-testing-support-tools-test-plan-test-design-specification-test-case ; PDF: https://nvlpubs.nist.gov/nistpubs/Legacy/IR/nistir7103a.pdf | Part: abstract, contents, Section A (A1–A8), B9 (Diskhash design), C9.1 (test case Dhs-01) |
| D4 | NIST CFTT | Digital Data Acquisition Tool Specification | Draft 1 for Public Review of Version 4.0, 2004-10-04 | https://www.nist.gov/document/cftt-di-digital-data-acquisition-tool-specification-draft-1-version-40-october-4-2004 | Full |
| D5 | NIST CFTT | Digital Data Acquisition Tool Test Assertions and Test Plan | Draft 1 for public comment of Version 1.0, 2005-11-10 | https://www.nist.gov/document/cftt-di-digital-data-acquisition-tool-test-assertions-and-test-plan-draft-1-version-10-nov | Part: §5 (assertions), §6 (opening), §7.2 (test case template and first case) |
| D6 | NIST CFTT Disk Imaging page and Archived Documents page | Lists of CFTT disk-imaging specifications (including Disk Imaging Tool Specification 3.1.6, 2001-10-12) and FS-TST test plans (NISTIR 7297-A) | Pages current 2026-12 | https://www.nist.gov/itl/csd/secure-systems-and-applications/computer-forensics-tool-testing-program-cftt/cftt-2 ; .../cftt-11 | Listing |
| D7 | DHS S&T / NIST CFTT test report | Test Results for Disk Imaging Tool: Falcon-NEO2 Version 1.0u1 (Federated Testing Suite for Disk Imaging, v5) | Report dated September 2023, posted 2024-02-13 | https://www.dhs.gov/sites/default/files/2024-02/24_0213_st_TestResults_for_DiskImaging_Tool_Falcon-NEO2_v10u1.pdf | Part: report structure, "How to Read This Report", cases FT-DI-01 and FT-DI-03 |
| D8 | DHS S&T | NIST CFTT Reports index (15 categories) | Page updated 2025-04-10 | https://www.dhs.gov/science-and-technology/nist-cftt-reports | Listing |
| D9 | SWGDE 18-Q-001-2.1 | Minimum Requirements for Testing Tools Used in Digital and Multimedia Forensics | Version 2.1, 2024-03-07 (Approved) | https://www.swgde.org/wp-content/uploads/2024/04/2024-03-07-SWGDE-Minimum-Requirements-for-Testing-Tools-Used-in-Digital-and-Multimedia-Forensics-18-Q-001-2.1.pdf | Full |
| D10 | SWGDE 17-I-001-1.1 | Best Practices for Maintaining the Integrity of Imagery | Version 1.1, 2025-03-03 (Final Approved) | https://www.swgde.org/wp-content/uploads/2025/03/2025-03-03-Best-Practices-for-Maintaining-the-Integrity-of-Imagery-17-I-001-1.1.pdf | Full |
| D11 | SWGDE 17-V-002-1.4 | Best Practices for Data Acquisition from Digital Video Recorders | Version 1.4, 2025-08-21 (1.3 and 1.0 archived) | https://swgde.org/wp-content/uploads/2025/09/2025-08-21-Best-Practices-for-Data-Acquisition-from-Digital-Video-Recorders-17-V-002-1.4.pdf | Part: §1–11.5, §14–16 (not §12, §13, Appendix A) |
| D12 | SWGDE 06-F-001-2.0 **DRAFT** | Best Practices Regarding Data Integrity Within Digital Forensics | Version 2.0, 2026-06-17, **Draft for Public Comment** | https://www.swgde.org/wp-content/uploads/2026/06/2026-06-17-Best-Practices-Regarding-Data-Integrity-Within-Digital-Forensics-06-F-001-2.0.pdf | Full |
| D13 | SWGDE 23-V-001-1.2 | Best Practices for Digital Video Authentication | Version 1.2 (footer 2024-03-07; history shows approval 2024-11-06) | https://www.swgde.org/wp-content/uploads/2026/02/23-V-001-1.2-Best-Practices-for-Digital-Video-Authentication.pdf | Part: §1–6.3.3, §7 opening |
| D14 | SWGDE 16-V-002-3.0 | Technical Notes on FFmpeg for Forensic Video Examinations | Version 3.0, 2024-03-22 (Final Approved) | https://www.swgde.org/wp-content/uploads/2024/05/2024-03-22-SWGDE-Technical-Notes-on-FFmpeg-for-Forensic-Video-Examinations-16-V-002-3.0.pdf | Part: contents, §3, §9.1–9.2, §12 |
| D15 | SWGDE 12-Q-001-2.0 | Establishing Confidence in Digital and Multimedia Evidence Forensic Results by Error Mitigation Analysis | Version 2.0, 2018-11-20 | https://www.swgde.org/wp-content/uploads/2023/11/2018-11-20-SWGDE-Establishing-Confidence-in-DME.pdf | Part: contents, §4, §5, Appendix B §2 (hashing) |
| D16 | SWGDE (catalogued as 04-Q-001-2.0), **archived** | SWGDE Recommended Guidelines for Validation Testing | Version 2.0, 2014-09-05; SWGDE's Archived Documents page lists it | https://swgde.org/wp-content/uploads/2025/12/2014-09-05-SWGDE-Recommended-Guidelines-for-Validation-Testing-V2-0.pdf | Full (body and samples) |
| D17 | SWGDE 10-Q-001 | SWGDE Minimum Requirements for Quality Assurance in the Processing of Digital and Multimedia Evidence | Version 1, 2010-05-15 | https://www.swgde.org/documents/published-complete-listing/10-q-001-swgde-minimum-requirements-for-quality-assurance-in-the-processing-of-digital-and-multimedia-evidence/ | Part (HTML page: §5.4, 5.5, 5.8) |
| D18 | SWGDE 08-A-001 | SWGDE Best Practices for Forensic Audio | Version 2.5, 2022-06-09 | https://www.swgde.org/wp-content/uploads/2023/11/2022-06-09-SWGDE-Best-Practices-for-Forensic-Audio_v2.5.pdf | Part: contents, §2.2.3, §4.1–4.2.6.1, §7.1.1 |
| D19 | SWGDE 15-A-001 | SWGDE Best Practices for Digital Audio Authentication | Version 1.3, 2018-09-20 | https://www.swgde.org/wp-content/uploads/2023/11/2018-09-20-SWGDE-Best-Practices-for-Digital-Aud.pdf | Part: contents, §2 (terminology), §3.1 |
| D20 | SWGDE Video committee, Quality & Standards and Archived Documents listings | Including 18-V-001-2.0 (Best Practices for Digital Forensic Video Analysis, 2025-12-10), 17-V-001-1.5 (Technical Overview of Digital Video Files, 2026-07-21), 18-F-004-1.0 (Position on the Use of MD5 and SHA1), 19-Q-001 (QMS under ISO/IEC 17025 or 17020, 2021-06-17) | As listed | https://www.swgde.org/documents/published-by-committee/video/ ; https://www.swgde.org/documents/published-by-committee/quality-standards/ ; https://www.swgde.org/documents/archived-documents/ | Listing |
| D21 | OSAC Proposed Standard (Video/Imaging Technology & Analysis Subcommittee) | Standard Practice for Data Retrieval from Digital CCTV Systems | Version 2.0, June 2020; not published by an SDO; designation "X XXXX" | https://www.nist.gov/document/standard-practice-data-retrieval-digital-cctv-systems | Part: §1, 4, 5, 7.5.6–7.5.7.1, 8.14.13, 9 |
| D22 | NIST IR 8387 | Digital Evidence Preservation: Considerations for Evidence Handlers (Guttman, White, Walraven) | September 2022 | https://doi.org/10.6028/NIST.IR.8387 | Part: §3.2 items 1–6 and 9 |
| D23 | NISTIR 8161r1 | Recommendation: Closed Circuit Television (CCTV) Digital Video Export Profile – Level 0 (Revision 1) | April 2019 (supersedes NISTIR 8161, 2016) | https://doi.org/10.6028/NIST.IR.8161r1 | Part: §1, §4 |
| D24 | FIPS 180-4 | Secure Hash Standard (SHS) | August 2015; NIST announced a revision on 2023-03-07 | https://doi.org/10.6028/NIST.FIPS.180-4 ; https://csrc.nist.gov/pubs/fips/180-4/upd1/final | Part: contents, §6.2 location, CSRC status page |
| D25 | FIPS 186-5 | Digital Signature Standard (DSS) | 2023-02-03 | https://doi.org/10.6028/NIST.FIPS.186-5 | Part: §7 (EdDSA): 7, 7.1, 7.7 |
| D26 | RFC 8032 | Edwards-Curve Digital Signature Algorithm (EdDSA) (Josefsson, Liusvaara) | January 2017, Informational, IRTF stream | https://www.rfc-editor.org/info/rfc8032 | Part: contents, §5.1.7 |
| D27 | RFC 8785 | JSON Canonicalization Scheme (JCS) (Rundgren, Jordan, Erdtman) | June 2020, Informational, Independent Submission | https://www.rfc-editor.org/info/rfc8785 | Part: contents, §3.1–3.2 |
| D28 | FIPS 140-3 | Security Requirements for Cryptographic Modules | 2019-03-22 | https://doi.org/10.6028/NIST.FIPS.140-3 ; https://csrc.nist.gov/pubs/fips/140-3/final | Listing (CSRC page only) |
| D29 | NIST/CCCS CMVP and NIST CAVP program pages | Cryptographic Module Validation Program; Cryptographic Algorithm Validation Program | Pages current 2026-12 | https://csrc.nist.gov/projects/cryptographic-module-validation-program ; https://csrc.nist.gov/projects/cryptographic-algorithm-validation-program | Full (pages) |
| D30 | ISO/IEC 17025:2017 (3rd edition) | General requirements for the competence of testing and calibration laboratories | 2017 | https://www.iso.org/standard/66912.html (returned HTTP 403) | **Not opened (paywalled).** Used only through D31 and the 1999-edition clause quoted in D2 |
| D31 | SCC RG-MVVT | SCC Requirements and Guidance for Method Verification and Validation in Testing Laboratories (Standards Council of Canada) | 2021-05-24 | https://scc-ccn.ca/system/files/2024-03/asb_rg_method-validation_v2_2021-05-24.pdf | Part: §5–7.2 |
| D32 | ASTM E3016-18 | Standard Guide for Establishing Confidence in Digital and Multimedia Evidence Forensic Results by Error Mitigation Analysis | -18 (ASTM lists it as active) | https://store.astm.org/e3016-18.html | Listing (paywalled) |
| D33 | ASTM E2916 | Standard Terminology for Digital and Multimedia Evidence Examination | E2916-19e1 per ASTM standards page; other ASTM pages disagree (-19e2, -26). Current edition not confirmed | https://store.astm.org/e2916-19e01.html | Listing (paywalled) |
| D34 | ASTM E2825-21; ASTM E3150-18(2023) | Standard Guide for Forensic Digital Image Processing; Standard Guide for Forensic Audio Laboratory Setup and Maintenance | As listed | https://store.astm.org/e2825-21.html ; ASTM E30.12 jurisdiction page | Listing (paywalled). No ASTM *video-recording* standard was found |
| D35 | DC3 (DoD Cyber Crime Center) pages: DC3 Validations, DC3 Tools, Cyber Forensics Laboratory | (web pages) | n/a | https://www.dc3.mil/Tools/DC3-Validations ; https://www.dc3.mil/Tools/DC3-Tools ; https://www.dc3.mil/Missions/Cyber-Forensics-Laboratory | **Blocked** (HTTP 403 to automated fetch). Search-engine snippets only |

**Documents read in full: 7.** These are D1, D2, D4, D9, D10, D12 (a draft) and D16 (archived). D29 (program web pages) was also read in full but is not counted as a document. **Read in part: 17.** **Listing, paywalled or blocked: 11.**

Note on SWGDE citations: every SWGDE document requires that references give the version number (or creation date) and say whether it is a draft (18-Q-001-2.1, cover page, "Redistribution Policy" item 3). This register follows that rule.

---

## 2. Requirements extract

Marks: **APPLICABLE** means it applies directly to Sentinel or to how Sentinel will be tested. **PARTLY** means it applies by analogy, applies only to some of Sentinel's functions, or applies to the lab rather than to the tool. **OUT OF SCOPE** means it does not apply to a recorder like Sentinel.

### 2.1 NIST CFTT

**STD-CFTT-01.** D2 §3 (Approach). CFTT testing follows seven steps: requirement categories, then requirements, test assertions, test code, test cases, test procedures and method, and reported results. Each step is published for public review because no standard test method exists. **APPLICABLE.** It is the structure an evaluator will expect. Sentinel's tool category has no CFTT specification yet, so the owner would draft the equivalent.

**STD-CFTT-02.** D2 §3.3. Each test assertion must be an independent, complete, testable statement tied to one requirement, and each assertion leads to one or more test cases. **APPLICABLE.** Sentinel's claims (for example "the file hash matches the bytes written") must be restated as assertions of this form.

**STD-CFTT-03.** D2 §3.5 items a–j. The test method documentation must cover:

* a unique identifier;
* scope;
* the product and its version;
* parameters;
* apparatus;
* reference standards (the support software);
* environmental conditions;
* the procedure, including setup and how test-record integrity is protected;
* approval criteria (expected results);
* data capture and analysis.

**APPLICABLE.** This is a template for Sentinel's test plan.

**STD-CFTT-04.** D2 §3.6 items a–j. A test report should contain:

* a title naming the product;
* the test environment;
* a unique report ID on every page;
* the vendor name and address;
* the testing software;
* unambiguous product identification (version and patches);
* the tests and their measurement criteria;
* the names, functions and signatures of the people authorising the report;
* opinions where appropriate;
* any extra information the method or client requires.

**APPLICABLE.**

**STD-CFTT-05.** D2 §4. Results must be repeatable (same environment) and reproducible (different PC, disk or operator). The section draws its definitions from ISO 5725. **APPLICABLE.** Sentinel tests need to be run again on a second Windows machine with a different camera or source.

**STD-CFTT-06.** D2 §5. Every step is documented in enough detail to repeat it, and the records, test hardware and test software are controlled and protected. **APPLICABLE.**

**STD-CFTT-07.** D1. A law-enforcement steering committee chooses which tool categories and which tools CFTT tests. Vendors may ask, but the committee decides. NIST and the vendor review each report before DHS publishes it. **PARTLY.** This explains how CFTT testing works, but Sentinel cannot obtain a CFTT test by its own request.

**STD-CFTT-08.** D4 §6.1 DI-RM-04 and DI-RM-06. The tool must acquire all data from the source completely (DI-RM-04) and accurately (DI-RM-06). The two measured attributes, completeness and accuracy, are defined in D4 §4–5. **PARTLY.** Applies by analogy. The Sentinel equivalent is that every video access unit received from the camera is written, unchanged, to the TS file. A live network source has no fixed "sector set", so completeness has to be defined against a known reference stream.

**STD-CFTT-09.** D4 DI-RM-07 and DI-RM-08. If a read error cannot be resolved, the tool must tell the user the type and location of the error, and must put benign fill in place of the missing data. **PARTLY.**

* Notifying the user applies by analogy: stream drops, gaps and reconnects must be reported with their time and place.
* Benign fill is a disk concept. A recorder should instead never invent pictures, and should log the gap.

**STD-CFTT-10.** D4 DI-RO-02 and DI-RO-03. If the image file cannot be written, or the destination runs out of space, the tool must tell the user. **APPLICABLE**, by direct analogy: disk-full and write-error handling while recording and while copying to archive drives.

**STD-CFTT-11.** D4 DI-RO-05; D5 DA-AO-06, DA-AO-07 and DA-AO-08. If the tool offers an integrity check, it must report "unchanged" for an unchanged file. For a changed file it must report that the file changed and where. **APPLICABLE.** This applies to Sentinel's verify function. The per-picture hashes can localise a change, and the test must show that they do.

**STD-CFTT-12.** D4 DI-RO-16; D5 DA-AO-22. If block hashes are offered, the logged block hashes must be correct for the requested block size. **PARTLY.** Analogous to Sentinel's per-decoded-picture hashes, whose "blocks" are decoded pictures. Correctness needs an independent recomputation.

**STD-CFTT-13.** D4 DI-RO-17; D5 DA-AO-23. If the tool writes a log, every item it logs must be accurate. Examples of loggable items include tool version, settings, acquisition date and time, device identifiers, and the amount of data acquired. **APPLICABLE.** This covers the SQLite recording log, manifests and SHA256SUMS. Each logged field needs an assertion and a check against ground truth.

**STD-CFTT-14.** D4 DI-RO-18; D5 DA-AO-24. When the tool acquires without a write blocker, the source must not be changed. **PARTLY.** Sentinel only reads the camera's stream, but it must not change camera settings or the camera clock. Compare STD-SWGDE-V-04.

**STD-CFTT-15.** D3 §A4–A6 and B9.2. FS-TST test documentation follows IEEE Std 829-1998, with these deliverables: test plan, test design specifications, test case specifications, test summary report and scripts. Pass/fail is "fail if any logged value is inaccurate" (A5). The hash-tool design in B9.2 tests three things:

* the same input gives the same hash every time;
* a one-bit change gives a different hash;
* the hashes agree with an independent tool (sha1sum).

**APPLICABLE.** This is a direct template for testing Sentinel's SHA-256 file seal and picture-hash seal.

**STD-CFTT-16.** D5 §7.2. Each test case has these fields: case number, test summary, comment, assertions tested, variations, tools required and expected results. Appendix B holds traceability matrices that map assertions to cases. **APPLICABLE.**

**STD-CFTT-17.** D7 "How to Read This Report" and the case sections. Current CFTT/Federated reports have these parts:

* tool description (name, version, vendor, environment);
* testing organisation, author, reviewer and approver, with dates;
* results summary with anomalies and limitations;
* test environment;
* results by case (description, evaluation criteria, results table, case summary);
* an appendix of administrative details.

Evaluation criteria are stated as comparisons, for example the tool's hash must match an independently computed reference hash. **APPLICABLE** as the target report format.

**STD-CFTT-18.** D8. The CFTT report categories are disk imaging, digital data acquisition, write blockers, mobile, cloud, carving (graphic and video), string search, registry, SQLite, media preparation and others. None covers live video recording. **PARTLY.** This shows there is no ready-made CFTT test suite for Sentinel. "Video File Carving" is **OUT OF SCOPE** because Sentinel does not carve.

### 2.2 SWGDE quality and testing documents

**STD-SWGDE-Q-01.** D9 §1, §4. Testing establishes confidence and helps the user understand a tool's limits. It is "not necessarily pass/fail": faults may only restrict how a tool is used. Baselines depend on the tool's function, not on where it came from. **APPLICABLE.** Report limitations, not just a verdict.

**STD-SWGDE-Q-02.** D9 §5.1.2.5 (Other Acquisition Tools). Test with a known dataset when practical. If that is not possible, use comparison or empirical observation by an experienced analyst. Test each major version. The tester can be the lab, CFTT or another third party (for the same major version). **APPLICABLE.** This is the best-fit category for Sentinel's recording function.

**STD-SWGDE-Q-03.** D9 §5.1.3 (Hashing Tools). Test by comparing files or with a known dataset, using both binary and text files. Test when the tool is placed in service, at each major version, and whenever release notes say the hashing module changed. **APPLICABLE.** This covers the file SHA-256, the picture-hash seal, SHA256SUMS and archive read-back verification.

**STD-SWGDE-Q-04.** D9 §5.4.2 (Multimedia Transcoding). Empirical testing is enough: the output must open and be perceptually transparent. Comparing several tools shows limits, such as whether original content, metadata and streams are kept, and whether there are undocumented filters. Test at the time of use. Direct file copy is distinguished from transcoding. **APPLICABLE** to the G.711-to-AAC audio conversion. **PARTLY** for video: Sentinel stream-copies the video, but the TS container is still a repackaging (see STD-SWGDE-V-08).

**STD-SWGDE-Q-05.** D9 §5.4.1 (Viewers/Players). Empirical playback check of speed, aspect ratio and timeline. Calibrate if the player is used for measurements. **PARTLY.** Applies only if Sentinel's own review window is used to present evidence. External players such as VLC fall under the lab's own testing.

**STD-SWGDE-Q-06.** D9 §5.6 (In-house Developed Tools). Signs that a tool needs testing by another competent party include:

* the tool is complex;
* the code is too large to include in notes;
* the results cannot be checked by hand;
* the code is compiled.

The tester should preferably be independent of the developer, using a known dataset different from the development data. Large packages may warrant formal requirements, a test methodology and published results. Test at first use and at every revision. **APPLICABLE** by analogy. Sentinel is not a lab's in-house tool, but it meets every indicator: it is complex, ships as a compiled executable, and its results are not checkable by hand.

**STD-SWGDE-Q-07.** D9 §6 (Documentation of Testing Results). Document:

* purpose and scope;
* who tested;
* the date;
* the procedure or scenarios;
* the datasets with their expected results;
* the results, with anomalies and their significance;
* the identified limitations.

Third-party testing is documented by reference to its report. **APPLICABLE.**

**STD-SWGDE-Q-08.** D9 Appendix A. Defines three kinds of test:

* known dataset: known input, check the output;
* comparison: at least two tools, check they agree (it can miss shared faults);
* empirical: corroborate the output by other means.

**APPLICABLE.** All three are usable for Sentinel (see section 3).

**STD-SWGDE-Q-09.** D9 §5.2. Vendor testing is enough for the underlying OS and hardware; a successful boot is adequate. **PARTLY.** Windows and the PC need no separate tool test, but FFmpeg and Python are part of Sentinel and are not "underlying OS".

**STD-SWGDE-Q-10.** D9 §5.1.1, 5.1.2.1–5.1.2.4, 5.1.4, 5.3, 5.4.3–5.4.6. These cover write blockers, RF isolation, disk, mobile and cloud imagers, wiping, search, recovery, enhancement and analog capture. **OUT OF SCOPE.** Sentinel performs none of these functions.

**STD-SWGDE-Q-11.** D15 §4–5. An error mitigation analysis lists the possible sources of error for each process and how each was mitigated. Its limits must be stated. Techniques include:

* tool testing (§5.1), where functions that protect evidence integrity need more rigorous testing than functions that can be checked by hand;
* performance verification in the user's environment (§5.2);
* documentation, including keeping and reviewing tool audit and error logs (§5.5);
* a second method (§5.8).

**APPLICABLE.** Sentinel should publish an error mitigation analysis for recording, sealing, log-chaining, archiving and export.

**STD-SWGDE-Q-12.** D15 Appendix B §2. A hash algorithm has a negligible false-match rate. Implementation errors are a separate risk, and they can be caught by testing with files whose hashes are known. **APPLICABLE.** Use known-answer vectors for SHA-256 and Ed25519.

**STD-SWGDE-Q-13.** D16 §7–9 (archived, still widely used as a template). The test plan is written before testing. It covers purpose and scope, requirements, methodology, scenarios (conditions, actions, expected pass/fail) and test data, with every requirement mapped to at least one scenario. Execution rules:

* use media in a known state;
* investigate, record and retest anomalies;
* record pass/fail for each requirement;
* record all testers and dates;
* write a separate report for each scenario, plus a summary;
* compare actual with expected results and record every discrepancy.

**APPLICABLE.** Mark it as archived when citing it.

**STD-SWGDE-Q-14.** D17 §5.4. Validation is required for all tools, techniques and procedures. A lab that relies on another body's test results must verify that the tool works as expected in its own environment. **PARTLY.** This duty falls on the adopting lab, not on Sentinel. Sentinel can help by shipping a short performance-verification suite.

### 2.3 SWGDE video, imagery and integrity documents

**STD-SWGDE-V-01.** D10 §6.1. Store imagery unaltered and work on copies. Processed imagery is derivative evidence and needs its own integrity measures. **APPLICABLE.** The recorded TS files are the primary record. Review exports and AAC audio must be labelled as derivative.

**STD-SWGDE-V-02.** D10 §6.5. Relying on proprietary software to verify integrity is not recommended. **APPLICABLE.** Verification must be repeatable with independent public tools. The file SHA-256 already meets this through any sha256sum. The picture-hash seal needs a published, reproducible recipe (decoder, pixel format, byte layout) so an examiner can recompute it without Sentinel.

**STD-SWGDE-V-03.** D10 §8.1 and §7.3. Hash before and after every copy, and hash before storage. Keep redundant copies. **APPLICABLE.** Sentinel's archive copy with read-back verification matches this, and it must be tested.

**STD-SWGDE-V-04.** D10 §7.6, §7.8 and §4. A digital signature ties a hash to a key and so to an individual. Encryption does not show integrity. Integrity (the file is complete and unaltered) is a different thing from authentication (the content is what it claims to be). **PARTLY.** Sentinel's log chain has no key, so it gives no attribution. Do not describe it as a signature.

**STD-SWGDE-V-05.** D11 §5. Native or proprietary output is the best evidence of authenticity. The recordings should be reviewed to confirm they play back properly. **PARTLY.** Sentinel creates the recording, so its TS file is the native output. The review-on-scene step maps to Sentinel's post-recording checks.

**STD-SWGDE-V-06.** D11 §10.1 and footnote 5. Record the system time against an atomic-clock reference and work out the offset, and never change the DVR's time or date. **APPLICABLE.** The test should show that Sentinel records clock evidence (system time and offset) and never changes the camera clock. How times are shown to viewers is the owner's open "field office" decision; nothing here requires timestamps inside the hashed files.

**STD-SWGDE-V-07.** D11 §11.3. A network stream may be lower quality than the on-device recording (higher compression, lower resolution or frame rate), and the examiner should check for a better source. **APPLICABLE.** Sentinel must document which RTSP profile or stream it records, and must not claim to equal the camera's internal recording.

**STD-SWGDE-V-08.** D13 §6.3.3. When streams are separated out, stream copy is preferred. Stream hashing of the decoded data, before and after, verifies that nothing changed. D14 §12.1 gives the procedure: compare framemd5 lists and streamhash values (SHA-256 is the streamhash default) between the source and the remuxed file. **APPLICABLE.** This is the recognised test method for Sentinel's "no re-encoding" claim, and it is closely related to Sentinel's picture-hash seal.

**STD-SWGDE-V-09.** D13 §5.1.1 and §5.3. Examiners will document a recording system's built-in security or validation features and will look for manufacturer documentation of them. Any metadata extraction tool should be validated, with more than one tool used. **APPLICABLE.** Sentinel should publish documentation of its seal and log design for examiners.

**STD-SWGDE-V-10.** D13 §7 (opening). Test results should be reproducible using validated tools and widely accepted methods, and conclusions are peer-reviewed. **PARTLY.** This governs the examiner, but it shows that Sentinel's seals must be checkable with accepted tools.

**STD-SWGDE-V-11.** D14 §3 note. FFmpeg documentation follows the newest release, so labs should record the FFmpeg version they actually use. **APPLICABLE.** Sentinel should log and report its bundled FFmpeg version and build.

**STD-SWGDE-V-12.** D12 (**DRAFT 2.0, 2026-06-17**). Relevant points:

* §7: keep contemporaneous notes, including software, logs, data size, file counts, names and hashes;
* §8: keep the acquisition logs the tool produces;
* §8: record at least the storage location, the hardware make, model and serial, the capacity, and the software name and version;
* §9: hash at acquisition as early as possible, verify the hash before analysis, and use FIPS 180-4 algorithms.

**APPLICABLE**, but cite it as a draft.

### 2.4 SWGDE audio documents

**STD-SWGDE-A-01.** D18 §4.2.5, §4.2.6.1 and §7.1.1. Transfer in the native encoding when possible. If transcoding cannot be avoided, export to uncompressed PCM at the original sample rate and bit depth, and avoid re-encoding. **APPLICABLE, and Sentinel does not currently meet it.** G.711 to AAC is a lossy re-encode. At minimum it must be disclosed and tested as transcoding (STD-SWGDE-Q-04). The owner may wish to consider keeping G.711 natively or converting to PCM; that is a design decision, not something stated as a requirement here.

**STD-SWGDE-A-02.** D19 §2 and §3.1. Transcoded or re-encoded versions are not original recordings. The first removable instance should be protected and hashed. **APPLICABLE.** Sentinel's AAC track cannot be presented as the original audio.

**STD-SWGDE-A-03.** D18 §2.2.3. Test new software on known data before using it on evidence. **APPLICABLE**, at the lab level.

### 2.5 OSAC

**STD-OSAC-01.** D21 §4.4–4.4.1 and §9.3–9.4. The native files, and the player if one is needed, go to secure storage as the master evidence. Working copies are made from the master. Intermediate media are moved to non-rewritable or secure storage. **PARTLY.** Applies by analogy: archive drives as the master and review exports as working copies. The document is an OSAC *Proposed* Standard, v2.0, June 2020. Its listing on the OSAC Registry could not be confirmed; a Registry search for "CCTV" returned no records.

**STD-OSAC-02.** D21 §7.5.6–7.5.7.1. Do not change the recorder's time. Record any difference from a reference clock. IP cameras keep their own time, which can differ from the NVR's, so document both. **APPLICABLE**, together with STD-SWGDE-V-06.

**STD-OSAC-03.** D21 §8.14.13. Streaming can lose metadata. **APPLICABLE.** Disclose what camera metadata a stream-copy recording does and does not keep.

**STD-OSAC-04.** D21 §9.1. After retrieval, check on another computer that the files play, show the right cameras, dates and times, and match what was on the recorder. **PARTLY.** This is a procedure for the user, but Sentinel's documentation should support it.

### 2.6 Other NIST publications

**STD-NIST-01.** D22 §3.2 item 1b and item 9a. Hash with a NIST-approved algorithm. Store the hashes separately, in a secure place where people with access to the evidence cannot change them. Hash chains are a useful way to secure hashes. **PARTLY.** Sentinel uses SHA-256 and a hash chain, but the chain sits in the same SQLite file as the records and has no key. To meet this, the chain head and the SHA256SUMS would need to be recorded somewhere outside the operator's control.

**STD-NIST-02.** D22 §3.2 item 9. Threats listed include changing evidence before it is hashed, and changing evidence, re-hashing it and overwriting the stored hash. Hash as close to collection as possible. **APPLICABLE.** A key-less chain cannot by itself detect wholesale recomputation of the chain. State this as a limitation.

**STD-NIST-03.** D22 §3.2 item 1c. Block hashes (hashes over parts of a file) limit how much data a failed hash puts in doubt. Keep backup copies. **PARTLY.** Sentinel's per-picture hashes serve this purpose; test that they localise damage.

**STD-NIST-04.** D22 §3.2 item 6 and item 6c. Save evidence in the format that holds the most data. Keep an open-format copy as well when the native format is proprietary. **PARTLY.** MPEG-TS with H.264/H.265 is an open format, which suits long-term playback.

**STD-NIST-05.** D23 §1 (Level 0). Four requirements and one principle:

* exports play in common players;
* video can be exported at the on-board quality ("do no harm", no transcoding);
* each frame carries a standardised UTC timestamp;
* the clock offset against an external reference is recorded at export.

§4.1.3 recommends recording the export operator. §4.2 recommends digital signatures and hashing as best practice. **PARTLY.** This profile targets CCTV *export* files in MP4 (ONVIF Export File Format), and Sentinel's TS files do not follow that container profile. Stream copy satisfies "do no harm". The per-frame UTC timestamp conflicts with the owner's present design (no Sentinel-supplied times in the hashed files) and should go to the pending field office decision; do not claim conformance.

### 2.7 Cryptographic standards

**STD-CRYPTO-01.** D24, FIPS 180-4 §6.2 (SHA-256). This is the approved specification of SHA-256. NIST said on 2023-03-07 that it will revise FIPS 180-4. **APPLICABLE.** Test against published known-answer vectors (for example NIST CAVP SHA test vectors, which were not opened for this register) and say "SHA-256 as specified in FIPS 180-4". Do not claim CAVP validation without a certificate.

**STD-CRYPTO-02.** D25, FIPS 186-5 §7, §7.1 and §7.7. EdDSA is approved. Ed25519 uses SHA-512, and the parameters come from RFC 8032 and SP 800-186. §7.7 gives the verification steps; the check on S being in range is in step 1. §7.1 warns about side-channel and fault attacks. **APPLICABLE** to update signing. Test the verifier against RFC 8032 test vectors and against malformed signatures and keys.

**STD-CRYPTO-03.** D26, RFC 8032 §5.1 (Ed25519) and §5.1.7 (Verify). The RFC states the cofactored check and allows the cofactorless one. **APPLICABLE.** Document which library is used and which check it applies. RFC 8032 is an Informational RFC; FIPS 186-5 is what makes Ed25519 approved.

**STD-CRYPTO-04.** D27, RFC 8785 §3.1–3.2. Input must be I-JSON: no duplicate property names, numbers that fit IEEE-754 doubles, and valid Unicode. Output is serialised with ECMAScript rules, properties sorted by UTF-16 code units, and UTF-8 encoding. **APPLICABLE if Sentinel canonicalises manifests with JCS.** Test with the number samples in RFC 8785 Appendix B. RFC 8785 is Informational (Independent Submission), not an Internet Standard.

**STD-CRYPTO-05.** D28/D29, FIPS 140-3 and CMVP. Module validation is done by NVLAP-accredited labs and certified by CMVP. For federal agencies that need cryptographic protection, the CMVP page treats non-validated cryptography as giving no protection. CAVP algorithm validation is a prerequisite, but merely implementing an approved function does not meet FIPS 140. **PARTLY.** Sentinel uses approved algorithms (SHA-256, Ed25519) but has no validated module. Whether an agency requires validated modules for integrity hashing in evidence work is agency policy, which these documents do not settle.

### 2.8 ISO/IEC 17025 (paywalled; public summaries only)

**STD-ISO-01.** ISO/IEC 17025:2017 clause 7.2.2, as summarised in D31 §7.1. Validation is required for:

* non-standard methods;
* methods the lab designed or developed;
* standard methods used outside their scope;
* significant modifications of standard methods.

Its purpose is to confirm fitness for the intended use, and it must be "as extensive as is necessary" for the application (D31 quoting the clause). D2 §3.5 quotes the 1999 edition (§5.4.5), which also required records of the results, the validation procedure, and a statement on fitness for use. **PARTLY.** These duties fall on the accredited *lab*, not on the tool. Sentinel can supply the requirements, test data, scripts and results that make a lab's validation cheaper. Sub-clause numbers below 7.2.2.1 are not cited because the standard was not opened.

**STD-ISO-02.** D31 §5–6. Standard published methods need only verification (clause 7.2.1). Lab-developed and modified methods need validation. **PARTLY.** No published standard method exists for testing a network video recorder, so a lab would treat a Sentinel test as a non-standard method.

### 2.9 DC3

**STD-DC3-01.** D9 Appendix B item 2: DC3 publishes test reports on dc3.mil for users on government domains. Search snippets of D35 (not opened) say:

* DC3 validates commercial, government and open-source forensic tools;
* the reports are marked for official use only and limited to US DoD, federal law-enforcement and counter-intelligence users;
* DC3's Cyber Forensics Laboratory holds ISO/IEC 17025 accreditation from ANAB for acquisition/extraction and content analysis.

D16 §10 also points to a DCCI "RDT&E" requests page on dc3.mil. **PARTLY.** DC3 is a possible evaluator, but its criteria are not public (see section 4).

---

## 3. What a tool test is expected to consist of (owner's checklist)

This checklist merges CFTT (D2, D3, D4/D5, D7) and SWGDE (D9 §6 and Appendix A, D16, D15). Each item gives its source.

**A. Define the tool category and requirements (D2 §3.1–3.2; D4 §6)**
- [ ] One-paragraph scope: what Sentinel is, and what it is not (not an imager, not an enhancement tool, not an authentication tool).
- [ ] Map Sentinel's functions to SWGDE categories: recording to §5.1.2.5; sealing, verification and SHA256SUMS to §5.1.3; audio conversion to §5.4.2; whole package to §5.6 indicators (STD-SWGDE-Q-02/03/04/06).
- [ ] Write numbered requirements, split into **mandatory** (all builds) and **optional** (only if a feature is enabled, such as audio or archive drives), in CFTT's "shall" style (D4 §6.1/6.2).
- [ ] Candidate requirement areas (derived from the analogies above, not copied from any standard):
  - completeness and accuracy of the recorded elementary stream;
  - reporting of stream gaps and reconnects;
  - write-error and disk-full handling;
  - accuracy of the seal;
  - integrity verification that reports changed or unchanged, and where;
  - accuracy of every logged field;
  - tamper evidence in the log chain, and its stated limit;
  - archive read-back verification;
  - export SHA256SUMS and manifest correctness;
  - the camera clock is never changed;
  - update signature verification, which must reject bad signatures.

**B. Write test assertions (D2 §3.3; D5 §5)**
- [ ] One independent, measurable assertion per requirement, written in "If X, then Y" form for optional features (as in DA-AO-xx).
- [ ] A traceability matrix: requirement → assertions → test cases (D5 Appendix B; D16 §7.1 note).

**C. Design test cases (D3 §B, §C; D5 §7.2; D16 §8)**
- [ ] Each case has an ID, summary, assertions covered, variations, tools required, setup, procedure and expected results.
- [ ] Hash cases follow FS-TST B9.2: the same input gives the same hash; a one-bit change gives a different hash; results agree with independent tools (Windows `certutil -hashfile ... SHA256`, GNU `sha256sum`, FFmpeg `-f streamhash` / `-f framehash`).
- [ ] Integrity-check cases follow DA-AO-06 to 08: an untouched file reports "unchanged"; for a changed file (flip one byte in the payload, one in the TS header, delete a packet, truncate the file), check that the change is detected and located.
- [ ] Log cases follow DA-AO-23: each logged field is checked against ground truth (OS clock against a reference, file sizes, FFmpeg version, camera ID).
- [ ] Chain cases: edit one row, delete a row, reorder rows, then recompute the whole chain. The last case shows the stated limit of a key-less chain (STD-NIST-02).
- [ ] Fault-injection cases: unplug the network mid-recording, fill the disk, pull the archive drive, power loss. Expected result: the user is notified and nothing is fabricated (DI-RM-07, DI-RO-02/03).
- [ ] Variations: H.264 and H.265, several camera makes or firmware, audio on and off, two Windows builds, two PCs (for reproducibility, D2 §4).

**D. Prepare test data (D9 Appendix A; D16 §7.1e–f; D15 §5.1)**
- [ ] **Known dataset**: a reference H.264 and H.265 elementary stream with documented per-frame hashes, served over RTSP from a controlled source (for example a local RTSP server replaying a file). Record its framehash/streamhash list *before* Sentinel sees it.
- [ ] **Comparison**: record the same camera with Sentinel and with an independent recorder (FFmpeg command line or a VMS), then compare framehash lists (D14 §12.1).
- [ ] **Empirical**: live cameras, with playback checks for speed, aspect ratio, timeline, camera ID and time (D9 §5.4.1; D21 §9.1).
- [ ] Hash the test data and record it, using different data from the developer's own unit tests where possible (D9 §5.6).

**E. Run the tests and record results (D16 §7.2; D2 §3.5)**
- [ ] Use a known configuration and media in a known state; record hardware, OS build, Sentinel version and build hash, FFmpeg version and build, and Python version.
- [ ] Record the tester, the date, every retest and every anomaly, with the conditions that caused it.
- [ ] Record **expected against actual** for each case, and document every discrepancy (D16 §7.2h; D9 §6).
- [ ] Protect the test records themselves: hash them and keep a copy outside the test machine (D2 §3.5h, §5).

**F. Report (D2 §3.6; D7; D9 §6; D16 §9)**
- [ ] A title with the product and version, a unique report ID on every page, the testing organisation, and author, reviewer and approver with dates.
- [ ] Tool description and test environment; a results summary with anomalies and **limitations**, not just pass/fail (D9 §4).
- [ ] Results by case: description, evaluation criteria, results table, case summary.
- [ ] An error mitigation analysis section: sources of error for each process and their mitigations (D15 §4).
- [ ] An appendix of administrative details (who, when, which machine) and the tool versions used for analysis.

**G. Ongoing work (D9 frequency rules; D15 §5.2; D17 §5.4)**
- [ ] Re-test at every major version, and whenever the hashing module, FFmpeg build or recording path changes.
- [ ] Ship a short **performance-verification** suite that an adopting lab can run in its own environment.

---

## 4. What is NOT publicly available

* **DC3 test requirements and methods.** No public document describing how DC3 (Cyber Forensics Laboratory, or the former DCCI) specifies, tests or accepts a tool was found. The dc3.mil pages returned HTTP 403 to automated access, and search snippets state that DC3 validation reports are restricted to official government use. SWGDE 18-Q-001-2.1 Appendix B confirms only that DC3 reports exist for government-domain users. **DC3's criteria, report format and submission route must be obtained from DC3 directly.** Nothing in this register should be read as a DC3 requirement.
* **DC3 accreditation scope.** Only search snippets were seen (ISO/IEC 17025 through ANAB, for acquisition/extraction and content analysis). The scope certificate was not seen.
* **ISO/IEC 17025:2017** is paywalled, and the ISO page returned 403. Clause 7.2.2 was used only through the SCC summary (D31) and the CFTT quote of the 1999 edition (D2). The normative wording and sub-clauses were not verified.
* **ASTM E3016-18, E2916 (edition unclear), E2825-21 and E3150-18(2023)** are paywalled; only catalogue pages were seen. No ASTM standard on *video recording or retrieval* was found as a published standard. The OSAC CCTV retrieval practice (D21) is a proposed standard that has not been published by an SDO.
* **IEEE Std 829-1998** (used by NISTIR 7103-A) and **IEEE 1012-2016** (cited by 18-Q-001-2.1) are paywalled and were not opened.
* **No CFTT specification exists for network video recorders, stream capture or hashing tools.** A specific search for a CFTT hash-tool specification found none. The CFTT disk-imaging specification on the NIST page is still a 2004 draft (D4), and its assertions document is a 2005 draft (D5).
* **ANAB forensic accreditation requirements** (supplementary requirements for forensic testing labs) were not checked.
* **NIST IR 8387 sections 3.3 onward, FIPS 186-5 key-management sections, and the remaining sections of the SWGDE PDFs marked "Part"** were not read. No requirement is drawn from them.

---

## 5. Claims Sentinel must NOT make, and why

1. **"Validated", "forensically validated" or "court-validated".** Under ISO/IEC 17025 (D31 §7.1; D2 §3.5) validation means a lab confirms that a method is fit for *its* intended use, and labs must verify even third-party results in their own environment (D17 §5.4). A developer cannot validate a tool on a user's behalf. Say instead "tested against the requirements in [test report ID]; results and limitations attached".
2. **"NIST/CFTT tested, approved or certified" or "meets CFTT".** CFTT publishes test results; it does not certify (D1, D7). It has no specification for this tool category (D8), and only its steering committee picks the tools it tests (D1). Claim this only if a CFTT or Federated report actually exists, and then cite it.
3. **"SWGDE compliant", "SWGDE approved" or "OSAC compliant".** SWGDE documents are best practices, and its redistribution policy forbids using SWGDE's name to endorse or promote products (18-Q-001-2.1, cover, item 2). The OSAC CCTV document is only a proposed standard. Say instead "designed with reference to SWGDE 17-I-001-1.1 ..." and list the gaps.
4. **"ISO 17025 compliant" or "ISO 17025 certified".** ISO/IEC 17025 accredits *laboratories*, not software (D30/D31).
5. **"FIPS 140 validated", "FIPS compliant" or "FIPS certified".** Using FIPS-approved algorithms (SHA-256 in FIPS 180-4; Ed25519 in FIPS 186-5) is not module validation. CAVP states that implementing an approved function does not meet FIPS 140 (D29), and CMVP treats non-validated cryptography as giving no protection where agencies need it (D29). Say instead "uses SHA-256 (FIPS 180-4) and Ed25519 (FIPS 186-5 / RFC 8032); no CMVP-validated module claimed".
6. **"Tamper-proof", "immutable log" or "proves the recording is authentic".** A key-less SHA-256 chain detects accidental or partial changes, but anyone with write access can recompute the whole chain (D22 §3.2 item 9). Integrity is not authentication (D10 §4), and video authentication cannot show that the events depicted are genuine (D13 §3). Say instead "tamper-evident against partial edits; chain head should be recorded outside the system".
7. **"Lossless" or "original" for the audio.** G.711 to AAC is a lossy re-encode, and SWGDE states that transcoded or re-encoded versions are not original recordings (D19 §3.1; D18 §4.2.6.1).
8. **"Bit-for-bit copy of the camera's recording" or "identical to the camera".** Sentinel stream-copies the *network stream* into a new container. A stream can be lower quality than the camera's own recording and can lose metadata (D11 §11.3; D21 §8.14.13). Only "elementary video stream unchanged from what was received" can be claimed, and only after the framehash/streamhash test (D14 §12.1).
9. **"Zero error rate".** SWGDE separates an algorithm's negligible collision rate from implementation errors, which must be tested for (D15 Appendix B §2.2). Testing never proves a tool correct in every case (D15 §5.1; D9 §4).
10. **"Admissible" or "meets Daubert".** Admissibility is decided by courts, not by tool testing.
11. **"DC3 approved" or "government lab approved".** DC3's criteria are not public (section 4). Make no such claim unless there is a written DC3 result that the owner is permitted to cite.
12. **"Conforms to NISTIR 8161 / ONVIF export".** Sentinel writes MPEG-TS, not the MP4/ONVIF export profile, and does not embed per-frame UTC timestamps in the hashed files (D23 §1).

## 6. Citation check (2026-12-11)

These key citations were checked a second time against the text of the source documents, after the register
was written. The documents were fetched from the URLs in section 1, and their text was extracted locally (PDF
text extraction; the CFTT document is a Word file).

| Citation | Result |
|---|---|
| SWGDE 18-Q-001-2.1 §5.1.2.5, §5.1.3, §5.4.2, §5.6 (headings and testing approach) | Confirmed |
| SWGDE 18-Q-001-2.1 §6, what test documentation should include | Confirmed: purpose and scope, who, date, procedure or scenarios, datasets with expected results, results with anomalies and their significance, identified limitations |
| SWGDE 17-I-001-1.1 §6.5, proprietary software not recommended for verifying integrity | Confirmed |
| SWGDE 23-V-001-1.2 §6.3.3, stream copy preferred when isolating streams | Confirmed |
| SWGDE 08-A-001 v2.5 §4.2.5, §4.2.6.1, §7.1.1, native encoding / PCM / limiting conversions | Confirmed |
| NIST IR 8387 §3.2, hashes stored separately where people with access to the evidence cannot change them; hash chains named as useful | Confirmed |
| NISTIR 7103A, April 2004, "Test Plan, Test Design Specification, Test Case Specification" | Title and date confirmed. That it follows IEEE 829 is inferred from the document names, not stated on the NIST page |
| CFTT General Test Methodology v1.9 (2001-11-07): seven-step approach; §3.3 each assertion is "an independent, complete, testable statement"; §4 results must be repeatable and reproducible | Confirmed |

The other citations in section 2 rest on the first read only.
