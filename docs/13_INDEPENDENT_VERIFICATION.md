# 13 — Independent verification (`sentinel_verify.py`)

Added 2026-12-11 (hardening). Nothing here claims forensic validation.

## 1. What it is

`sentinel_verify.py` is a second implementation of Sentinel's own checks, for cross-checking. An examiner can
run it without Sentinel. It checks:

* a review drive or an archive drive, or a copy of either;
* the per-picture fingerprint list (`.framehash.txt`) of a video;
* a recording log (`sentinel.db`).

It is one Python file. It uses only the Python standard library (3.8 or later) and imports nothing from
Sentinel. It is short enough to read in about an hour. Its recording-log rules follow docs/12, the normative
specification of the chain (since fix F-LOG-1 of 2026-12-12; before, they had been written alongside Sentinel's
code and six rules of docs/12 were missing). The drive formats have no separate specification; there it follows
Sentinel's code (end of section 7). Section 7 lists where docs/12 needed reading, where the verifier is stricter
than docs/12, and where Sentinel's code differs from docs/12.

It was written by the same developer as Sentinel, and it uses the same Python, SQLite, OpenSSL and FFmpeg
(validation/results/independence/REPORT.md). It is a second implementation, not an independent evaluation.

It is **not a validation**. When the two programs agree, two implementations read the same formats the same
way. That does not prove either of them right, and it says nothing about whether what Sentinel recorded was
true. A validator who wants independence should also read the file, or write a third implementation from
docs/12 and section 7 below.

Where it is:

* in the program folder: `tools\sentinel_verify.py`. The build copies it there, and `BUILD-MANIFEST.json`
  lists it with its SHA-256;
* in the source repository: `tools/sentinel_verify.py`.

It is not written onto review drives. Adding it would need a change to the export code: a file outside the
checksum lists, and a fixed copy per export. That change was left out on purpose, because the export code was
being changed elsewhere at the same time. Give the examiner the file from the program folder, together with its
SHA-256 from `BUILD-MANIFEST.json`.

## 2. How to run it

Work on a copy, or behind a write blocker. The tool never writes to what it checks: it reads files, and it
opens the database read-only (`mode=ro`). Even so, nothing should be able to change the original.

```
python sentinel_verify.py drive  E:\
python sentinel_verify.py drive  "D:\Sentinel transfers\SSD_1_2026-11-26"
python sentinel_verify.py frames E:\Recordings\2026-11-09\140000-150000_EST_UTC-0500.mp4  seg1.framehash.txt  seg2.framehash.txt
python sentinel_verify.py ledger C:\copy\sentinel.db --anchors-from E:\ --anchors-from F:\
python sentinel_verify.py ledger C:\copy\sentinel.db --expect-head 1234:<64 hex digits>
```

* `drive` takes the top folder of the drive, or of the folder it was copied into.
* `frames` takes a video, then one or more fingerprint lists:
  * for an original, its own `.framehash.txt`;
  * for a review MP4, the lists of the originals it was made from, in time order. The manifest's
    `derivatives[].sources` gives the originals; each original's `files[].framehash_path` gives its list.
  * `--ffmpeg PATH` picks the FFmpeg to use. The default is `ffmpeg` on PATH. Sentinel's program folder has
    one in `ffmpeg\`.
* `ledger` takes the database. Copy `sentinel.db` together with its `-wal` file if there is one, or copy it
  while the recorder is stopped. The options are:
  * `--anchors-from DRIVE` (repeatable): the log must match the heads saved on that drive;
  * `--expect-head SEQ:HASH` (repeatable): a head saved elsewhere, such as a diagnostic report or a head
    written on a custody form;
  * `--camera ID`: the camera of this log, so heads of other cameras on a shared drive are told apart. By
    default it is the only camera named in the log;
  * `--no-local-anchors`: ignore `chain_heads.log` and `status.json` beside the database. By default they are
    compared too, as Sentinel does.
* `--json` with any command prints a machine-readable report instead of text.

## 3. What each command checks

### `drive`

For each review export (`Manifests/<export>/`):

* every file in `SHA256SUMS.txt`, `Export_Manifest.json` (`files[]`, `documents[]`) and `Export_Manifest.csv`
  is present, and its SHA-256 and size are as listed;
* the three lists agree with each other, and `SHA256SUMS.txt` lists the JSON manifest;
* each original's SHA-256 equals the sealed SHA-256 the manifest gives for it (`originals[].sealed_sha256`);
* `recording_log_head` is reported.

For each camera on an archive drive (`Sentinel/<camera>/INDEX/`):

* every file in `archive_index.json` (`copies[]` and `carried_forward[]`), `SHA256SUMS.txt` and
  `archive_index.csv` is present, with its SHA-256 and size;
* the three lists agree with each other;
* every line of `verified_journal.csv`:
  * if the index lists the same file, the line must give the same SHA-256;
  * a line written after the index (a copy verified since then) must be on the drive, as listed;
  * a line written before the index, for a file the index no longer lists, is a copy the recorder found
    missing or damaged and dropped. It is a note, not a problem;
  * a last line without a line end (torn by a power cut) is ignored, as Sentinel does;
* every head in `chain_heads.log` is reported.

On the whole drive, every file must be in a list. The only exceptions are files Sentinel or the operating
system puts there on purpose, outside the lists:

* the lists themselves;
* `SENTINEL_DRIVE.json`, `START HERE.txt` and `Sentinel/README_ARCHIVE.txt`;
* everything under `1 - Watch the recordings/`: day playlists and date-and-time captions, which only point
  at the recordings;
* playlists left from 0.3.21 and older (`Sentinel/<camera>/Playlists/`);
* files set aside after a failed read-back (`.unverified-`, also in `set_aside_files[]`);
* unfinished copies (`.partial`);
* `Content_Verification_*.json`. Its results are reported as a note;
* `System Volume Information`, `$RECYCLE.BIN` and similar at the top of the drive; `Thumbs.db`,
  `desktop.ini` and `.DS_Store` in any folder.

Some of these get a note in the report; none counts as a problem. Their contents are not checked.

**The chain-of-custody form** (`Chain_of_Custody_<stamp>_<id8>.txt` at the top of a review drive, since the
hardening of 2026-12-11) is also in no list, so its bytes are not protected. What it states is checked instead:
* the export ID written on it must be an export on the drive;
* the SHA-256 of `SHA256SUMS.txt` written on it must equal that file's SHA-256 now.

A form that disagrees is a problem (`custody_form_mismatch` or `custody_form_unmatched`, result ALTERED): either
the list was changed after the form was made, or the form itself was changed. Anything else on the form (names,
signatures, hand-overs written in later) is not checked.

A review export that did not finish has no lists yet; its files are written last. Its videos and originals
are therefore reported as not listed, and the result is ALTERED: nothing on the drive vouches for them.
Sentinel finishes such an export when the drive is next connected to the recording computer.

The SHA-256 of each list is printed. No list on the drive covers the lists themselves. Compare them with the
values in Sentinel's log:

* for a review export, the chained `export_complete` event holds `manifest_sha256` and `sums_sha256`;
* for an archive drive, the log holds every copy's path and SHA-256 in `archive_copies`, which is chained.

### `frames`

* It runs FFmpeg with the options Sentinel uses: `-map 0:v:0 -an -sn -dn -fps_mode passthrough -f framehash
  -hash sha256`. FFprobe cannot hash decoded pictures, so FFmpeg is needed. Without FFmpeg the result is NOT
  CONFIRMED.
* Picture by picture, it compares the SHA-256 of each decoded picture with the list, or with the lists joined
  in the order given.
* It prints the "content SHA-256" of both. This is the SHA-256 of the per-picture hashes joined by line ends,
  the value in the manifests (`content_sha256`).
* Only the hash column is compared. The time stamps in the list depend on the container: a `.ts` original
  and its MP4 differ there, and their pictures do not.

### `ledger` (chain formats 1 and 2)

Version 2 of the tool (branch `feature/native-audio`, 2026-12-11) reads chain format 2 (docs/12 section 3.1):
the table `audio_files` (the camera's own sound files) is covered, its kinds are `audio_sealed` and
`audio_updated`, and its only allowed change is `local_deleted_utc` set once. It was implemented from docs/12, not
copied from Sentinel. It checks a sound file's row and chain entry in the log, and on a drive or in an export the file
against the lists like any other file; it does not read inside the Matroska file, so it needs nothing for a
particular sound format (G.711, or L16 as the deployed camera sends it). Version 1 of the tool, like Sentinel 0.3.32, reports a log with format-2 entries ALTERED
at the first one (measured: "not in the canonical record format", exit status 1), never CONSISTENT.

1. Structure:
   * entries are numbered 0, 1, 2… with none missing;
   * each record is the canonical JSON (RFC 8785) of the seven members `v, seq, utc, kind, table, key, data`,
     with the right types, written exactly as stored; `v` is 1 or 2, and it is 2 exactly for an entry whose
     table is `audio_files` (otherwise the entry is a problem);
   * `seq` in the record equals the entry number;
   * the look-up columns (`kind`, `ref_table`, `ref_key`) equal the record.
2. Links and hashes: `prev_hash` is the previous entry's hash (64 zeros for entry 0), and
   `entry_hash = SHA-256(prev_hash as ASCII || record as UTF-8)`. The check stops at the first break, as
   Sentinel's does.
3. Entries the recorder never writes (docs/12 9.2 step 8):
   * every kind is a known one; its `table` and `key` are null exactly for the kinds that describe the log
     itself; any other kind names a covered table that docs/12 lists the kind for;
   * `genesis` only at 0, and `adopted` only directly after `genesis` or `adopted`;
   * `genesis`, `discrepancy` and `protection_gap` entries hold an object; the genesis row counts are integers
     (true and false are not);
   * a row entry holds exactly the covered columns of its table: a run's `last_stream_time_s` exactly when
     the run has ended, a segment only in a sealed state;
   * `discrepancy` entries (the recorder found a change made outside it) are reported as problems;
   * a `genesis` whose `previous_chain_missing` is anything but absent, null or false is a problem;
   * `protection_gap` entries make the result NOT CONFIRMED;
   * an entry numbered below 0 is a problem (docs/12 9.2 step 0, added 2026-12-12; section 7.3).
4. The recorder's own transitions (docs/12 section 7, its table row by row). Between two entries for the same
   record, only changes the recorder makes are allowed. For example, a sealed recording's SHA-256 never
   changes, and an event never changes. JSON `true` and `false` are not the numbers 1 and 0, and a gap's notes
   are compared as canonical JSON. This catches an edit "laundered" by a well-formed entry appended after it.
5. Each protected database row equals the `data` of its latest entry. A row is reported if it was changed,
   deleted or un-sealed, or if it is in no entry at all. A covered table that has entries but cannot be read,
   also one that was removed, is a problem. A row the recorder itself marked as pending
   (`ledger_chain_pending`) is NOT CONFIRMED rather than ALTERED, but only when its change is one the
   recorder makes.
6. Saved heads, from drives, `--expect-head`, `chain_heads.log` and `status.json`:
   * the entry at each head's number must have that hash;
   * a head with a number past the end of the log means entries were removed;
   * heads on a drive that name another log (`chain=`) are told apart by Sentinel's rules (docs/07, "Which
     log a head belongs to"): another camera, or an earlier log this log records replacing, gives a note;
     anything else gives NOT CONFIRMED;
   * a drive with no head of this log to compare gives NOT CONFIRMED.

## 4. What it does not check

* **Sound.** `frames` decodes the pictures only (`-map 0:v:0 -an`), and the content SHA-256 is made from the
  pictures only. A copy of a recording whose sound was replaced or removed, pictures untouched, still gives
  CONSISTENT and the same content SHA-256 (validation 2026-12-12, TC-AUD-11). Only the file's own SHA-256 (in
  the lists checked by `drive`) covers the stored sound, and that sound is itself a lossy AAC copy made by the
  recorder from the camera's sound unless the manifest says otherwise (`sound`, `derivatives[].audio`).
* Whether what Sentinel recorded is true: the camera's pictures, the times, the operator.
* The recordings on the recording computer itself. Sentinel's `ledger verify --check-files` re-hashes them;
  this tool checks copies on drives instead.
* The contents of files outside the lists (playlists, captions, notes for people), and of the lists'
  descriptive fields (times, gaps, warnings).
* The drive against the recording log (for example, that each archive copy on the drive matches its chained
  `archive_copies` row). Do this by hand, with the list hashes printed by `drive`. A combined check is
  possible future work.
* Anything after the last head saved off the computer. The chain has no key: someone who can rewrite the
  database can build a new, consistent chain. Only a head saved elsewhere before shows that (docs/07, "What
  this does NOT protect against").
* Picture decoding of damaged data. Decoding is bit-exact for undamaged H.264/H.265, but damaged pictures, for
  example at the end of an interrupted recording, can decode differently in another FFmpeg version. Sentinel
  lists those it could not compare in `derivatives[].content_check.unverifiable_damaged_frames`; this tool
  reports them as differences.
* Pictures without their reference pictures (0.3.34, docs/03 §3): after a break in the camera's data, the
  pictures up to the next key picture are decoded to substitute content. Their per-picture hashes are of that
  content; another decoder may give other hashes. The original's `validation_detail.without_reference` and the
  export's `pictures_without_reference` warning name them (lines of the per-picture list, times).

## 5. What the results mean

| Result | Exit | Meaning |
| --- | --- | --- |
| CONSISTENT | 0 | Everything checked matches. |
| ALTERED | 1 | Something does not match: a file is missing, changed or not listed; the lists disagree; or the log was altered. The report gives each problem; for the log, the lowest entry number is where it can first no longer be confirmed. |
| NOT CONFIRMED | 2 | Nothing was found altered, but part of the check was not possible. Examples: a file could not be read, no FFmpeg, an unknown format version, a drive with no head of this log, or protection gaps in the log. |

Sentinel's own `ledger verify` has a fourth status, 3, for "intact with protection gaps". This tool reports
that case as 2.

The report lists the problems, what was not checked, and notes. Notes never change the result. `--json` gives
the same with codes. Drive codes: `file_missing`, `file_altered`, `file_unlisted`, `lists_disagree`,
`list_missing`, `list_unreadable`, `path_outside`. Ledger codes use Sentinel's names where they exist
(`entry_missing`, `entry_altered`, `link_broken`, `record_altered`, `record_unlogged`, `log_truncated`,
`illegal_change`…); a head that does not match is `head_mismatch` (Sentinel: `anchor_mismatch`).

## 6. How it is tested

`tests/unit/test_independent_verifier.py` and `tests/integration/test_independent_verifier_media.py`, and for
the recording-log rules also `tests/unit/test_verifier_rule_parity.py`,
`tests/unit/test_ledgerchain_hardening_1211.py` and `tests/unit/test_verifier_spec_conformance.py` (fix
F-LOG-1, 2026-12-12).

* The real Sentinel code makes the data: ledgers with sealed recordings, archive drives written by the
  archive worker, and review exports written by the exporter. The integration test also records with the
  simulated camera and makes MP4s with FFmpeg.
* The verifier runs as a separate process with `python -I`, so it cannot import Sentinel.
* Both implementations must agree:
  * on genuine data, both find everything consistent, and the verifier's file list equals Sentinel's records
    of verified copies;
  * after each kind of tampering, both find it, and for the log both name the same first entry. The cases are:
    * a byte changed in a video;
    * a file deleted (Sentinel marks the copy LOST when the drive comes back);
    * a file added;
    * a file changed together with its line in `SHA256SUMS.txt`;
    * a ledger row edited, or added outside the recorder;
    * a chain entry edited, also with its own hash recomputed;
    * entries deleted, reordered, or cut from the end;
    * the chain rebuilt: both are ALTERED against the head on the drive; both are CONSISTENT without one, which
      is the documented limit; and both are NOT CONFIRMED if it was rebuilt from a new entry 0;
    * a forged entry appended that breaks the recorder's rules;
    * protection gaps, and a change made across one;
    * chain format 2 (`tests/unit/test_native_audio.py`): a log with native sound files as it is, with a sound
      file's record changed in the database, and with an entry for a sound file marked format 1; an archive
      drive with sound files on it.
* Every rule test of Sentinel's log check also runs against the verifier (`test_verifier_rule_parity.py`,
  `test_ledgerchain_hardening_1211.py`). A rule that one program enforces and the other does not fails a test.
  The cases cover each rule of docs/12 9.2 step 8 and section 7, forged appended entries, malformed entries, the
  genesis entry, removed tables, and the rules for saved heads of 9.4. The attack entries are written as text
  and hashed with `hashlib`, not with either program's encoder.
* In every one of these cases both programs give the same result. When it is ALTERED, both give the same first
  entry and report the same codes at it. (An entry numbered below 0 was the one exception until 2026-12-12;
  see section 7.3.)
* `test_verifier_spec_conformance.py` reads the tables marked `<!-- spec:... -->` in docs/12 and fails if the
  verifier's tables differ from them, as `test_ledgerchain_spec_conformance.py` does for Sentinel.
* The validation cases TC-LOG-01..28 (`validation/tests/integrity/tc_log.py`): both programs give the expected
  result in all 28, and the same first entry in every case where both say ALTERED
  (`validation/results/integrity-0.3.34`).
* Canonical JSON is compared with Sentinel's on fixed values and on 5 000 random doubles.
* The per-picture lists and content SHA-256 are compared with Sentinel's own, for originals and for MP4s made
  from them.

## 7. The verifier and docs/12

Since fix F-LOG-1 (2026-12-12) the verifier's recording-log rules are written from docs/12. The list of every
rule of docs/12, section by section, with the verifier's coverage before and after the fix, is in
`validation/results/integrity-0.3.34/RESULT.md`.

### 7.1 What it leaves out

* The file check of docs/12 9.7 (`--check-files`): this tool does not check the recordings on the recording
  computer (section 4).
* A database that does not exist is NOT CONFIRMED (exit 2), as Sentinel's command line does; docs/12 9.1 calls
  it ALTERED (`ledger_missing`) only for a check run in other ways.
* Sentinel's exit status 3 is reported as 2, and two codes have other names (section 5).

### 7.2 Where docs/12 needed reading

The verifier follows docs/12 as written. Where the text allows more than one reading:

1. **9.2 step 8.10.** "Not exactly a snapshot" is read as its two listed conditions: the member names differ
   from the covered columns (missing members too, since it says "exactly"), or a segment is not in a sealed
   state. A value of a type SQLite never holds (true, false, an object, a list) is not, by itself, a finding
   here; section 7 finds it when it changes.
2. **Section 7, notes-while-open, and 9.4 links.** "TEXT holding a JSON object" is read as JSON of RFC 8259,
   so `NaN` and `Infinity` are not JSON. Sentinel's code accepts them. The recorder never writes them in these
   columns.
3. **Section 7, raise-only, "the number 0", "the number 1".** A REAL 0.0 or 1.0 counts (they are equal as
   canonical JSON, 5.2); `true` and `false` do not.
4. **Section 7, raise-only, "every table that has the column".** Applied only to tables whose covered
   columns include `clock_anomaly`. Sentinel's code applies it to every table; an entry of another table with
   that member is already `illegal_entry` (8.10), so the results do not differ.
5. **9.2 step 8.7, "both taken as text".** A value that is not a string is turned into text as Python's
   `str()` does, as Sentinel does. The recorder always writes strings there.
6. **3.3 times.** A time is compared only if it has the written form `YYYY-MM-DDTHH:MM:SS.fZ` with one to six
   fraction digits. Sentinel's code also reads looser forms (for example a one-digit month).
7. **9.5, "each key that has entries".** Entries whose `ref_key` is null belong to no key and are not compared
   with a row (9.2 step 8.1 or step 6 already reports them). Sentinel does the same.

### 7.3 An entry numbered below 0 (fixed in docs/12 and Sentinel, 2026-12-12)

**An entry numbered below 0.** docs/12 9.2 checks the entries numbered 0 to the highest number. It has no rule
for an entry with a negative `seq`, and Sentinel's check ignores such an entry in pass 1. But passes 2 and 3
(9.5, 9.6) still count it as an entry of its row. So a row added to the database outside the recorder, together
with an entry numbered -1 that holds its values, passes Sentinel's check as INTACT. The recorder never writes
such an entry. The verifier reports every entry numbered below 0 as `illegal_entry`, with no position. This is
was a gap in docs/12 and in Sentinel's check, found by the parity tests of fix F-LOG-1. It is closed: docs/12
9.2 now has step 0, and Sentinel's check reports the same `illegal_entry`, with no position. Logs written by the
recorder are unaffected (it numbers from 0).

### 7.4 Where Sentinel's code differs from docs/12 (found 2026-12-12)

* `status.json`: docs/12 8.3 asks for an integer `seq`. Sentinel's code also accepts `true` and `false`.
* Items 2 and 6 of section 7.2, and section 7.3.

None of these makes a log the recorder wrote give a different result.

### 7.5 Earlier: where the old descriptions and the code differed (found 2026-12-11)

Before docs/12 existed, the specification was the docstring of `src/sentinel/ledgerchain.py` and docs/07
"Chain format 1", and the verifier followed the code. These were the differences. docs/12 now states all of
them.

1. **Covered tables.** The docs/07 table lists 4 tables. The code covers 9: it adds `clock_observations`,
   `archive_copies`, `archive_problems`, `archive_drive_sessions` and `retention_deletions`. No document
   lists the covered columns of each table; they are only in `ledgerchain.COVERED`, and the verifier copied
   them from there. (docs/12 5.1 now lists them, and a test compares the verifier's list with it.)
2. **Kinds.** The docs/07 list leaves out `clock_observation`, `archive_copy_recorded/_updated`,
   `archive_problem_recorded/_updated`, `drive_session_opened/_closed` and `retention_decided/_updated`.
3. **When rows are covered.**
   * A segment is covered only once it is FINALIZED, INTERRUPTED or CORRUPT.
   * A run's `last_stream_time_s` is covered only once the run has ended.
   * docs/07 says this in its table; the docstring's rules 6–7 do not.
4. **Look-up columns.** The spec says only `record`, `prev_hash` and `entry_hash` carry evidence. Even so, the
   code reports `kind`, `ref_table` or `ref_key` that differ from the record as an alteration
   (`entry_index_altered`).
5. **Record types.** The code rejects a record whose `data` is not an object or null, whose `v`/`seq` are not
   integers (a boolean is not one), or that has any member besides the seven. The docstring gives the shape,
   not these checks.
6. **Discrepancy entries.** The code reports every `discrepancy` entry as a problem, so the log is ALTERED
   even when the chain itself is intact. It also skips the transition check between the two entries on either
   side of a discrepancy for the same row. Neither is in the spec.
7. **Transition rules.** These are the code's `illegal_changes`; docs/07 summarises them, incompletely:
   * events and clock observations may not even be entered twice unchanged ("entered twice");
   * an open gap may change `reason` from `resuming` to another reason, and its `detail` may gain one ending
     note (`ended_by` or `planned_period_ended_by`, a text of at most 64 characters). docs/07 says the
     reason and detail never change;
   * a running run may update `time_correction_s`, `camera_drift_ppm`, `host_clock_drift_ppm`,
     `drift_measured_over_s` and `time_correction_limited_count`. `time_method` is write-once. Not in docs/07;
   * a sealed segment's `time_correction_start_s/_end_s/_stream_s` are write-once, and `local_deleted_utc`
     may be set once. Not in docs/07;
   * the four archive and retention tables each have their own set-once columns and state moves (for example
     `archive_copies.state` VERIFIED to LOST or TRANSFERRED). Not documented.
8. **Pending rows.** `ledger_chain_pending` (not chained) turns a change into a protection gap rather than an
   alteration, but only if the change is one the recorder makes. docs/07 says this; the docstring does not.
9. **Heads on drives.** The precise rules are only in the code:
   * the camera of a head is its folder name on an archive drive, or the manifest's `camera_id`;
   * a "previous log" link from a `recording_log_started` event counts only from an entry of kind `event`
     (not `adopted`). It matches a head by `chain`, or, when either side has no `chain`, by a head number no
     higher than the link's `chain_seq` and a time no later than the event's;
   * "saved before this log started" compares the head's saved time with entry 0's time;
   * a review manifest's head has no saved time, so its `utc` (the time the entry was written) is used.
10. **Anchor log line.**
    * The docs/07 summary leaves out the optional ` chain=<64 hex>`.
    * The code reads any non-space text as `reason`, and allows an empty `entry_utc`.
11. **Lone surrogates.** The code writes lone surrogates in strings as `\udxxx`, as JavaScript does. RFC 8785
    does not cover them, and the spec does not mention it.
12. **Missing tables.** A missing table of the first four is a problem. A missing table of the five later ones
    is a note (a log made by an older version). Not in the spec.

### 7.6 Drive formats

Drive formats (docs/04, `export/manifest.py`, `archive/index.py`) have no separate written specification. The
verifier follows the code:

* A review export's `SHA256SUMS.txt` lists every file of the export except itself. `Export_Manifest.json`
  lists every document except itself.
* An archive index's `SHA256SUMS.txt`, JSON and CSV cover the copies but not themselves. Sentinel's log
  holds the copies' hashes (`archive_copies`, chained); the hashes of the index files are recorded in
  `archive_indexes`, which is not chained.
* A rewrite that changes a file and every list that names it, consistently, is not visible on the drive
  alone. Compare the list hashes with the log (section 3).
