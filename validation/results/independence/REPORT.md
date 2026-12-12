# Is tools/sentinel_verify.py independent? (Sentinel 0.3.33, dc33229)

## 1. Answer
- **An independent implementation only in a narrow sense.** It is one separate file that imports only the standard library (IND-01: 15 modules, all stdlib, no `sentinel`). Its tests run it with `python -I`, so it cannot load Sentinel's code.
- **Not independent in:**
  - authorship: same developer, an AI assistant, in the same session;
  - source of specification: written from the code, and its tables are copied from it;
  - run-time libraries: Python, OpenSSL, SQLite;
  - picture decoding: FFmpeg.
- **It does not implement the normative specification.** It lacks six rules of docs/12, and gives the opposite verdict from Sentinel on six crafted logs (TC-LOG-22..27).
- **No independent external evaluation has taken place.** No external party has reviewed, written or tested the verifier or Sentinel. This validation work was done by the same kind of AI assistant, at the owner's request, so it is not an external evaluation either.

## 2. Shared dependencies (IND-01, measured)
| Dependency | Sentinel | Verifier | Common-mode risk / mitigation measured |
|---|---|---|---|
| Interpreter | Python 3.14.3 | same interpreter in every test (it claims 3.8+; untested on other versions) | version-specific behaviour shared |
| SHA-256 | hashlib on OpenSSL 3.0.18 | same | Windows CNG agreed: 16 sealed + 40 drive files (TC-INT), 65/65 chain entries (TC-LOG-std) |
| SQLite | SQLite library 3.50.4 | same | the standard procedure also read through it (no shell installed) |
| JSON string escaping | json C encoder (`encode_basestring`) | `json.dumps(ensure_ascii=False)`, the same C code | shared |
| JCS numbers | repr() digits, then ECMAScript placement | the same algorithm, transliterated | RFC 8785 App. B: 24/24 in both (IND-05) |
| Key order | UTF-16-BE sort | same | shared |
| Picture hashes | FFmpeg `-f framehash -hash sha256`, same options | same | FFmpeg 9.0.1 (PATH) reproduced the lists exactly, but it is the same decoder family |

## 3. Shared assumptions
- **Copied tables (IND-02, measured).** These are identical to `sentinel/ledgerchain.py`:
  - the covered columns of all 9 tables and their primary keys;
  - the sealed states;
  - the 24 kinds and the 3 structural kinds;
  - segment write-once columns;
  - the 4 set-once rules and their state moves;
  - the later-added tables.

  docs/13 §7.1 says the verifier "copies them from there". It has no per-table kind list (docs/12 8.2) and no snapshot-shape check (8.10).
- **Written alongside the code, not from docs/12.**
  - Its header says "Specification: docs/07 … and the top of src/sentinel/ledgerchain.py (docs/12 when it exists)". docs/13 §1 says "Where the written specification and Sentinel's code differ, it follows the code".
  - Commit 3c8aaa6 (verifier, 2026-12-11 18:45 −0600) came 2 minutes before 5315fbf (docs/12 plus the ledgerchain hardening).
  - The six missing rules are exactly that hardening.
  - Drive formats have no written specification; it follows `export/manifest.py` and `archive/index.py`.
- **Same developer.** Sentinel's code, docs/12, docs/13, the verifier and both sets of tests were all written by the same AI assistant (commit trailer "Co-Authored-By: Claude Opus 5.5"), under one owner account.
  - The owner's intent is therefore interpreted once, by one author. "What the recorder never does" (§7) is a single reading of the code.
- **Canonical JSON implemented twice from the same RFC.** Both versions use the same digit source, escaping function and sort.
  - The 5,000-double comparison shows they are the same algorithm, not that either is right.
  - Correctness evidence: the RFC's 24 number samples (IND-05), the self-test's known answers, and docs/12's worked example (same author).
- **Test attack data shares Sentinel's code.** `_rebuild_chain` and the forged-entry test build their records with `lc.canonical_json`, `lc.entry_hash`, `lc.make_record` and `lc.projection`.
  - TC-LOG avoided this by editing records as text and hashing with hashlib.

## 4. Common-mode failures (both agree, both wrong or both blind)
| # | Scenario | Run? | Outcome |
|---|---|---|---|
| CM-1 | A defect in OpenSSL's SHA-256 | no (cannot be induced) | Both would compute the same wrong hashes and the chain would still look self-consistent. Ruled out on this PC for these data by Windows CNG agreement (TC-INT, TC-LOG-std). |
| CM-2 | An MP4 re-timed by remux (`-itsscale 2`) | **yes, IND-03** | Duration 7.4 s became 14.73 s. Sentinel's content hash unchanged; verifier `frames` CONSISTENT. Both say "the same pictures"; neither covers timing. |
| CM-3 | Audio track added to an MP4, lists and form rewritten | **yes, TC-EXP-11** | Sentinel's content hash, the verifier and FFmpeg's framehash all report no change. Only the log hash detected it. |
| CM-4 | A decoder quirk: damaged or crafted pictures decoded identically, or differently across FFmpeg versions (docs/13 §4) | no | Both rely on FFmpeg. A decoder-independent reference (e.g. the H.264 JM reference decoder) was not available. |
| CM-5 | An evidential value in an uncovered table or column | **yes, IND-04 / TC-LOG-05** | `export_items.sha256` of the MP4s edited: Sentinel INTACT, verifier CONSISTENT. Also blind for: segments `last_audit_utc`, `content_hash_attempts`, `finalize_attempts`, `last_finalize_error`, `updated_utc`; runs `gap_recorded`, and `last_stream_time_s` while running; the tables drives, export_batches, export_items, archive_indexes, schema_meta. |
| CM-6 | A shared misreading of the recorder's rules: rule-conforming forged entries, e.g. a forged retention_decided/retention_updated pair with `local_deleted_utc` set, then the original deleted | no | Expected INTACT in both with no later external head: the documented key-less limit, and the same rule table in both. Conversely, a real recorder change the rules forbid would be a shared false ALTERED. |
| CM-7 | JCS digit placement wrong for some exponent range | measured only on the 24 RFC samples (all correct) | Both would accept their own non-RFC text, and both would reject a log repaired by an RFC-conformant third-party tool. |
| CM-8 | A database copied without its `-wal` file | no | Both read the same stale snapshot and say INTACT for it. Only a later saved head (log_truncated) would show it. |

## 5. What standard third-party tools alone can reproduce (without trusting Sentinel or its developer)
| Check | Reproducible? | Evidence |
|---|---|---|
| File SHA-256 of sealed files and copies | yes: Get-FileHash, certutil (certutil not for 0-byte files) | TC-INT |
| SHA256SUMS, custody-form value, list hashes against the log | yes | TC-EXP SUMS / FORM / LOG |
| Chain hashes, links and saved heads | yes: sqlite3 shell + PowerShell/.NET, procedure in std_chain_check.ps1 | TC-LOG, 65/65 entries; matched Sentinel on every chain-level case |
| Sealed segments against the chain and the files | yes: ConvertFrom-Json + Get-FileHash | TC-LOG-04, 18, 28 |
| Kinds, §7 transition rules, the other tables, other-log rules | **no**: needs a program; a third implementation from docs/12 is required | TC-LOG-10, 19–27 not seen by std |
| Per-picture hashes | with FFmpeg's framehash (a third-party tool) | matched the lists exactly, but **the same decoder**, so a consistency check, not decoder independence |
| Who wrote the log | no tool can (no key; STD-SWGDE-V-04) | — |

## 6. Classification of the existing verifier-related tests
- **C** = correctness: the expected outcome comes from ground truth independent of both implementations (a known manipulation, a documented rule, a published vector).
- **K** = consistency: two implementations agreeing, or the same author's code against the same author's docs.
- **S** = structural property.

| Test | Class | Note |
|---|---|---|
| test_canonical_json_is_the_same_text_as_sentinels | K | no RFC vectors in it (IND-05 adds them) |
| test_the_verifier_imports_nothing_from_sentinel | S | import isolation only |
| test_genuine_log_is_consistent_in_both | C verdict / K head values | genuine by construction |
| test_edited_ledger_row_is_found_by_both | C detection / K code and position | |
| test_edited_chain_entry_is_found_by_both | C / K | re-hash uses `lc.entry_hash` |
| test_deleted_and_reordered_chain_entries_are_found_by_both | C / K | |
| test_truncated_chain_is_found_by_both | C / K | |
| test_rebuilt_chain_differs_from_the_head_on_the_drive_in_both | C / K | attack built with Sentinel's encoder |
| test_chain_rebuilt_from_a_new_first_entry_is_not_confirmed_by_either | C / K | same |
| test_forged_appended_entry_breaking_the_recorder_rules_is_found_by_both | C / K | forged with `lc.make_record`/`projection` |
| test_row_added_outside_the_recorder_is_found_by_both | C / K | |
| test_protection_gaps_are_not_confirmed_by_either_and_illegal_changes_across_them_are_found | K | expected statuses from Sentinel's semantics |
| test_missing_or_unreadable_database_cannot_be_checked | C | docs/13 exit codes |
| test_genuine_archive_drive_is_consistent_and_matches_sentinels_records | C verdict / K file list | |
| test_archive_drive_documented_only_by_the_journal_is_consistent | C / K | |
| test_changed_byte_in_an_archived_video_is_found | C | |
| test_deleted_archive_file_is_found_and_sentinel_marks_it_lost | C | |
| test_added_file_on_archive_drive_is_found | C | |
| test_altered_file_with_its_checksum_line_rewritten_still_disagrees_with_the_index | C | |
| test_files_sentinel_and_the_os_add_outside_the_lists_are_not_problems | C | against the docs/13 exception list |
| test_a_folder_that_is_not_a_sentinel_drive_cannot_be_checked | C | |
| test_genuine_review_export_is_consistent_and_matches_sentinels_records | C verdict / K values | |
| test_tampered_review_export_is_found [byte, delete, add] | C | |
| test_review_drive_with_two_exports_and_a_later_picture_check_record | C (no false alarm) | makes only ONE export despite its name |
| test_frames_agree_with_sentinels_per_picture_list_and_content_hash | K (match) / C (changed list line, wrong order) | same FFmpeg on both sides |
| test_frames_without_ffmpeg_cannot_be_checked | C | |
| test_build_puts_the_verifier_in_the_program_folder | S / K | |
| test_drive_check_handles_a_copy_made_elsewhere | C | |
| test_the_custody_form_is_checked_against_the_drive_not_ignored | C | |
| integration test_real_recordings_review_drive_pictures_and_log | K (pictures, heads) / C (genuine verdict) | |
| test_ledgerchain_spec_conformance.py (12 tests) | K | docs/12 tables parsed and compared with the same author's code; the worked example is hashed with hashlib once, but was written by the same author |
| test_ledgerchain_hardening_1211.py | Sentinel only | no verifier counterpart, so F-LOG-1 went unnoticed |

## 7. Independent implementation vs independent external evaluation
- **"Independent implementation" here means only:** a second code base that does not import the first.
- **It does not mean:**
  - written by another person;
  - written from the specification alone;
  - free of shared libraries or a shared decoder;
  - kept in step with the normative spec (it is not: F-LOG-1).
- **"Independent external evaluation"** would mean that a party with no stake in Sentinel (NIST CFTT, DC3, a government laboratory) evaluated it against its own test method, data and tools. **That has not happened.** Neither the tests in the repository nor this validation package are an external evaluation.
- **What would strengthen independence** (stated, not done):
  - a third implementation written by someone else from docs/12 only;
  - running Sentinel's hardening tests against the verifier as well;
  - attack fixtures built without Sentinel's code (as TC-LOG does);
  - a decoder-independent per-picture reference;
  - an external review of the verifier's code.

Artifacts: `ind_checks_results.json`, `jcs_rfc8785_results.json`; scripts `validation/tests/integrity/ind_checks.py` and `jcs_rfc_kat.py`.
