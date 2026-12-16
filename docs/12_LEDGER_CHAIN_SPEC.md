# Recording log hash chain: Chain formats 1 and 2 (specification)

Written 2026-12-11 for Sentinel 0.3.32; chain format 2 added the same day on the branch `feature/native-audio`
(native camera sound, section 3.1). This document is the **normative** description of the recording log's
tamper-evidence chain. It is meant to be enough, on its own, for someone to write an independent program that
checks a Sentinel recording log and reaches the same result as Sentinel's own check (`Sentinel.exe ledger
verify`, `python -m sentinel.ledgerchain verify`).

* The code that implements it is `src/sentinel/ledgerchain.py` (writer and checker) and `src/sentinel/db.py`
  (where the recorder writes). Where this document and the code differ, that is a defect in one of them.
* `tests/unit/test_ledgerchain_spec_conformance.py` reads the tables marked `<!-- spec:... -->` below and
  fails if they no longer match the code. It also recomputes the worked example in section 4.
* An independent implementation written from this document, and the list of places where earlier
  descriptions (docs/07, the module docstring) differed from the code, are in
  docs/13_INDEPENDENT_VERIFICATION.md (`tools/sentinel_verify.py`).
* Why the chain exists, what it protects and what it cannot protect is in docs/07 ("Ledger tamper
  evidence"). This document does not repeat those limits; read them before relying on a result.
* The words MUST, MUST NOT and MAY are used as in RFC 2119. "Informative" text explains; it adds no rule.

Nothing here claims that Sentinel or its chain is forensically validated or certified.

## 1. Overview

The recording log is the SQLite database `sentinel.db` in the recorder's data folder. Some of its tables
hold evidence (recording runs, sealed recording files, gaps, events, and more; section 5). Every change the
recorder makes to such a row appends one **entry** to the table `ledger_chain`, in the same SQLite
transaction as the change. Each entry holds a canonical JSON **record** with a snapshot of the row's
**covered columns**, and a SHA-256 hash that also covers the previous entry's hash. The latest entry's
sequence number and hash are the **head** (the log's "fingerprint"). Copies of the head are saved inside
and outside the computer (**anchors**, section 8).

A check recomputes the hashes, applies the recorder's own rules to the entries, compares every covered row
with its latest entry, and compares the chain with every saved head it is given. Its result is one of
INTACT, INTACT WITH PROTECTION GAPS, NOT CONFIRMED or ALTERED (section 10).

## 2. Tables

```sql
CREATE TABLE ledger_chain (
    seq        INTEGER PRIMARY KEY,   -- 0, 1, 2, ... with no holes
    kind       TEXT NOT NULL,         -- copy of record.kind  (look-up only)
    ref_table  TEXT,                  -- copy of record.table (look-up only)
    ref_key    TEXT,                  -- copy of record.key   (look-up only)
    record     TEXT NOT NULL,         -- canonical JSON: exactly the text that was hashed
    prev_hash  TEXT NOT NULL,         -- entry_hash of entry seq-1; 64 "0" for entry 0
    entry_hash TEXT NOT NULL          -- lowercase hex SHA-256 (section 4)
);
CREATE TABLE ledger_chain_pending (   -- rows whose entry could not be written (a system fault)
    ref_table  TEXT NOT NULL,
    ref_key    TEXT NOT NULL,
    failed_utc TEXT NOT NULL,
    error      TEXT,
    PRIMARY KEY (ref_table, ref_key)
);
```

Only `record`, `prev_hash` and `entry_hash` are hashed. `kind`, `ref_table` and `ref_key` are copies of
values inside `record`, kept so that entries can be looked up by row. They are not hashed, but they MUST equal
the record's `kind`, `table` and `key`, and a difference is a finding (`entry_index_altered`, ALTERED): the
row checks of section 9.5 and 9.6 find a row's entries through these columns, so a changed look-up column
could hide an entry from them. Their values are never used as evidence of what a row held. `ledger_chain_pending` is not
evidence and is not chained (docs/07 states what that allows).

## 3. The record

Entry `n`'s `record` is the canonical JSON (section 3.2) of an object with exactly these seven members:

| Member | JSON type | Value |
|---|---|---|
| `v` | integer | `1` or `2`: the entry's chain format (section 3.1) |
| `seq` | integer | `n` |
| `utc` | string | when the entry was written, by the recording computer's clock (section 3.3) |
| `kind` | string | the entry's kind (section 6) |
| `table` | string or null | the covered table of the row (section 5); null for the kinds that describe the log itself |
| `key` | string or null | the row's primary key as text (an integer key 17 is `"17"`); null exactly when `table` is null |
| `data` | object or null | row entries: the row's covered columns (section 5.2); other kinds: section 6.2 |

The members appear in sorted order, so a record always starts `{"data":` and ends `,"v":1}` or `,"v":2}`.

### 3.1 Chain formats

There are two chain formats. Each entry says which one it is written in: its `v`.

* **Format 1** is everything in this document that is not marked as format 2.
* **Format 2** is format 1 plus one covered table, `audio_files` (the camera's own sound, kept unchanged in a
  file beside the video file; Sentinel's branch `feature/native-audio`), with its two kinds `audio_sealed` and
  `audio_updated` and its one allowed change (section 7). Nothing else differs. The codec does not change the
  format: an L16 file (`codec` `pcm_s16be`, 2026-12-12) is recorded exactly like a G.711 one.

<!-- spec:format-2-tables -->
| Format-2 table |
|---|
| `audio_files` |

Rules:

* An entry whose `table` is a format-2 table has `v` 2. Every other entry has `v` 1: the entries of the nine
  format-1 tables and the kinds without a table (`genesis`, `discrepancy`, `protection_gap`), also when such an
  entry names a format-2 table inside its `data` (a `discrepancy` or `protection_gap` about an `audio_files` row).
* A log may hold entries of both formats, in any order. Format-1 entries are checked by the format-1 rules,
  unchanged; a format-1 entry for a format-2 table is not something format 1 allows (9.2 step 8.0).
* A log in which no native sound was ever recorded holds only format-1 entries, exactly as before format 2.
  (The genesis entry's `pre_existing_rows` then also counts `audio_files`, with 0; format 1 allows any table
  names there.)

What older software does with a log that holds format-2 entries (measured 2026-12-11 with Sentinel 0.3.32,
`sentinel.ledgerchain`): its check stops at the first format-2 entry with `entry_unreadable` (9.2 step 2 of
format 1 only accepts `v` 1) and reports **ALTERED**, exit status 1. It never reports INTACT for such a log. On
a log with format-1 entries only it reports INTACT as before. An older recorder that opens such a log (after
going back to an older version) never writes to `audio_files`; its own entries are format 1, and a check by
software that knows format 2 still finds the log INTACT (measured: 0.3.32 appended an event to a format-2 log,
the check of this format reported INTACT). Only the older check's result is wrong, and it is ALTERED, not
INTACT.

### 3.2 Canonical JSON

Canonical JSON is RFC 8785, the JSON Canonicalization Scheme (JCS):

* no whitespace outside strings;
* object members sorted by their names, compared as UTF-16 code units (every name Sentinel writes is ASCII,
  so this is plain byte order);
* strings: `"` and `\` are escaped as `\"` and `\\`; U+0008, U+0009, U+000A, U+000C, U+000D as `\b`, `\t`, `\n`,
  `\f`, `\r`; every other character below U+0020 as `\u00xx` with lowercase hex; every other character,
  including U+007F and all non-ASCII characters, is written as itself in UTF-8 (lone surrogates: see
  the deviations below);
* numbers in the form ECMAScript's Number-to-String gives (shortest digits that read back to the same IEEE
  754 double): `2.0` is `2`, `0.5` is `0.5`, `1e-7` is `1e-7`, `1e21` is `1e+21`, `0.000001` is `0.000001`,
  `-0` is `0`;
* `true`, `false`, `null` as such.

Three deviations from RFC 8785, none reachable from what the recorder writes: an integer outside
±2^53 is written as its exact decimal digits; the non-finite numbers are written as the JSON strings
`"NaN"`, `"Infinity"` and `"-Infinity"`; a lone surrogate (which RFC 8785 rejects) is written as `\udxxx`
with lowercase hex, as ECMAScript's `JSON.stringify` does. A SQLite BLOB value (never written) is the string
`x'<lowercase hex>'`.

### 3.3 Times

Every time Sentinel writes is UTC in the form `YYYY-MM-DDTHH:MM:SS.ffffffZ` (six fraction digits, `Z`),
for example `2026-11-09T14:00:05.250000Z`. Where this document compares two times, both are read as UTC
instants with a fraction of one to six digits. A time that cannot be read that way is treated as "not
earlier" and "not later" than anything (the comparison is false). The `utc` of an entry is the recording
computer's clock; it is not trusted time (docs/07).

## 4. Hashing

```
prev_hash(0)  = "0000000000000000000000000000000000000000000000000000000000000000"   (64 ASCII zeros)
prev_hash(n)  = entry_hash(n-1)                                                          for n > 0
entry_hash(n) = lowercase hex of SHA-256( ASCII(prev_hash(n)) || UTF-8(record(n)) )
```

`prev_hash` enters the hash as its 64-character lowercase hex text, not as 32 raw bytes. With a shell:
`printf '%s%s' "$prev_hash" "$record" | sha256sum`.

**Worked example.** Three entries of a new log: the genesis entry and an event (format 1), and a native sound
file (format 2: note `"v":2`; its two SHA-256 values are placeholders). The canonical form of
`{"b":[1,2.0,0.5,null,true,1e-7,1e21,-0.0,333333333.33333325],"a":"é\"\\\n\u0001"}` is
`{"a":"é\"\\\n\u0001","b":[1,2,0.5,null,true,1e-7,1e+21,0,333333333.33333325]}`.

<!-- spec:example -->
```text
seq: 0
prev_hash: 0000000000000000000000000000000000000000000000000000000000000000
record: {"data":{"adopted_rows":0,"chain_format":2,"last_anchor_before_restart":null,"note":"Rows that already existed when this entry was written were adopted into the chain at this time. Changes made to them before this time cannot be detected.","pre_existing_rows":{"archive_copies":0,"archive_drive_sessions":0,"archive_problems":0,"audio_files":0,"clock_observations":0,"events":0,"recording_gaps":0,"recording_runs":0,"retention_deletions":0,"segments":0},"previous_chain_missing":false,"software_version":"0.3.32"},"key":null,"kind":"genesis","seq":0,"table":null,"utc":"2026-11-09T00:00:00.000000Z","v":1}
entry_hash: ce668bd079c880e1e4c15756487c6347deb0d6874f0cddfaf6e6454cdcfdc86f
seq: 1
prev_hash: ce668bd079c880e1e4c15756487c6347deb0d6874f0cddfaf6e6454cdcfdc86f
record: {"data":{"category":"service","code":"service_start","detail":"{\"pid\":4242,\"x\":0.1}","event_id":1,"message":"Recorder started: café \"A\"\n","severity":"info","ts_utc":"2026-11-09T00:00:01.250000Z"},"key":"1","kind":"event","seq":1,"table":"events","utc":"2026-11-09T00:00:01.250000Z","v":1}
entry_hash: efafd037f5130165314a45073ce6559020875a4f2111471c32db85b064efcfe4
seq: 2
prev_hash: efafd037f5130165314a45073ce6559020875a4f2111471c32db85b064efcfe4
record: {"data":{"audio_id":"4f2c0e57-1d7a-4c4e-9a43-0b7f3d2a6e11","block_count":30000,"camera_id":"CAM01","channels":1,"codec":"pcm_mulaw","created_utc":"2026-11-09T00:10:03.500000Z","duration_s":600,"end_utc":"2026-11-09T00:10:02.000000Z","interrupted":0,"local_deleted_utc":null,"payload_bytes":4800000,"payload_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","rel_path":"CAM01/20261109T000001Z-0a1b2c3d/aud_000000.mka","run_id":"20261109T000001Z-0a1b2c3d","sample_rate":8000,"sealed_utc":"2026-11-09T00:10:03.500000Z","segment_id":"9b7e1c2a-5d3f-4e8b-8a6c-2f1e0d9c8b7a","seq":0,"sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","size_bytes":6120473,"start_utc":"2026-11-09T00:00:02.000000Z","state":"FINALIZED","stream_end_s":600,"stream_start_s":0,"time_source":"run_anchor","validation_detail":"{\"blocks\": 30000}","warnings":"[]"},"key":"4f2c0e57-1d7a-4c4e-9a43-0b7f3d2a6e11","kind":"audio_sealed","seq":2,"table":"audio_files","utc":"2026-11-09T00:10:03.500000Z","v":2}
entry_hash: e1153f3caa72853c7749930b3e17449c1439197d6ac93ecf04da659f3fa91fe2
```

Each `record:` line is the record text exactly (UTF-8; `é` is the two bytes `c3 a9`). The event's `detail`
column holds JSON as TEXT, so it is hashed as that text, escaped as a string (section 5.2). The REAL values
`600.0` and `0.0` of the sound file are written `600` and `0` (section 3.2).

## 5. Covered tables and columns

### 5.1 The covered tables

A row is covered by the chain through the columns listed here. Other columns of these tables (retry
counters, last audit time, `updated_utc` and similar) are bookkeeping and are not covered. Other tables
(exports, drives, settings) are not covered; their evidential outcome is written into chained events.

<!-- spec:covered -->
| Table | Primary key | Covered columns |
|---|---|---|
| `recording_runs` | `run_id` | `run_id`, `camera_id`, `directory`, `launched_utc`, `launch_mono`, `anchor_utc`, `anchor_method`, `timeline_break_stream_s`, `timeline_shift_s`, `display_timezone`, `ended_utc`, `end_reason`, `exit_code`, `end_detail`, `clock_anomaly`, `app_version`, `ffmpeg_version`, `host`, `command_redacted`, `time_method`, `time_correction_s`, `camera_drift_ppm`, `host_clock_drift_ppm`, `drift_measured_over_s`, `time_correction_limited_count` |
| `segments` | `segment_id` | `segment_id`, `camera_id`, `run_id`, `seq`, `rel_path`, `state`, `stream_start_s`, `stream_end_s`, `start_utc`, `end_utc`, `time_source`, `observed_first_utc`, `observed_closed_utc`, `duration_s`, `size_bytes`, `sha256`, `content_sha256`, `content_hash_method`, `decoded_frame_count`, `framehash_rel_path`, `framehash_sha256`, `pix_fmt`, `video_codec`, `width`, `height`, `packet_count`, `keyframe_count`, `max_pts_gap_s`, `interrupted`, `clock_anomaly`, `warnings`, `validation_detail`, `sealed_utc`, `audit_status`, `created_utc`, `time_correction_start_s`, `time_correction_end_s`, `time_correction_stream_s`, `time_correction_limited`, `time_correction_detail`, `local_deleted_utc` |
| `recording_gaps` | `gap_id` | `gap_id`, `camera_id`, `kind`, `start_utc`, `end_utc`, `duration_s`, `reason`, `prev_segment_id`, `next_segment_id`, `ended_run_id`, `start_basis`, `attempts`, `clock_anomaly`, `detail`, `opened_utc`, `closed_utc` |
| `events` | `event_id` | `event_id`, `ts_utc`, `severity`, `category`, `code`, `message`, `detail` |
| `clock_observations` | `obs_id` | `obs_id`, `observed_utc`, `mono_s`, `reason`, `platform`, `sync_tool`, `synchronized`, `sync_source`, `last_sync_utc`, `os_offset_s`, `os_detail`, `wall_minus_mono_s`, `host_clock_drift_s`, `host_clock_drift_ppm`, `clock_steps_total_s`, `run_id`, `stream_time_s`, `camera_drift_ppm`, `time_correction_s`, `ref_server`, `ref_offset_s`, `ref_delay_s`, `ref_detail` |
| `archive_copies` | `copy_id` | `copy_id`, `segment_id`, `drive_id`, `kind`, `path`, `sha256`, `size_bytes`, `verify_method`, `already_present`, `verified_utc`, `state`, `lost_utc`, `lost_reason` |
| `archive_problems` | `problem_id` | `problem_id`, `drive_id`, `kind`, `segment_id`, `path`, `detail`, `created_utc`, `acknowledged_utc`, `acknowledged_by` |
| `archive_drive_sessions` | `session_id` | `session_id`, `drive_id`, `seen_utc`, `gone_utc`, `gone_how` |
| `retention_deletions` | `deletion_id` | `deletion_id`, `segment_id`, `state`, `rel_path`, `sha256`, `size_bytes`, `framehash_rel_path`, `archive_copies`, `reason`, `free_before`, `free_after`, `decided_utc`, `deleted_utc` |
| `audio_files` | `audio_id` | `audio_id`, `camera_id`, `run_id`, `seq`, `rel_path`, `segment_id`, `state`, `codec`, `sample_rate`, `channels`, `stream_start_s`, `stream_end_s`, `start_utc`, `end_utc`, `time_source`, `duration_s`, `block_count`, `payload_bytes`, `payload_sha256`, `size_bytes`, `sha256`, `interrupted`, `warnings`, `validation_detail`, `sealed_utc`, `created_utc`, `local_deleted_utc` |

The table order above is also the order in which section 9.5 visits the tables. Every table after the first
four was added to the recorder later; a log last opened by older software may not have it (9.6). `audio_files`
is the format-2 table (3.1).

Three tables are covered only in part of their life:

<!-- spec:sealed-states -->
| A `segments` or `audio_files` row is covered only while its `state` is |
|---|
| `FINALIZED` |
| `INTERRUPTED` |
| `CORRUPT` |

A segment still being written (`ACTIVE`, `CLOSED`) has no covered values: it is not in the chain and its
entries never show it unsealed. (The recorder inserts an `audio_files` row only once its file is sealed, so in
practice such a row is always covered.)

<!-- spec:run-end-columns -->
| Table | Also covered once `ended_utc` is not null |
|---|---|
| `recording_runs` | `last_stream_time_s` |

(`last_stream_time_s` is written every few seconds while a run records, so it is covered only once the run
has ended.)

### 5.2 The covered values of a row (its "snapshot")

The snapshot of a covered row is a JSON object with exactly its covered columns as members (for a run whose
`ended_utc` is not null, also the column(s) of `spec:run-end-columns`; for any other run, not). Each value is
the SQLite value: NULL is `null`, INTEGER an integer, REAL a number, TEXT a string. Columns that hold JSON
(`detail`, `warnings`, `validation_detail`, `end_detail`, ...) are TEXT and are snapshotted as that text,
never parsed. A row that is not covered (a segment or native sound file not in a sealed state) has no
snapshot.

Two snapshots are **equal** when their canonical JSON texts are equal. So an INTEGER 5 and a REAL 5.0 are
equal (both `5`), and NULL differs from the empty string.

## 6. Entry kinds

### 6.1 The kinds

Every entry has one of these kinds. "Entry" says whether the recorder writes the kind as the first entry
of its row ("first": the row had no covered values before the write), as a later one ("later"), or either
("any"). Verification does not check first or later; it is given so that a reader knows why a kind is there.

<!-- spec:kinds -->
| Kind | Table | Entry | Written when |
|---|---|---|---|
| `genesis` | — | — | the log is started; always entry 0 and only there (6.3) |
| `adopted` | any covered table | first | rows that already existed when the genesis entry was written; only directly after genesis or another `adopted` entry |
| `run_started` | `recording_runs` | first | a recording run is created |
| `run_updated` | `recording_runs` | later | a run's covered values change, other than its end |
| `run_ended` | `recording_runs` | later | `ended_utc` goes from null to a time |
| `segment_sealed` | `segments` | first | a recording file is sealed (reaches a sealed state) |
| `segment_updated` | `segments` | later | a sealed segment's covered values change (content hash added, audit status, local removal) |
| `gap_opened` | `recording_gaps` | first | a gap between runs is opened (no end yet) |
| `gap_recorded` | `recording_gaps` | first | a gap is written complete (a pause inside a file, or a gap with its end already known) |
| `gap_updated` | `recording_gaps` | later | an open gap's attempt count, reason or notes change, or a closed gap's clock flag is raised |
| `gap_closed` | `recording_gaps` | later | `end_utc` goes from null to a time |
| `event` | `events` | first | an event is written |
| `clock_observation` | `clock_observations` | first | a clock observation is written |
| `archive_copy_recorded` | `archive_copies` | first | a verified copy on an archive drive is recorded |
| `archive_copy_updated` | `archive_copies` | later | a copy is found lost, or transferred to the office (Return to service) |
| `archive_problem_recorded` | `archive_problems` | first | an archive drive problem is recorded |
| `archive_problem_updated` | `archive_problems` | later | a problem is acknowledged |
| `drive_session_opened` | `archive_drive_sessions` | first | an archive drive is seen |
| `drive_session_closed` | `archive_drive_sessions` | later | the drive is gone (made safe to remove, or pulled) |
| `retention_decided` | `retention_deletions` | first | the retention rule decides to remove a local original |
| `retention_updated` | `retention_deletions` | later | the removal is done |
| `audio_sealed` | `audio_files` | first | a native sound file is sealed and recorded (format 2) |
| `audio_updated` | `audio_files` | later | it is removed from the computer with its video file by the retention rule (format 2) |
| `chain_repair` | any covered table | any | re-records a row after a `protection_gap` entry (6.3) |
| `discrepancy` | — | — | the recorder found a row changed outside it (6.3) |
| `protection_gap` | — | — | a row's entry could not be written earlier (6.3) |

The kinds whose Table is "—" describe the log itself: their `table` and `key` are null. Every other kind
names a row: its `table` is a covered table that the kind is listed for ("any covered table": all ten),
and its `key` is a string.

The recorder can also write the kind `row_uncovered` (table and key set, `data` null). It does so only when
a row it writes is no longer covered after the write, which can happen only after the row was changed
outside the recorder. It is **not** a valid kind: verification always reports it (9.2).

### 6.2 `data` of each kind

* Row kinds (everything with a table): the row's snapshot after the change (5.2). Never null.
* `genesis`: an object; the members verification reads are `previous_chain_missing` (boolean) and
  `pre_existing_rows` (an object of table name to an integer count). The recorder also writes
  `chain_format` (1), `software_version`, `adopted_rows` (integer), `last_anchor_before_restart` (null, or the
  last head found in the anchor log: `seq`, `hash`, `source`, `anchored_utc`, and `chain` when known) and
  `note` (text).
* `discrepancy`: `{"table": <table>, "key": <key as a string>, "expected_entry": <seq of the row's latest
  entry, or null>, "expected": <that entry's data, or null>, "found": <the row's snapshot as found, or null>}`.
* `protection_gap`: `{"table": <table>, "key": <key as a string>, "failed_utc": <time the entry failed>,
  "error": <error text>}`.

### 6.3 How the recorder writes (informative)

* **Same transaction.** The entry is written in the same SQLite transaction as the change. Sealing a
  recording is one transaction: the segment, its internal gaps, the gap it closes, its events and all their
  entries.
* **Discrepancy first.** Before writing a row, the recorder compares the row's current snapshot with the data
  of the row's latest entry. If they differ, the row was changed outside the recorder: it appends a
  `discrepancy` entry, and a `ledger_discrepancy` event (with its own `event` entry), before the entry for
  its own change. A later legitimate change therefore cannot hide the outside change.
* **Protection gaps.** If an entry cannot be written (a disk fault), the change is still committed without
  it and the row is added to `ledger_chain_pending` in the same transaction. At the next write to the log,
  by any process, every pending row gets a `protection_gap` entry and then, if the row's snapshot differs
  from its latest entry (or it has none), a `chain_repair` entry with its snapshot as it is then. The
  pending row is then deleted. (Hardening 2026-12-11: the pending table is read inside every write
  transaction. Before, a process that had opened the log earlier could write the row first and record a
  false `discrepancy`.)
* **Genesis and adoption.** When the chain is empty (a new log, or one made before the chain existed), the
  recorder writes `genesis` and then one `adopted` entry for each covered row already present, in table order
  of `spec:covered` and then row order. `previous_chain_missing` is true when an earlier chain is known to
  have existed (the database's schema marker `chain_genesis_utc`, or a `chain_heads.log` beside it with at
  least one readable line).
  If the chain is found empty while the recorder is running, it starts a genesis marked
  `previous_chain_missing` before the next entry.
* **Kinds.** The first/later choice above is made from the row's covered values before the write: a run's
  later entry is `run_ended` when `ended_utc` goes from null to a value, otherwise `run_updated`; a gap's first
  entry is `gap_recorded` when its `kind` is `within_segment` or its `end_utc` is set, otherwise `gap_opened`;
  a gap's later entry is `gap_closed` when `end_utc` goes from null to a value, otherwise `gap_updated`.

## 7. Changes the recorder makes between two entries of one row

The chain has no key: someone who can write the database can append a well-formed entry. The rules here
make an appended entry that changes something the recorder treats as final a finding too. They apply to
every pair of consecutive entries of the same row (same `table` and `key`, in `seq` order), whatever their
kinds, `adopted` and `chain_repair` included.

For each member name in either snapshot (a missing member counts as null), let `a` be the earlier value and
`b` the later one. If `a` and `b` are equal (canonical JSON, 5.2), the member is fine. Otherwise the change
is allowed only if a rule below allows it; every other change is a finding (`illegal_change`).

<!-- spec:transitions -->
| Table | Rule | Columns | Values |
|---|---|---|---|
| `events` | `insert-only` | — | — |
| `clock_observations` | `insert-only` | — | — |
| any | `raise-only` | `clock_anomaly` | — |
| `segments` | `free` | `audit_status` | — |
| `segments` | `write-once` | `sha256`, `size_bytes`, `rel_path`, `start_utc`, `end_utc`, `duration_s`, `content_sha256`, `content_hash_method`, `decoded_frame_count`, `framehash_rel_path`, `framehash_sha256`, `time_correction_start_s`, `time_correction_end_s`, `time_correction_stream_s` | — |
| `segments` | `set-once` | `local_deleted_utc` | — |
| `recording_runs` | `while-running` | `ended_utc`, `end_reason`, `exit_code`, `end_detail`, `last_stream_time_s`, `time_correction_s`, `camera_drift_ppm`, `host_clock_drift_ppm`, `drift_measured_over_s`, `time_correction_limited_count` | — |
| `recording_runs` | `write-once-while-running` | `anchor_utc`, `anchor_method`, `timeline_break_stream_s`, `timeline_shift_s`, `time_method` | — |
| `recording_gaps` | `while-open` | `ended_run_id`, `end_utc`, `duration_s`, `next_segment_id`, `closed_utc` | — |
| `recording_gaps` | `count-up-while-open` | `attempts` | — |
| `recording_gaps` | `notes-while-open` | `detail` | notes `ended_by`, `planned_period_ended_by`; at most 64 characters each |
| `recording_gaps` | `placeholder-reason-while-open` | `reason` | from `resuming` |
| `archive_copies` | `set-once` | `lost_utc`, `lost_reason` | — |
| `archive_copies` | `transition` | `state` | `VERIFIED` to `LOST`; `VERIFIED` to `TRANSFERRED` |
| `archive_problems` | `set-once` | `acknowledged_utc`, `acknowledged_by` | — |
| `archive_drive_sessions` | `set-once` | `gone_utc`, `gone_how` | — |
| `retention_deletions` | `set-once` | `deleted_utc`, `free_after` | — |
| `retention_deletions` | `transition` | `state` | `DELETING` to `DONE` |
| `audio_files` | `set-once` | `local_deleted_utc` | — |

The rules:

* `insert-only`: the table's rows never change. A second entry for the same row is a finding even when its
  data is identical. No other rule applies to these tables.
* `raise-only` (every table that has the column): `a` is null or the number 0 and `b` is the number 1. Allowed
  at any time, also after a run ended or a gap closed. JSON `true` and `false` are not numbers.
* `free`: any change, at any time.
* `write-once` and `set-once` (the two names differ only in where the column list lives in the code): allowed
  only when `a` is null (the value is filled in once).
* `while-running`: allowed only while the run had not ended: the earlier snapshot's `ended_utc` is null.
* `write-once-while-running`: allowed only while the run had not ended and `a` is null.
* `while-open`: allowed only while the gap was open: the earlier snapshot's `closed_utc` is null. (The same
  condition applies to the three rules below.)
* `count-up-while-open`: `a` and `b` are integers (not `true`/`false`) and `b` ≥ `a`.
* `notes-while-open`: `a` and `b` are TEXT holding JSON objects (null or empty text counts as `{}`). The
  later object has every member of the earlier one with an equal value (canonical JSON), and adds at least
  one member; every added member is one of the listed note names and its value is a string of at most 64
  characters (Unicode code points).
* `placeholder-reason-while-open`: `a` is the listed value and `b` is a non-empty string.
* `transition`: `(a, b)` is one of the listed pairs.
* Every other change is a finding. In particular: any change to a sealed segment's other covered columns
  (`state` included) after its first entry; any change to a closed gap other than raising `clock_anomaly`; any
  change to an ended run other than raising `clock_anomaly`; any change to the identity or launch columns of a
  run; any other change to the archive and retention tables; any change to a native sound file's row other
  than setting `local_deleted_utc` once.

**Except after a discrepancy.** If a `discrepancy` entry whose `data.table` and `data.key` name the row lies
strictly between the two entries (by `seq`), the pair is not checked: the discrepancy is already a finding.

## 8. Anchors (saved copies of the head)

A **head** is (`seq`, `hash`) of an entry, usually with the `utc` of that entry and the log it belongs to.
The **log name** of a head (`chain`) is the `entry_hash` of entry 0 of the log it was taken from. It is a
label, not evidence: a head is only ever confirmed by comparing its `hash`.

### 8.1 Where heads are saved and in what form

1. **The anchor log** `chain_heads.log` beside the database (the data folder): ASCII text, one line per
   head, LF line ends, appended and flushed at service start and stop, every 15 minutes if the head moved,
   and at each diagnostic report.
2. **Each archive drive**: `Sentinel/<camera>/INDEX/chain_heads.log`, the same line format, appended each
   time the drive's index is written (attach, while copying, at every swap). `<camera>` is the camera ID.
3. **Each review drive**: `Manifests/<export folder>/Export_Manifest.json`, member `recording_log_head` (an
   object: `seq` integer, `hash`, `utc` of that entry, and `chain`), beside the top-level member `camera_id`.
4. **The status file** `status.json`: member `integrity.ledger_chain` (`seq`, `hash`, `utc`, `chain`, ...),
   with `generated_utc` at the top level.
5. **Diagnostic reports**: `ledger_chain.json` member `head_at_report`, and `summary.txt`.
6. **By hand**: `Sentinel.exe ledger head` prints `entry <seq>  fingerprint <hash>  written <utc>`, to be
   written on a custody form; it is given back to verification as `--expect-head <seq>:<hash>`.

An anchor log line, as written:

```text
<anchored UTC> seq=<n> hash=<64 lowercase hex> entry_utc=<utc of entry n> reason=<word> chain=<64 lowercase hex>
```

`<anchored UTC>` is when the line was written. `<word>` is lowercase letters, digits and `_` (for example
`service_start`, `periodic`, `service_stop`, `startup_failed`, `diagnostic_report`, `archive_attach`,
`archive_swap`). ` chain=...` has been written on every line since 2026-11-12; older lines end after the
reason. A line is read with this regular expression, after removing leading and trailing white space:

<!-- spec:anchor-line -->
```text
^(?P<utc>\S+) seq=(?P<seq>\d+) hash=(?P<hash>[0-9a-f]{64}) entry_utc=(?P<eutc>\S*) reason=(?P<reason>\S+?)(?: chain=(?P<chain>[0-9a-f]{64}))?$
```

The reader is wider than the writer: it accepts any reason without spaces and an empty `entry_utc`
(`entry_utc` is never used by verification). Blank lines are skipped. A line that does not match (for example a partial last line after a power cut) is
reported as a note and otherwise ignored. Bytes that are not ASCII are read as a replacement character (so
such a line does not match).

### 8.2 Reading the heads on a drive

Given a drive or folder to check against ("drive" below):

* If it is a file: a `.log` file is read as an anchor log, a `.json` file as a review manifest.
* Otherwise the folder itself, then each of its parent folders up to the top of the drive, is searched for
  `Sentinel/*/INDEX/chain_heads.log` and `Manifests/*/Export_Manifest.json`; the first folder where either is
  found is used.
* From an archive drive's anchor log: each matching line is a head with its `seq`, `hash` and `chain` (if
  present); its **saved time** is the line's first field; its **camera** is the `<camera>` folder name.
* From a review manifest: `recording_log_head` is a head only if `seq` is a JSON integer and `hash` is 64
  lowercase hex; `chain` is used if it is 64 lowercase hex; its **saved time** is `recording_log_head.utc`
  (if a string); its **camera** is the manifest's `camera_id` (if a string). An unreadable manifest is a note.
* A drive where nothing is found is a note, and (9.4) makes the result NOT CONFIRMED.

### 8.3 Heads kept on the computer, and heads given by hand

Heads from the anchor log beside the database, from `status.json` (`integrity.ledger_chain.seq` integer and
`.hash` string; saved time `generated_utc`), and given with `--expect-head` (`<seq>:<64 hex>`, case
ignored) are **local** heads. They are always compared with the log, whatever log name they carry.
`--no-local-anchors` leaves out the first two.

## 9. Verification

### 9.1 Inputs

* the database, opened read-only;
* the local heads (8.3) and the heads of each drive given (8.2), each drive head marked with its drive;
* optionally this log's camera ID (the recorder's configured camera; an examiner uses the `camera_id` of the
  log's runs), used only to tell another camera's drive heads apart;
* optionally the folder of the recording files, for the file check (9.7).

If the database file does not exist the result is ALTERED with `ledger_missing` (the command-line tool
instead stops with exit status 2 before checking). If the table `ledger_chain` does not exist: ALTERED,
`chain_missing`, and nothing more is checked. Let `end` be the highest `seq` in `ledger_chain` when the check
starts, and `ledger_chain_pending` (if the table exists) be read at the same time. If the table has no
entries: ALTERED, `chain_empty`.

Sentinel's own check reads in many short read transactions so that it can run while the recorder writes;
the chain is append-only, so the result is the same as reading one snapshot taken at the start. An
implementation checking a copy of the database can read it in one go.

### 9.2 Pass 1: the chain, entry by entry

First (step 0, added 2026-12-12): every entry with `seq` below 0 is `illegal_entry`, with no position. The
recorder numbers from 0, so such an entry is outside the chain; without this step it would still count as a row's
latest entry in 9.5 and 9.6, and could make a row added outside the recorder look logged.

For `n` = 0, 1, ... up to `end`, with `prev` starting as 64 zeros, take the entry with `seq = n`:

1. No such entry: `entry_missing` at `n`; stop the pass.
2. `record` is not a JSON object with members of the types in section 3 (`v` the integer 1 or 2, `seq` an integer,
   `utc` and `kind` strings, `table` and `key` a string or null, `data` an object or null; `true`/`false` are
   not integers), or re-writing those seven members as canonical JSON does not give back `record` exactly
   (so no other members, and nothing written differently): `entry_unreadable` at `n`; stop.
3. `record.seq` is not `n`: `entry_out_of_place` at `n`; stop.
4. `prev_hash` is not `prev`: `link_broken` at `n - 1` (at 0 for `n = 0`); stop.
5. `entry_hash` is not the hash of section 4: `entry_altered` at `n`; stop.
6. The look-up columns `kind`, `ref_table`, `ref_key` differ from the record's `kind`, `table`, `key`:
   `entry_index_altered` at `n` (the pass goes on).
7. If `n = 0`, this log's **name** is this `entry_hash` and its **start time** is this record's `utc`.
8. The first of these rules that applies (each finding is `illegal_entry` at `n` unless said otherwise):
   0. `v` is not the entry's format (3.1): `v` is 2 and `table` is not a format-2 table (also when `table` is
      null), or `v` is 1 and `table` is a format-2 table.
   1. `kind` is not in the table of section 6.1; or a kind whose Table is "—" has a `table`, or another kind
      has none; or `key` is null when `table` is not, or the other way round.
   2. `table` is not a covered table, or `kind` is not listed for it.
   3. `kind` is `genesis` and `n` is not 0, or `n` is 0 and `kind` is not `genesis`; or `kind` is `adopted`
      and the previous entry's kind is neither `genesis` nor `adopted`.
   4. `kind` is `genesis`, `discrepancy` or `protection_gap` and `data` is not an object.
   5. `kind` is `genesis` and `data.pre_existing_rows` is present, not null, and not an object whose values
      are all integers.
   6. `kind` is `genesis`: if `data.previous_chain_missing` is present and is neither null nor `false`, the
      finding `chain_restarted`. If `pre_existing_rows` has a count above 0, a note says how many rows were
      adopted, and that changes to them before the genesis time cannot be detected.
   7. `kind` is `discrepancy`: the finding `discrepancy_recorded`. Remember `n` as a discrepancy of the row
      (`data.table`, `data.key`), both taken as text.
   8. `kind` is `protection_gap`: a protection gap `protection_gap` at `n` (not a finding).
   9. A row kind whose `data` is null (this is how `row_uncovered` would be met if it got this far).
   10. A row kind whose `data` is not exactly a snapshot of its table: other members than the covered
       columns (5.1, with the run-end columns exactly when `ended_utc` is not null), or a `segments` or
       `audio_files` snapshot whose `state` is not a sealed state.
   An entry whose values make a rule impossible to evaluate (a value of a type the recorder never writes)
   is `illegal_entry` at `n`; it never stops the check.
9. If `kind` is `event` and `data.code` is `"recording_log_started"`, read a **link** from it (9.4).
10. Compare the heads whose `seq` is `n` (9.4).
11. `prev` becomes this `entry_hash`. The head of the log is now (`n`, `entry_hash`, `utc`).

Let `verified` be the number of entries the pass went through without stopping (the `n` it stopped at, or
`end + 1`). If the pass stopped, a note says that checks after the first broken entry are reported but
cannot be fully trusted.

### 9.3 After pass 1: heads beyond the log

Every head with `seq ≥ verified` that is not set aside as another log's (9.4): `log_truncated` at `verified`
(the log is shorter than a head saved earlier), handled like a mismatch in 9.4.

### 9.4 Heads, drives and the logs this log replaced

**Links.** A link is read only from an entry of kind `event` (never from `adopted` or `chain_repair`, and only
from the part of the chain that pass 1 went through) whose `data.code` is `"recording_log_started"`. The
event's `data.detail` is TEXT holding a JSON object (anything else: no link). From its member `previous_log`
(an object) and from each object in its member `earlier_logs` (an array), take `chain` (only if it is 64
lowercase hex) and `chain_seq` (only if it is a JSON integer). Each object with at least one of them is a
link, with the entry's `utc` as the link's time. ("Start a new recording log" writes this event as the
first entry after genesis of the new log; `previous_log` is the log it replaced and `earlier_logs` the ones
that log had replaced.)

A head is **linked** if, for some link: both the head and the link have a log name and they are equal; or
at least one of them has no log name, the link has a `chain_seq`, the head's `seq` is not greater than it,
and the head has a saved time that is not later than the link's time.

**Which heads are compared.** A drive head that has a log name different from this log's name (and only once
this log's name is known, from entry 0) belongs to **another log**: it is never compared with this log and
never counts as confirming it. All other heads are compared in pass 1 step 10 with the entry of their `seq`:

* the same `entry_hash`: it matches. A drive head that matches counts as compared for its drive;
* a different `entry_hash` (`anchor_mismatch` at `seq`), or a `seq` beyond the log (`log_truncated`, 9.3):
  * a local head, or a drive head whose log name is this log's: a finding (ALTERED). The drive head counts as
    compared for its drive;
  * a drive head with no log name (written before 2026-11-12): if its camera is known, this log's camera is
    known, and they differ, it is set aside as another camera's (a note). Otherwise, once pass 1 is over: if
    it is linked, it is set aside as a replaced log's (a note); if not, it is NOT CONFIRMED with the same code
    and position, and a message that it may come from another computer or an earlier installation, or that
    the log was rewritten.

**Heads of another log**, once pass 1 is over, in this order:

1. its camera is known, this log's camera is known, and they differ: a note (another camera's log);
2. it is linked: a note (a log this log records replacing);
3. its saved time is earlier than this log's start time: NOT CONFIRMED, `anchor_other_log` (an earlier
   installation used the drive, or this log was rebuilt from its first entry);
4. otherwise: NOT CONFIRMED, `anchor_other_log` (another recording computer uses the drive, or this log was
   rebuilt from its first entry).

(Review 2026-12-10: heads of another log saved before this log started used to be only a note. A log whose
chain was emptied and rebuilt by the recorder then passed as INTACT against the drive that held its true
heads. They now count only when this log itself records replacing that log.)

**Drives.** Every drive given that has no head compared with this log (none matched and none gave an
ALTERED finding) is NOT CONFIRMED, `drive_not_compared`.

### 9.5 Pass 2: each row's entries, and the row as it is now

For each covered table, in the order of `spec:covered`, and for each `key` that has entries of that table
(looked up by `ref_table`/`ref_key`):

1. Take the row's entries in `seq` order, all of them (also any after a break in pass 1). Skip an entry whose
   record cannot be read as JSON or whose `data` is not an object (pass 1 reports it).
2. For each pair of consecutive entries: unless a discrepancy of the row (9.2 step 8.7) lies strictly between
   them, apply section 7. Each change it does not allow is `illegal_change` at the later entry. A value that
   makes the rules impossible to evaluate is also `illegal_change`.
3. Read the row whose primary key equals `key` (in SQLite, `WHERE <pk> = '<key>'`; an INTEGER key compares
   by number).
   * The table or a covered column cannot be read: `table_altered` (no position).
   * No such row: `record_deleted` at the latest entry's `seq`.
   * The row has no snapshot (a segment no longer in a sealed state): `record_unsealed` at the latest entry.
   * Its snapshot is not equal to the latest entry's `data`: if the row is in `ledger_chain_pending` and
     section 7 allows the change from the latest entry's data to the snapshot, a protection gap
     `not_yet_protected` (not a finding); otherwise `record_altered` at the latest entry.

### 9.6 Pass 3: rows with no entry

For each covered table, in the same order, every row that has a snapshot and whose primary key (as text) has
no entry with that table: if it is in `ledger_chain_pending`, the protection gap `not_yet_protected`;
otherwise `record_unlogged` at `verified`. A table that does not exist is a note if it comes after the first
four of `spec:covered` (a log last opened by older software), otherwise `table_missing`. A row whose covered
columns cannot be read is `table_altered`.

### 9.7 Files (only when asked: `--check-files`)

For each `segments` and each `audio_files` key whose row passed 9.5 step 3 without `table_altered`,
`record_deleted` or `record_unsealed`, and whose latest entry has a non-empty `sha256`: the file
`<recording folder>/<rel_path>` of that entry.

* It does not exist: if the entry's `local_deleted_utc` is not null and the table `retention_deletions` has a
  row with that `segment_id` and the same `sha256` (for an `audio_files` entry: a row whose `segment_id` is the
  entry's `segment_id`, the video file it goes with), it was removed by the retention rule after it was
  archived: counted and reported as such, not a finding. Otherwise `file_missing`.
  If the `reason` of that `retention_deletions` row begins with `removed by hand` (0.3.38), it was not the
  retention rule: a person stated that the file had been removed. It is counted and reported apart, with the
  words that it may have no copy anywhere. Such a row is entered once, already in state `DONE`.
* It exists: its SHA-256 must equal `sha256` and, if `size_bytes` is not null, its size must equal it;
  otherwise `file_altered`.

## 10. Results

<!-- spec:findings -->
| Code | Result | Meaning |
|---|---|---|
| `ledger_missing` | ALTERED | the database file was not found |
| `chain_missing` | ALTERED | the log has no `ledger_chain` table |
| `chain_empty` | ALTERED | `ledger_chain` has no entries |
| `entry_missing` | ALTERED | an entry is missing |
| `entry_unreadable` | ALTERED | an entry's record is not in the recorded form |
| `entry_out_of_place` | ALTERED | an entry holds the record of another position |
| `link_broken` | ALTERED | an entry is not the one the next entry was linked to |
| `entry_altered` | ALTERED | an entry's hash does not match its record |
| `entry_index_altered` | ALTERED | an entry's look-up columns differ from its record |
| `illegal_entry` | ALTERED | an entry the recorder never writes (9.2 step 8) |
| `chain_restarted` | ALTERED | the chain was missing and started again; what came before cannot be checked |
| `discrepancy_recorded` | ALTERED | the recorder found a row changed outside it |
| `anchor_mismatch` | ALTERED or NOT CONFIRMED | a saved head does not match the entry of its position (9.4) |
| `log_truncated` | ALTERED or NOT CONFIRMED | a saved head is past the end of the log (9.3, 9.4) |
| `illegal_change` | ALTERED | a change the recorder never makes (section 7) |
| `record_deleted` | ALTERED | a row in the chain was deleted |
| `record_unsealed` | ALTERED | a sealed segment is no longer sealed |
| `record_altered` | ALTERED | a row differs from its latest entry |
| `record_unlogged` | ALTERED | a covered row was never entered in the chain |
| `table_altered` | ALTERED | a covered table or column cannot be read as recorded |
| `table_missing` | ALTERED | one of the first four covered tables is missing |
| `file_missing` | ALTERED | a recording file is missing (9.7) |
| `file_altered` | ALTERED | a recording file differs from its hash (9.7) |
| `protection_gap` | PROTECTION GAP | an entry could not be written when it should have been; the row was re-recorded |
| `not_yet_protected` | PROTECTION GAP | a row's latest change is waiting to be re-recorded |
| `anchor_other_log` | NOT CONFIRMED | heads of another log on a drive that this log does not account for (9.4) |
| `drive_not_compared` | NOT CONFIRMED | nothing on a drive could be compared with this log |

The result of a check:

| Result | When | Exit status |
|---|---|---|
| ALTERED | at least one finding marked ALTERED | 1 |
| NOT CONFIRMED | no ALTERED finding, and at least one NOT CONFIRMED item | 2 |
| INTACT, WITH PROTECTION GAPS | neither of those, and at least one protection gap | 3 |
| INTACT | none of these | 0 |

Exit status 2 is also used when the check could not run at all (no configuration, no database).

What each result means:

* **INTACT**: the log is consistent with itself, with the recorder's rules, and with every head it was
  compared with. It does not rule out entries appended after the last head that left the computer that
  follow the rules (docs/07, "What this does NOT protect against").
* **INTACT, WITH PROTECTION GAPS**: as INTACT, but some entries could not be written when they should have
  been (a system fault, alert V-004). The changes across each gap were still checked against the recorder's
  rules.
* **NOT CONFIRMED**: no sign of alteration was found, but something that was asked for could not be checked:
  a drive with nothing of this log on it, or heads that cannot be tied to this log. It is never reported as
  INTACT.
* **ALTERED**: the log, or a row or file it describes, was changed after it was written, or the log is not
  the one a saved head was taken from. The report names the **first problem**: the finding with the lowest
  position (findings without a position come last).

Notes never change the result. The result (and its exit status) is what an independent implementation MUST
reproduce. The wording of messages, the order of findings with the same position, and the counts in the
report are informative.

## 11. Changes to this format

Columns MUST NOT be removed from a covered table's list in a released format: old entries would no longer
verify. Covering a new column, or a new table, changes what a snapshot is and needs a new chain format
(`v`). Rules in section 7 may be widened only together with a new recorder behaviour, and such a change is
recorded here and in docs/07.

History:

* **Format 1**: everything up to Sentinel 0.3.32.
* **Format 2** (2026-12-11, branch `feature/native-audio`): the covered table `audio_files`, its kinds
  `audio_sealed` and `audio_updated`, its allowed change, and the per-entry format rule of section 3.1 (9.2
  steps 2 and 8.0). A new table rather than new columns of `segments`, so that every existing entry, and every
  entry of the nine format-1 tables written from now on, stays exactly as format 1 writes it: an older recorder
  that writes to the same log never compares a row with a snapshot it does not know how to make (which would
  record a false `discrepancy`). What older software reports is in section 3.1.
