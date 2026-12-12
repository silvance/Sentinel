# F-LOG-1 re-run: the independent verifier and the rules of docs/12 (TC-LOG)

Fix branch `fix/log1-verifier-rules`, fix commit e824919, on the validation base 0cb3d91 (Sentinel 0.3.33).
Run 2026-12-12 UTC on the same PC as the 0.3.33 validation (Windows 11, Python 3.14.3, SQLite library 3.50.4).
This records a test re-run. It does not validate or certify Sentinel or the verifier.

## 1. The finding

F-LOG-1 (validation/results/integrity/REPORT.md section 4.3): `tools/sentinel_verify.py` lacked rules that
docs/12 makes normative. In TC-LOG-22..27 Sentinel said ALTERED and the verifier said CONSISTENT. TC-LOG-26
changes a covered evidential value (a gap's `detail`).

Cause: the verifier's ledger rules were written alongside Sentinel's code, before docs/12, and the hardening
of 2026-12-11 added rules to Sentinel and docs/12 only. Those rules were tested only against Sentinel
(`tests/unit/test_ledgerchain_hardening_1211.py`), so nothing failed.

## 2. Commands

From the repository root, with `PYTHONPATH="src;tests;tests/unit;tests/integration"` and the project's Python:

```
python validation/tests/integrity/make_site.py <empty work folder>
python validation/tests/integrity/tc_log.py <work folder>
```

`tc_log.py` and its criteria are unchanged (criteria commit dd590e0). It writes
`validation/results/integrity/tc_log_results.json`. After each run here that file was copied into this folder,
and the committed 0.3.33 file was restored unchanged.

One site was made with `make_site.py` and used for all three runs. Each case works on its own copy of it.

## 3. Results

| Run | Code | Verifier verdicts | Files |
|---|---|---|---|
| before | 0cb3d91 (unfixed) | 22/28 PASS; TC-LOG-22..27 FAIL (CONSISTENT, expected ALTERED) | `tc_log_results_before.json`, `tc_log_console_before.txt` |
| after, run 1 | e824919 | 28/28 PASS | `tc_log_results_after_run1.json`, `tc_log_console_after_run1.txt` |
| after, run 2 | e824919 | 28/28 PASS | `tc_log_results_after_run2.json`, `tc_log_console_after_run2.txt` |

* Sentinel and the standard-tools procedure gave their expected verdicts in all 28 cases in all three runs.
* TC-LOG-01..21 and 28 kept their verdicts in all three checkers.
* After the fix, in every case where both programs say ALTERED, they name the same first position. The first
  codes are the same too (TC-LOG-15 and 16: `anchor_mismatch` and the verifier's name for it, `head_mismatch`).
* `tc_log_before_after.json` puts the before and after verdicts of each case side by side.

| Case | Expected (S / V) | Before (V) | After (S and V, first problem) |
|---|---|---|---|
| TC-LOG-22 entry for the uncovered table `exports` | A / A | CONSISTENT | illegal_entry @64 in both |
| TC-LOG-23 `run_started` for `segments` | A / A | CONSISTENT | illegal_entry @64 in both |
| TC-LOG-24 `protection_gap` with data null | A / A | CONSISTENT | illegal_entry @64 in both |
| TC-LOG-25 open gap attempts 1 -> true -> 1 | A / A | CONSISTENT | illegal_change @64 in both |
| TC-LOG-26 gap detail member 0 -> false, a note added | A / A | CONSISTENT | illegal_change @64 in both |
| TC-LOG-27 extra data member, then the true snapshot | A / A | CONSISTENT | illegal_entry @64 in both |

## 4. Regression tests

* `tests/unit/test_ledgerchain_hardening_1211.py`: every test now also runs the verifier (its own process,
  `python -I`) on the same database and requires the same result. The attack entries are written as text and
  hashed with hashlib (`tests/unit/verifier_parity.py`), not with Sentinel's encoder.
* `tests/unit/test_verifier_rule_parity.py`: the other rule tests that ran against Sentinel only
  (`test_ledgerchain.py`: forged appended entries C1, structural entries, the documented limit, discrepancy,
  restarted chain, the rule functions; `test_ledgerchain_review_1112.py`: malformed entries, unexpected value
  types, genesis counts, the saved-head rules of 9.4), plus the docs/12 rules that had no test (8.1, 8.2, 8.4,
  8.5, 8.6, 8.9, 8.10, section 7 true/false and notes, removed tables, an entry numbered below 0). Each case
  runs both programs: same result, same first position, same codes at it.
* `tests/unit/test_verifier_spec_conformance.py`: the verifier's tables against docs/12's `<!-- spec:... -->`
  tables (covered columns, sealed states, run-end columns, kinds and their tables, the section 7 table row by
  row, the anchor-line pattern, the worked example, the finding codes).

| Tests (the three files, as committed with these results) | Unfixed verifier (0cb3d91) | Fixed verifier (e824919) |
|---|---|---|
| result | 27 failed, 77 passed, 1 xfailed | 104 passed, 1 xfailed |
| file | `regression_tests_on_the_unfixed_verifier.txt` | `regression_tests_on_the_fixed_verifier.txt` |

The expected failure (xfail) is Sentinel's side of the "entry numbered below 0" case (section 6).

Also run, all passing: `tests/unit/test_independent_verifier.py` (31),
`tests/integration/test_independent_verifier_media.py` (1), `tests/unit/test_ledgerchain.py`,
`test_ledgerchain_review_1112.py`, `test_ledgerchain_spec_conformance.py`. The verifier still parses with the
Python 3.8 grammar (`ast.parse(..., feature_version=(3, 8))`). It was not run on a Python 3.8 interpreter (none
is installed on this PC).

## 5. docs/12, section by section, and the verifier's coverage

"Before" is the verifier at 0cb3d91, "after" at e824919. "yes" means the rule is implemented as docs/12 words
it. Informative text is not listed.

| docs/12 | Rule | Before | After |
|---|---|---|---|
| 2 | `kind`, `ref_table`, `ref_key` equal the record's kind, table, key (`entry_index_altered`) | yes | yes |
| 2 | `ledger_chain_pending` is not evidence; used only by 9.5 and 9.6 | yes | yes |
| 3 | seven members with their JSON types; `true`/`false` are not integers | yes | yes |
| 3 | `key` is null exactly when `table` is null | **no** | yes (9.2 step 8.1) |
| 3.2 | canonical JSON (RFC 8785) and its three deviations | yes | yes |
| 3.3 | times compared only in the written form, one to six fraction digits; otherwise no comparison holds | partly (looser forms read) | yes |
| 4 | prev_hash and entry_hash | yes | yes |
| 5.1 | covered tables, columns and their order; sealed states; run-end columns | yes (copied from the code) | yes (compared with docs/12 by a test) |
| 5.2 | snapshot = the covered columns; equality by canonical JSON | yes | yes |
| 6.1 | the kinds | yes | yes |
| 6.1 | the table(s) each kind may name | **no** | yes (8.2) |
| 6.1 | `row_uncovered` is not a valid kind | yes | yes |
| 6.2 | row kinds: data never null | yes | yes (8.9) |
| 6.2 | `genesis`, `discrepancy`, `protection_gap`: data an object | **no** (null data ignored) | yes (8.4) |
| 7 | every pair of consecutive entries of a row, any kinds; a missing member is null | yes | yes |
| 7 | insert-only (`events`, `clock_observations`) | yes | yes |
| 7 | raise-only: a is null or the number 0, b the number 1; `true`/`false` are not numbers | **partly** (accepted true/false) | yes |
| 7 | free, write-once, set-once, while-running, write-once-while-running, while-open | yes | yes |
| 7 | count-up-while-open: integers, not `true`/`false`; b >= a | **partly** (accepted true/false) | yes |
| 7 | notes-while-open: JSON object text; earlier members equal as canonical JSON; a removed member is a change; at least one listed note added, a string of at most 64 code points | **partly** (Python equality: 0 == false; a removed member only through an exception) | yes |
| 7 | placeholder-reason-while-open | yes | yes |
| 7 | transition pairs | yes (unhashable values only through an exception) | yes |
| 7 | no check across a discrepancy of the row | yes | yes |
| 8.1 | anchor line pattern; white space stripped; blank lines skipped; non-matching line a note; non-ASCII bytes replaced; LF line ends | partly (also split lines at other control characters) | yes |
| 8.2 | heads on a drive: file or folder and its parents; anchor-log heads with saved time and camera; manifest head only with integer seq and 64-hex hash | yes | yes |
| 8.2 | a drive where nothing is found: a note | **no** (result unaffected) | yes |
| 8.3 | local heads: anchor log, `status.json` (seq an integer, hash a string, saved time `generated_utc`), `--expect-head` (case ignored); always compared; `--no-local-anchors` | partly (`status.json` seq true/false accepted) | yes |
| 9.1 | database read-only; `chain_missing`; `chain_empty`; end and pending read together | yes | yes |
| 9.1 | missing database | NOT CONFIRMED (exit 2), as the command line | unchanged (docs/13 7.1) |
| 9.2 steps 1-7 | entry_missing, entry_unreadable, entry_out_of_place, link_broken, entry_altered (each stops the pass), entry_index_altered, log name and start time | yes | yes |
| 9.2 step 8.1 | unknown kind; table present/absent for the kind; key null exactly when table null | **partly** (key not checked) | yes |
| 9.2 step 8.2 | table covered, kind listed for it | **no** (TC-LOG-22, 23) | yes |
| 9.2 step 8.3 | genesis only at 0; adopted only after genesis or adopted | yes | yes |
| 9.2 step 8.4 | structural kinds: data an object | **no** (TC-LOG-24) | yes |
| 9.2 step 8.5 | genesis `pre_existing_rows`: absent, null, or an object of integers | **partly** (non-objects only through an exception; true and 1.5 accepted) | yes |
| 9.2 step 8.6 | `previous_chain_missing` neither absent, null nor false: `chain_restarted`; adopted-rows note | **partly** (truthiness: 0 and "" missed) | yes |
| 9.2 step 8.7 | `discrepancy_recorded`; remember (data.table, data.key) as text | yes | yes |
| 9.2 step 8.8 | `protection_gap` | yes | yes |
| 9.2 step 8.9 | row kind with null data | yes | yes |
| 9.2 step 8.10 | data exactly the covered columns (run-end columns exactly when ended_utc is set); segments sealed | **no** (TC-LOG-27) | yes |
| 9.2 step 8 | a value that makes a rule impossible to evaluate: `illegal_entry`, never a stop | yes | yes |
| 9.2 steps 9-11 | links from `recording_log_started`; heads compared; head of the log | yes | yes |
| 9.2 | note "checks after the first broken entry" when the pass stopped | given whenever any problem was found | yes |
| 9.3 | heads at or past `verified`: `log_truncated` | yes | yes |
| 9.4 | links (from `event` entries only, JSON object text, 64-hex chain, integer chain_seq), "linked", which heads are compared, heads of another log in order, drives not compared | yes | yes (detail read as strict JSON, times in the written form) |
| 9.5 step 1 | all of a key's entries; unreadable entries and data that is not an object skipped | yes | yes |
| 9.5 step 2 | section 7 for each pair, except across a discrepancy; impossible value: `illegal_change` | yes | yes |
| 9.5 step 3 | the table or a covered column cannot be read: `table_altered` | **partly**: a covered table that no longer exists was skipped (a later table: only a note, CONSISTENT) | yes |
| 9.5 step 3 | record_deleted, record_unsealed, record_altered, not_yet_protected (pending and allowed by section 7) | yes | yes |
| 9.6 | rows with no entry: not_yet_protected or record_unlogged; missing table: note (last five) or table_missing; unreadable columns: table_altered | yes | yes |
| 9.7 | files (`--check-files`) | not done (docs/13 section 4) | not done |
| 10 | results and exit statuses; first problem = lowest position, no position last | yes (exit 3 reported as 2; two code names differ; docs/13 section 5) | yes |

Rules that were missing or partial, by TC-LOG case: 8.2 (TC-LOG-22, 23), 8.4 (24), section 7 true/false
(25), section 7 notes compared as canonical JSON (26), 8.10 (27). Found missing besides those, with no
TC-LOG case: 8.1 (key), 8.5, 8.6, raise-only true/false, and 9.5 step 3 for a removed table. The last one
let a dropped `archive_drive_sessions` table with entries pass the verifier as CONSISTENT; Sentinel said
ALTERED (`table_altered`). Test: `test_a_dropped_later_table_that_has_entries_is_altered_in_both`.

## 6. docs/12: a gap, and the places that needed reading

**A gap in docs/12 (reported, not changed).** 9.2 checks the entries numbered 0 to the highest number. Nothing
in docs/12 reports an entry numbered below 0, and Sentinel's check ignores one in pass 1. But 9.5 and 9.6 still
count it as the row's entry. Reproduced: a row added to `events` with SQLite, plus an entry numbered -1 holding
its values, is INTACT for Sentinel. Before the fix the verifier said ALTERED only by accident ("entry 0 is
missing", which was false). It now reports `illegal_entry` with no position and a message that says so. The
rule belongs in docs/12 9.2 and in Sentinel's check. That is a change to the normative spec and to Sentinel's
code, outside this fix, and was not made. Tests: `test_an_entry_numbered_below_zero_is_altered_for_the_verifier`
(passes) and `..._for_sentinel` (marked as an expected failure until Sentinel and docs/12 are changed).

**Places where docs/12 allows more than one reading.** The verifier follows the text; docs/13 section 7.2 gives
each in full.
1. 8.10 "not exactly a snapshot": read as its two listed conditions (member names, segment state). Missing
   members count ("exactly"). Value types are left to section 7.
2. "TEXT holding a JSON object" (section 7 notes, 9.4 links): JSON of RFC 8259, so NaN and Infinity are not
   JSON. Sentinel's code accepts them. The recorder never writes them there.
3. raise-only "the number 0 / 1": REAL 0.0 and 1.0 count; true and false do not.
4. raise-only "every table that has the column": only tables whose covered columns include it. Sentinel's code
   applies it to every table. 8.10 already rejects such an entry, so the results are the same.
5. 8.7 "taken as text" for a value that is not a string: Python `str()`, as Sentinel does.
6. 3.3 time form: only the written form is compared. Sentinel's code reads looser forms.
7. 9.5 "each key that has entries": entries with a null `ref_key` belong to no key (Sentinel does the same).

**Where Sentinel's code differs from docs/12** (found here, not changed): `status.json` seq `true`/`false`
accepted (8.3); items 2 and 6 above; the entry numbered below 0. None changes the result for a log the recorder
wrote.

## 7. What a user would notice

Nothing on the operator's screens. An examiner who runs `sentinel_verify.py ledger` now gets ALTERED for logs
that break the rules of docs/12 listed above, as Sentinel's own check does, and ALTERED for an entry numbered
below 0, which Sentinel's check does not report. A drive with nothing to compare now also gets a note saying
so. Genuine logs give the same results as before (TC-LOG-01..03, and all genuine cases of the unit tests).


## Addendum (2026-12-12, after review): the entry numbered below 0

The gap in section 6 was closed after this report: docs/12 9.2 now has step 0, and Sentinel's check reports an
entry numbered below 0 as `illegal_entry`, with no position, as the verifier does. The expected failure in
`test_verifier_rule_parity.py` is now an ordinary test and passes. Run on the fixed code: the chain, verifier,
parity and conformance unit tests, 256 passed. The TC-LOG results above were not re-run for this change (no
TC-LOG case uses such an entry).
