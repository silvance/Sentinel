# Security Design and Deployment Checklist

Nothing here asserts that the camera, workstation or software is approved for any government
network. Approval is the deploying organisation's decision.

## Implemented (Phase 2)

| Control | Where | Verified by |
|---|---|---|
| No network listener, no telemetry, no cloud calls | whole codebase; production config accepts only `rtsp`/`rtsps` client URLs | review; `test_invalid_config_rejected` |
| Test sources (tcp/file, `input_format`) only with `development_source = true`, which raises permanent alert Z-001 | `config.py`, `alerts.py` | unit + integration tests |
| Start-up self-tests (hardening 2026-12-11): before it records, the recorder checks SHA-256 (FIPS 180-4 vectors, also through the file-hashing path that seals recordings), canonical JSON (RFC 8785), the chain entry hash, Ed25519 (RFC 8032) and FFmpeg's picture hash against known answers. A failure stops it before it records (C-001). The SHA-256 of the FFmpeg and FFprobe it uses is written into the recording log at every start (event `self_test`), and a bundled copy that differs from the build manifest also stops it. From 0.3.38 the same event names the build of Sentinel itself (F-PROV-1): the SHA-256 of its build manifest, the source commit and build time the manifest states, and the SHA-256 of the running program file against the manifest; a missing manifest or a program file that differs is a warning in the log (event `build_identity`) and does not stop the recorder | `selftest.py`, `service.py` | `test_selftest.py` |
| `Sentinel.exe self-test` (technician): records a test picture into a temporary folder with its own recording log and checks the program's own work (hashes recomputed, gaps, log INTACT, three kinds of tampering detected); writes a PASS/FAIL report. Its test camera is the bundled FFmpeg listening on **127.0.0.1 only**, for the duration of the command; the real camera, settings and recordings are not touched. This is the one listener Sentinel ever opens, and only on loopback, only on request | `selftest_run.py` | `tests/integration/test_self_test_command.py` |
| Credentials only in a separate file; never in the main config URL, path or query | `config.py`, `credentials.py` | unit tests |
| Credentials redacted from every log line, traceback, ledger text, status file and diagnostic report | `credentials.redact`, `logging_setup` | `test_credentials_never_leak` (real FFmpeg error output) |
| Credentials file must be 0600 and owned by the service account (Linux; startup refused otherwise) | `platform/posix.py`, `service.py` | **not executed** (Linux) |
| Windows: credentials file DACL checked at startup — only SYSTEM, Administrators, the process's own account and `NT SERVICE\SentinelRecorder` may read/change/re-permission it; startup refused (C-001) otherwise. Read from the security descriptor as language-neutral SDDL, not localised `icacls` text | `platform/windows.py`, `platform/winacl.py`, `service.py` | `test_real_file_dacl_and_secret_file_problems` (real DACL, real `icacls` grant), SDDL parser tests on captured strings |
| Windows: camera credentials protected with DPAPI (`CryptProtectData`, machine scope, application entropy) via ctypes; written by `SentinelService.exe set-camera-credentials` (built program; `python -m sentinel.winsvc set-camera-credentials` from source) (getpass, never echoed or logged); ACL restricted *before* the secret is written; read back and compared before replacing the file. Plain TOML still accepted (Linux; Windows fallback with a logged warning) | `winsvc/dpapi.py`, `winsvc/credstore.py`, `credentials.py` | `tests/unit/test_dpapi_credentials.py` (real DPAPI round trips, user **and machine** scope, without admin) |
| Files created 0640 / directories 0750 (umask 027) | `platform/posix.py`, systemd `UMask=0027` | **not executed** (Linux) |
| Windows equivalent of the umask: installer gives spool/data/log an inheritable ACL without inheritance from the parent — SYSTEM + Administrators full, service account modify, nobody else; the configuration folder: Administrators change, service + Users read; the credentials file: Administrators full, service read. Language-neutral `*S-1-…` SIDs. Refuses to re-permission drive roots and system/profile folders | `winsvc/commands.py` | generated commands unit-tested; `icacls` grants/reset **executed on a temp folder** (`test_generated_icacls_commands_execute_and_produce_the_intended_acl`); `/setowner` and the real install **not executed** (admin) |
| Windows service runs as the virtual account `NT SERVICE\SentinelRecorder` (no password, no admin rights, own SID), with only `SeChangeNotifyPrivilege`; no network listener is added | `winsvc/commands.py` | **not executed** (admin) |
| Operators can **read, not write**, the recorder status: `[storage] status_dir` (required for the Windows install) holds `status.json` and `ledger-snapshot.db`; ACL SYSTEM/Administrators full, service modify, local group **"Sentinel Operators"** read (owner may choose `--status-readers users`). The live ledger stays service-only: a WAL-mode SQLite reader needs write access to `-shm`, so the GUI reads a self-contained copy refreshed every 5 min (online backup API, rollback journal, atomic replace; open with `mode=ro&immutable=1`) | `config.py`, `db.write_snapshot`, `service.py` janitor, `winsvc/commands.py` | snapshot + status folder ACL tests (`tests/unit/test_review_fixes.py`, real `icacls` on a temp folder); group creation **not executed** (admin) |
| Service never runs code non-administrators can change: `install` refuses if any file/folder of the interpreter, PYTHONPATH, Sentinel package, FFmpeg folders, or the configuration (it names the FFmpeg path) grants write/delete/re-permission rights to anyone but SYSTEM, Administrators, TrustedInstaller, or is owned by someone else; every service start re-checks the top-level paths (C-001 otherwise) | `winsvc/codeacl.py`, `winsvc/__main__.py` | DACL fixtures (captured Program Files, generated `C:\<folder>` default with Authenticated Users Modify), real scan |
| Sealed originals read-only; rolling audit re-hashes them and alerts V-001 on change | `finalizer.py`, `integrity.py` | `test_audit_detects_modified_original` |
| Integrity fields write-once in the ledger | `db.py` | `test_sealed_integrity_fields_are_immutable` |
| Ledger tamper evidence: SHA-256 hash chain over runs, sealed segments, gaps, events, clock observations, archive copies and problems, archive drive presence and local removals (specification: docs/12); head anchored to `chain_heads.log`, `status.json`, diagnostic reports, every archive drive and every review export; periodic verification raises V-003 (see below) | `ledgerchain.py`, `db.py`, `recorder/integrity.py` | `tests/unit/test_ledgerchain.py`, `tests/integration/test_ledger_chain.py` |
| Audit events: service start/stop, configuration change (config file SHA-256), recovery, integrity failures | `service.py`, `db.events` | integration tests |
| FFmpeg ≥ 6.0 enforced | `service.py` | — (dev host has 9.0.1) |
| Single instance (no double recording) | `platform.acquire_instance_lock` | process test |
| The window's administrator mode ends by itself (hardening 2026-12-11): after 15 minutes without a key, click or wheel in it, when Windows is locked or the user is switched (`WM_WTSSESSION_CHANGE`), with **Lock settings**, and with **Lock this computer**. The administrator window then exits and the read-only window that asked for it comes back; programs it started (Notepad on the settings file) and open Windows dialogs are closed. Work under way finishes first, with the window taking no input | `gui/app/window.py`, `gui/app/elevation.py` | `tests/unit/test_gui_app.py` (offscreen; clock moved, session message fed in); the real UAC hand-over and a real Windows lock **not executed** |

## Residual risks (accepted only with listed controls)

* **B4 — RTSP credentials in FFmpeg's command line.** FFmpeg cannot read the URL from a file.
  Controls: systemd `ProtectProc=invisible` (or `/proc` mounted `hidepid=invisible`), no other
  interactive users on the appliance, a view-only camera account. **Windows has no equivalent of
  `ProtectProc`:** FFmpeg's command line (with the camera password) is readable by any process that
  can open the FFmpeg process with query access. Administrators can always do so; whether a standard
  user can open a process owned by the service's virtual account depends on that process's security
  descriptor and was **not measured** (it needs an installed service). DPAPI protects the file at
  rest only. Controls: no other interactive users, operators as standard (non-admin) users, view-only
  camera account. Not measured on this host.
* **Windows DPAPI machine scope.** Any process on the machine that can *read* the protected file
  can decrypt it; the file ACL is the real barrier. DPAPI does not protect against administrators,
  or against extraction of the machine DPAPI keys from an unencrypted disk (use BitLocker).
* **Same-account tampering.** The recorder account can lift the read-only bit on its own files.
  The rolling audit detects changes; stronger separation (a separate owner via a privileged
  sealing helper, or filesystem immutability) is a Phase 6 option.
* **Ledger tamper evidence is key-less; heads leave the machine on every archive drive and review
  export (2026-11-10), not only by hand.** The ledger is now
  hash-chained (next section): edits are detectable, not impossible. Someone who controls the
  machine can rebuild a self-consistent chain; that is exposed only by a chain head copied off
  the machine earlier. Signed export manifests remain recommended (docs/04).
* **Supply chain.** The build installs its Python dependencies hash-pinned (`requirements/build.txt`,
  `--require-hashes`) and bundles a named LGPL FFmpeg (BtbN release, SHA-256 recorded in docs/08
  §8.6 and of every shipped file in `BUILD-MANIFEST.json`). Remaining: the FFmpeg is a third-party
  binary we did not build (docs/08 §8.4 option 1 is the auditable alternative), and the build
  machine's Python and wheels are trusted as installed. (Updated at review 2026-11-10.)

## Ledger tamper evidence (hash chain)

Requirement E2/E5 (integrity, auditability). Before this, anyone with file access could edit
`sentinel.db` (a segment's SHA-256, its times, its state, a gap, an event) and nothing would show
it. Now the edit is **detectable**; it is not **prevented**.

### What is chained
Every change the recorder makes to a covered row appends an entry to table `ledger_chain`
**in the same SQLite transaction as the change** (sealing a segment is still exactly one
transaction: state + file SHA-256 + times + its gap rows + closing the outage gap + events +
their chain entries). Covered rows and columns (`ledgerchain.COVERED`; the exact column lists are in
docs/12 section 5):

| Table | Covered | Not covered (bookkeeping) |
|---|---|---|
| `recording_runs` | identity, launch, anchor, timeline shift, end time/reason/exit code, clock anomaly, versions, host, redacted command, time method and measured drift; `last_stream_time_s` once the run has ended | `gap_recorded`; `last_stream_time_s` while the run is still recording |
| `segments` | once sealed (FINALIZED/INTERRUPTED/CORRUPT): path, state, stream and UTC times, time source and time correction, size, file SHA-256, content hash, frame-hash sidecar hash, codec facts, warnings, validation detail, sealed time, audit status, local removal time | retry counters, last error, `last_audit_utc`, `updated_utc`; segments still being written (ACTIVE/CLOSED) |
| `recording_gaps` | every column, when opened, updated (retry count, reason, ending note) and closed | — |
| `events` | every column (service start/stop, config change, integrity, audit, errors, exports) | — |
| `clock_observations` | every column (how accurate the PC clock was) | — |
| `archive_copies` | every column: which segment is on which archive drive, its hash, when it was lost or transferred | — |
| `archive_problems` | every column, and when and by whom a problem was acknowledged | — |
| `archive_drive_sessions` | when an archive drive was seen and when and how it left | — |
| `retention_deletions` | every local removal by the retention rule: what, why, the archive copies it relied on, when done; and (0.3.38) every recording a person stated to have removed by hand: by whom, why, which archive copies exist | — |

Entry `n` holds a canonical JSON record (snapshot of the covered columns) and
`h_n = SHA-256(h_{n-1} || record_n)`. Before every write the recorder also compares the row with
its latest entry; if they differ, the row was changed outside the recorder, and a permanent
`discrepancy` entry plus a `ledger_discrepancy` event are written first. A later legitimate update
therefore cannot "launder" an edit by snapshotting the edited values.

If a chain entry cannot be written (an internal fault, e.g. a disk error) the evidence change is
still committed (a savepoint isolates the chain write). The affected rows are remembered in
`ledger_chain_pending`, and operator alert **V-004 "Part of the recording log could not be
protected against changes"** (warning) is raised. This is a system fault, not V-003. At the next
ledger write (also after a restart) each pending row gets a `protection_gap` entry (when and why
the entry failed) and a `chain_repair` snapshot. Its next update is therefore not mistaken for an
outside change. (Hardening 2026-12-11: every write reads `ledger_chain_pending` inside its own transaction.
Before, a second process that had opened the log earlier, for example the archive worker, could write the
row first and record a false "changed outside the recording software", which stayed ALTERED.) If SQLite has aborted the whole transaction, or the savepoint cannot be undone, the
complete transaction is rolled back (`ChainTransactionAborted`). Nothing half-written is committed,
and the finaliser retries the seal as it does any other failed seal. The chain must never be a
reason to lose or corrupt a recording.

### Anchoring (copies of the chain head)
The head `(sequence, hash, UTC)` is copied to:
* `data/chain_heads.log` — append-only text, fsynced; at service start, every
  `chain_anchor_interval_s` (default 15 min, only if the head moved), at service stop, at each
  diagnostic report;
* `status.json` → `integrity.ledger_chain` (rewritten every few seconds);
* every diagnostic report (`ledger_chain.json`, `summary.txt`, covered by the report's MANIFEST);
* **every archive drive** (2026-11-10): appended to `Sentinel/<camera>/INDEX/chain_heads.log` on the
  drive (same line format, fsynced) each time the drive's index is written: when the drive is
  attached, hourly while copying, and at every swap. Each drive that leaves the building therefore
  carries the head as it was when the drive was made safe to remove;
* **every review export** (2026-11-10): `Export_Manifest.json` field `recording_log_head`
  (`seq`, `hash`, `utc`, and since 2026-11-12 `chain`), also printed in the export summary. The
  head, like the drive identity and organisation, is frozen in the export the first time its
  documents are made, so documents written again after an interruption are identical;
* by hand: `Sentinel.exe ledger head` (Command Prompt **as administrator** in the program folder:
  the data folder is service-only; `--config FILE` if not the installed one; from a source
  checkout `python -m sentinel.ledgerchain head --config …`) prints a head an administrator can
  write down or photograph at each drive swap.

**Which log a head belongs to** (review 2026-11-12). Every anchor line written since then ends with
`chain=<hash of log entry 0>`, and the review manifest carries the same value. A drive can hold heads
of another recording log: a drive shared with another recording computer, or a drive reused after a
fresh installation (it keeps its old `chain_heads.log`). When a drive is checked (`--anchors-from`),
heads that name another log are not compared and never count as confirming this log:
* found under another camera's folder or manifest, or heads of an earlier log that this log
  records replacing (its `recording_log_started` event, written by *Start a new recording log*,
  names that log in `previous_log` and the ones before it in `earlier_logs`): a note;
* otherwise: **NOT CONFIRMED** (exit status 2). This computer's own earlier heads name another log
  only if the log was rebuilt from its first entry, which a key-less chain cannot tell apart from a
  second computer writing to the same drive, or from an earlier installation that used it.
  (Review 2026-12-10: heads saved *before* this log was started used to be only a note. A log whose
  chain was emptied and rebuilt by the recorder then passed as INTACT against the very drive that held
  its true heads. A drive reused after a fresh installation is now NOT CONFIRMED, never INTACT.)
Older lines (no `chain=`) are compared as before; one that does not match is noted if it is under
another camera's folder, or was saved before this log replaced an earlier one and is not past that
log's last entry; otherwise it is reported as NOT CONFIRMED with "may come from another recording
computer or an earlier installation, or the log was rewritten" rather than ALTERED. A link is only
believed from a `recording_log_started` event written into the chain as it happened, never from one
adopted when a chain was (re)started. A head that names this log and does not match is ALTERED, as
always. Heads kept on this computer and `--expect-head` are always compared, whatever log they name.
The `chain` value is a label, not evidence: a head is only ever confirmed by its hash.

What anchoring buys: once a head has been copied, any later rewrite of the log up to that entry
changes that entry's hash, so the copy no longer matches. To hide an edit an attacker must find
and rewrite **every** copy made after the edited entry. Copies on this machine (`chain_heads.log`,
`status.json`, reports in `data/diagnostics`) are reachable by the same attacker and only raise the
effort; copies that have **left the machine** (a review drive's manifest, a report e-mailed to
support, a head written in the custody log) cannot be rewritten by them and are what makes a
rewrite detectable. Rolling the database back to an older copy is exposed the same way: a saved
head with a higher sequence number shows the end of the log was removed.

### Verification
`Sentinel.exe ledger verify [--check-files] [--expect-head SEQ:HASH] [--anchors-from DRIVE] [--config FILE]` (as administrator;
`--anchors-from` reads every head saved on an archive or review drive, repeatable; in the window: System ›
Check and history › "Check the log against a drive…";
from a source checkout `python -m sentinel.ledgerchain verify --config …`) checks the log. It is read-only and safe while recording. Exit status: 0 = intact, 1 = altered,
2 = cannot check, 3 = intact with protection gaps. `--anchors-from` given a folder inside a drive
(for example `E:\Sentinel\CAM01`) reads the heads from the drive's top folder. A drive that gives no
head of this log to compare (wrong folder, empty or foreign drive) makes the result
**NOT CONFIRMED** with exit status 2 ("Nothing on … could be compared"), never INTACT. The integrity worker also runs it every
`chain_verify_interval_s` (default 1 h; the first run is about 90 s after start):
1. recompute every entry hash and link; first missing / reordered / edited entry is reported;
2. **recorder rules across each row's entries** (review finding C1, below): a later entry may only
   make changes the recorder makes (docs/12 section 7 is the complete list). Rejected:
   * sealed segments: any change to state or to a write-once column (`db.WRITE_ONCE`: hashes, size,
     path, times, duration, time correction; these may only go from empty to a value), and any change to
     the other covered columns. The exceptions are `audit_status`, `local_deleted_utc` going from empty to
     a time once (retention), and `clock_anomaly` going from 0 to 1.
   * events and clock observations: changed at all;
   * gaps: any change once closed (except `clock_anomaly` going from 0 to 1). While open, only the
     end, duration, next segment, ending run and closing time may change; the retry count may only go
     up; the reason may change only from the placeholder `resuming` to the failure's own reason; the
     detail may only gain one of the ending notes `ended_by` / `planned_period_ended_by`;
   * runs: any change to their identity or launch columns, write-once anchor and timeline values
     that are changed, or end columns changed after the run ended (except `clock_anomaly` 0 to 1);
   * archive copies, archive problems, archive drive presence and local removals: only their own
     columns that are filled in once (lost/acknowledged/gone/done time and reason) and the state changes
     VERIFIED → LOST or TRANSFERRED (archive copies) and DELETING → DONE (local removals);
   * `genesis` / `adopted` entries anywhere except the start of the log, unknown kinds, a kind for a
     table it is never written for, and (hardening 2026-12-11) a row entry whose values are not exactly
     that table's covered columns;
3. compare each covered row with its latest entry (edited, deleted, un-sealed, or never-logged rows);
4. compare with every saved head found (`chain_heads.log`, `status.json`, `--expect-head`);
5. `--check-files`: re-hash every sealed recording file against the SHA-256 in the chain
   (the periodic check skips this — the rolling audit already compares files with their rows,
   and rows are compared with the chain). An original removed by the retention rule after it was
   archived (its chained `local_deleted_utc` is set and a chained `retention_deletions` record with
   the same SHA-256 names it) is reported as "removed by the retention rule; check it on the
   archive drives", not as missing. A recording that an administrator stated to have been removed by hand
   (`removed-by-hand`, 0.3.38) is reported apart, "stated to have been removed by hand", with the warning that
   it may have no copy anywhere. Any other missing file is still ALTERED.
A log entry whose members have types the recorder never writes (for example a kind, table or key
that is a JSON list or object, or a value that cannot be compared) is reported as altered at that
entry; it never stops the check.
It works in many short read snapshots (at most 2 000 entries, keys or rows each, with a short
pause between them), not in one long snapshot, so memory stays bounded. The chain is append-only.
It is verified up to the head seen at the start, and each row is compared with its entries inside
one snapshot, so results are consistent while the recorder keeps writing.
The report names the first log position that can no longer be confirmed, in plain language,
e.g. *"First problem at log entry 57: The recording segment CAM01/…/seg_000003.ts was changed
after log entry 57 recorded it: end_utc was '…' and is now '…'."* A failure raises the operator
alert **V-003 "The recording log has been altered"** (critical, recording continues) and an
`ledger_chain_altered` event (once per distinct first problem).

Measured cost (Windows 11 dev host, this branch's tests): chain bookkeeping ~0.13–0.2 ms per seal
(median), i.e. ~0.2 % of the real per-segment sealing work with 2 s test segments (75 ms median;
production 300 s segments hash far more data, so the share is smaller still).

Verification was measured on a synthetic ledger the size of one year: 105 000 segments of 300 s,
each sealed, content-hashed and audited, plus events. That is 325 502 entries and 746 MB.
* One full check took **26 s** in 292 short snapshots. The longest single snapshot was **0.28 s**.
* Peak Python memory was **9.9 MB** (measured with `tracemalloc`, which made that run 80 s long).
* While a check ran, 435 seals with a checkpoint every 20 took at most **132 ms** each.

The check runs in a background thread on a separate read-only connection, so it never holds the
recorder's ledger lock. The ledger checkpoint is now `PASSIVE`, which never waits for readers, so
it no longer holds the ledger lock while a reader keeps a snapshot open; the WAL is limited with
`journal_size_limit = 64 MB`. Each segment's three snapshots add ~7 KB to the ledger (~2 MB/day at
300 s segments), which is negligible next to the video.

### Ledgers created before this feature
On first start with this software the chain begins with a `genesis` entry recording how many rows
already existed; those rows are **adopted** (one `adopted` entry each). From then on they are
protected like new rows, but **changes made to them before the genesis time cannot be detected**,
and the verify report says so. If the chain is found empty although an earlier chain existed
(schema marker or anchor log present), the new genesis is marked `previous_chain_missing` and
verification reports it as a failure: wiping the chain cannot silently restart it.

### What this does NOT protect against (honest limits)
* **Anything after the last head that left the machine.** The chain has no key. Anyone with write
  access to the data directory can write well-formed entries, and can rewrite `chain_heads.log`,
  `status.json` and local reports. Let *A* be the last chain head copied off the machine (review
  drive, report sent to support, custody form):
  * **Detected:** any change to history up to *A*. That covers rewriting or reordering entries up
    to *A*, cutting the log back below *A*, deleting rows, and appending entries that break the
    recorder rules above. Once a segment's hash, size, times and state, an event, a closed gap or
    an ended run were in the log at *A*, they cannot be changed afterwards without detection,
    whether by editing old entries or by appending new ones.
  * **Not detected:**
    * entries after *A* rewritten or removed (cutting back to *A* and writing a new tail);
    * invented new rows: events, gaps, runs, and even sealed segments together with matching
      invented files;
    * values the recorder itself fills in later, entered falsely. Examples: a content hash not yet
      computed at *A* (asserted by `test_rule_compliant_appends_are_the_documented_limit`), the
      end of a gap or run still open at *A*, an audit status, a clock-anomaly flag.
  * **No off-machine head at all:** the attacker can rebuild the whole chain consistently, and
    verification passes.
  * Going further needs entries the attacker cannot produce. Options are a signature or HMAC key
    the recorder account cannot use (TPM-held, see below), an external append-only witness, or
    copying heads off the machine much more often. Ship heads off the machine routinely.
* **A compromised recorder.** Whoever runs code as the recorder can write false data through the
  normal path; the chain then faithfully records the false data. The chain proves the log was not
  changed *after* writing, not that what was written is true.
* **Prevention.** Nothing stops deletion of the whole data directory or the database; that is
  detectable only by absence (missing drive exports, gaps in custody records).
* **Trusted time.** The UTC in each entry is the host clock (docs/03, E1); it is not a timestamp
  from an independent authority.
* **Uncovered data.** Bookkeeping columns listed above, segments while still being written
  (seconds to minutes before sealing), and any column added by later schema changes until the
  chain format lists it.
* **Downgrades.** Older software writes rows without chain entries; verification then reports
  them (correctly) as unlogged. A fresh installation must archive the old `chain_heads.log`
  together with the old database, or its saved heads will (correctly) not match the new log.
  Heads of the old log on archive or review drives are told apart as described under "Which log a
  head belongs to" (noted, or NOT CONFIRMED; not ALTERED). A drive cleared by "Return to service"
  or erased holds none.
* There is no acknowledgement mechanism: once V-003 is raised it stays raised for that ledger.
* `ledger_chain_pending` is not chained. Someone who writes a pending marker for a row can make a
  later *rule-compliant* change to it be reported as a protection gap (V-004) rather than an
  alteration (V-003). Rule-breaking changes are still V-003, and V-004 still calls support.

### Review findings (independent QA, wave 2)
| ID | Finding | Status |
|---|---|---|
| C1 HIGH | An edit to a sealed segment's `sha256`/`size_bytes`, plus one well-formed appended `segment_updated` entry, passed verification even with an earlier off-machine anchor, and was later anchored. | **Fixed:** recorder rules are enforced across each row's entries (finding `illegal_change`/`illegal_entry`). The reviewer's script is a regression test (`test_reviewer_forged_append_with_earlier_anchor_is_detected`), and 13 more append cases are tested. **Remaining (by design, documented above):** rule-compliant appends after the last off-machine anchor. These need a keyed or attested chain. |
| C2 MED | Internal chain faults raised V-003 and left rows permanently "unlogged". The next normal update was then reported as a change made outside the software. | **Fixed:** new V-004 (system-fault wording); pending rows are persisted and re-recorded with `protection_gap` + `chain_repair`; verify reports them as protection gaps (CLI exit 3), and still flags rule-breaking changes across the gap. An aborted transaction, or a savepoint that cannot be undone, rolls the whole seal back and it is retried (tested; nothing half-written, no blocking). |
| C3 LOW-MED | The hourly verify held one read snapshot for 15–25 s at year scale while the hourly `wal_checkpoint(TRUNCATE)` waited under the ledger lock; peak memory ~100 MB. | **Fixed:** verification uses short snapshots (longest 0.28 s at year scale); the checkpoint is `PASSIVE` plus `journal_size_limit`; peak memory is 9.9 MB; seal latency while verifying is at most 132 ms (measured above; unit test with a concurrent writer). |

### Why key-less (no HMAC / signature key) on this branch
* A key-less SHA-256 chain can be verified by anyone, including an examiner with no Sentinel
  secrets, from the specification below. That is the property courts and reviewers need most.
* An **HMAC keyed on this machine** (e.g. a key protected with Windows DPAPI, which another branch
  uses for camera credentials) does not stop the main threat: an attacker running as the recorder
  account can ask DPAPI to unprotect the key and recompute valid HMACs. It *would* stop an attacker
  who only has the disk offline (DPAPI keys are not usable without the account's credentials), at
  the cost of: verification needs the key (examiners cannot verify independently), key loss makes
  the log unverifiable, Linux has no DPAPI equivalent (would need a TPM or kernel keyring), and a
  cross-branch dependency. **Not added; recommended as an optional second column later**, keeping
  the key-less chain for examiners.
* **Signatures with a TPM-held key** (or a hardware token) are the strong option: the key never
  leaves the TPM, so even the recorder account cannot forge old entries offline. It needs either a
  new dependency (`cryptography`) or platform APIs (Windows CNG/TPM via ctypes, `tpm2-tools`),
  TPM availability on the deployment hardware, and administrator rights to provision — none of
  which this branch can verify. Deferred to Phase 6 together with signed export manifests.
* The cheapest real improvement is operational, not cryptographic: put the chain head in every
  export manifest and in the drive custody form.

### Chain format 1 — specification for independent verification
The normative specification is **docs/12_LEDGER_CHAIN_SPEC.md**: the record format and canonical JSON, the
covered tables and columns, every entry kind and the tables it is written for, the changes the recorder makes
between two entries of a row, the anchors and their line formats, how heads on a drive are told apart, and
what each verification result means. An examiner can re-implement verification from it alone.
`tests/unit/test_ledgerchain_spec_conformance.py` fails when the code and docs/12 drift apart, and
`tests/unit/test_ledgerchain.py::test_an_examiner_can_verify_from_the_written_specification`
re-implements the hash links with only `sqlite3`, `hashlib` and `json`.

Chain format 2 (branch `feature/native-audio`, 2026-12-11; docs/12 section 3.1) adds one covered table,
`audio_files` (the camera's own sound files), marked per entry by `"v":2`. All other entries stay format 1. Older
software, Sentinel 0.3.32 and version 1 of `tools/sentinel_verify.py`, reports a log with format-2 entries
ALTERED (it cannot read them), never INTACT; logs without them it checks as before.

(Hardening 2026-12-11: the summary that used to be here, and the module docstring of `ledgerchain.py`, had
fallen behind the code. They listed four covered tables instead of nine, missed nine kinds and the
`chain=` field, and said a gap's reason or detail never changes. An examiner following them would have
called a genuine log altered.)

## Deployment checklist (draft)

- [ ] Camera on an isolated switch/VLAN with no default gateway; recorder has no Internet route.
- [ ] Camera: cloud/P2P/UPnP disabled; firmware version recorded; view-only RTSP account created.
- [ ] Camera RTSP URL verified (vendor docs or ONVIF GetStreamUri); codec H.264, GOP ≤ 2 s, smart codec off.
- [ ] Audio inclusion decided and documented by the responsible authority (default: excluded). If included:
      Status › Recording › Sound reads "Recorded (…)" on site (with native sound: "… The camera's own sound is kept unchanged as well"), and no N-001 / N-002 / N-003 alert is shown.
- [ ] Ubuntu LTS, full-disk encryption per policy, automatic updates disabled; updates applied from an approved offline mirror.
- [ ] Dedicated `sentinel` service account (no login shell); operators and administrators in separate groups.
- [ ] `/etc/sentinel/camera.secret` 0600 owned by `sentinel`; `/etc/sentinel/sentinel.toml` root:sentinel 0640.
- [ ] systemd unit installed as shipped (`ProtectProc=invisible`, `UMask=0027`, watchdog, `Restart=always`).
- [ ] NTP from an approved local source (or documented manual time procedure); `timedatectl` shows synchronised.
- [ ] Windows: Windows Time service set to start automatically (it is demand-start on Windows Home and was found stopped on the development PC) and pointed at the approved source; `w32tm /query /status` shows a stratum and a recent "Last Successful Sync Time". The diagnostic report's clock observations must show `synchronized = 1` (docs/03 §4.4).
- [ ] Suspend/hibernate disabled; BIOS set to power on after power loss; UPS recommended.
- [ ] SSH disabled or restricted to administrators; no remote desktop.
- [ ] Removable-drive filesystem approved (risk C1); drive preparation authority decided (docs/04 §4).
- [ ] Acceptance tests (docs/06) and the bench test, soak and operator dry run (docs/09_BENCH_TEST.md) run on the deployment hardware with the real camera; results filed.
- [ ] Recording-log chain head (`Sentinel.exe ledger head`, Command Prompt as administrator) recorded on the custody form at every drive swap; `Sentinel.exe ledger verify --check-files --expect-head <last head on the custody form>` run before any evidence hand-over (exit status 0 = intact).

### Windows deployment (draft; see docs/branches/design-windows-service.md)

- [ ] Program (Python or the PyInstaller **one-folder** build, Sentinel, FFmpeg) under `C:\Program Files\Sentinel` — not in a personal user folder (the service account cannot read those; `install` refuses).
- [ ] Configuration in `C:\ProgramData\Sentinel\config\` with full `[tools]` paths; data/spool/logs and a separate `status_dir` in dedicated folders (example: `config/sentinel.windows.example.toml`). Never under a folder created directly in `C:\` without fixing its permissions (Authenticated Users: Modify).
- [ ] Status readers (owner decision: local group `Sentinel Operators`, the install default): add each operator account with `net localgroup "Sentinel Operators" <account> /add`. `--status-readers users` exists only as an explicit alternative.
- [ ] Elevated Command Prompt in the program folder: `SentinelService.exe set-camera-credentials --config …`, then `SentinelService.exe install --config … --dry-run`, review, then `install --config …` (or the Sentinel window: System › Service › **Install / repair service…**; from a source checkout `python -m sentinel.winsvc …`).
- [ ] `SentinelService.exe status --config …` shows RUNNING, folders "OK" (no "OWNED BY ANOTHER ACCOUNT", no "LINKS TO OTHER FOLDERS"), credentials "DPAPI-protected; permissions: OK", time synchronisation "yes".
- [ ] Time (owner decision): a small local time server on the camera network; `install --time-server <host>` sets the Windows Time service to start automatically, starts it, and points it at that server (`sc.exe config w32time start= auto`, `sc.exe start w32time`, `w32tm /config /manualpeerlist:<host>,0x8 /syncfromflags:manual /update`, `w32tm /resync /nowait`). Without `--time-server` the service is still set to automatic but keeps the Windows default source (no Internet on the appliance ⇒ T-002 until a server is configured). Afterwards `winsvc status` must show time synchronisation "yes".
- [ ] Operators are standard users (not administrators); sleep/hibernate disabled (done by `install` unless `--keep-power-settings`); power-on after power loss set in the BIOS/UEFI.
- [ ] **BitLocker on the recording laptop's system and recording drives** (Settings → Privacy & security → Device encryption / BitLocker; Windows Home offers Device encryption only on supported hardware). Recovery key stored per policy, never on the laptop. Without it, anyone who takes the laptop can read the recordings off its disk.
- [ ] Unattended placement (e.g. a communications closet): mains power, lid closed only after `winsvc status` shows no H-001, screen locked ("Lock this computer" or Windows key + L). Locking or signing out does not stop recording (service); sleep does. Do not use an imitation lock screen (docs/branches/schedule-and-unattended.md).
- [ ] Prepared in advance with `Sentinel.exe setup --camera-later`: on site, `Sentinel.exe set-camera` (as administrator when the service is installed) reported "The camera answered", and the screen changed from "Not recording: camera not added yet" (P-002) to "Recording normally". A laptop must never be left on site still showing P-002.
- [ ] If a recording schedule is used: `Sentinel.exe schedule --days 14` output checked and filed with the deployment record.
- [ ] Reboot test: recording resumes with nobody logged in; kill test (`taskkill /F` on the service process) shows a restart within ~5 s.

### Access control of Sentinel's own folders and programs (hardening 2026-12-11)

Findings of the review of 2026-12-10, and what is done now. Tests: `tests/unit/test_hardening_privileged.py`.

* **Owners after *Install / repair service*.** First-run setup and the recorder run as a background process create
  files before the services exist; they belonged to the account that made them. The install reset their
  permissions but set the owner of the top folder only, and an owner can always give itself access again
  (reproduced: a reset `sentinel.db` written again by its owner after a self-grant). The install now runs
  `icacls <folder> /setowner *S-1-5-32-544 /T /C` over spool, data, logs and status, and then checks the owner of
  every file and folder (`check_owners`): `icacls /C` exits 0 even when it set no owner. Owners allowed: SYSTEM,
  Administrators, TrustedInstaller and the two services' own accounts; files in `status\requests` are the operators'
  and are not looked at. `winsvc status` reports files and folders owned by another account.
* **Links.** `icacls /T` follows directory junctions, with or without `/L` (tried on Windows 11: an explicit entry on
  a file outside the folder was removed through a junction). A link planted in Sentinel's folders would carry the
  install's `/reset` and `/setowner` to files elsewhere. Sentinel makes no links there, so the install refuses to go
  on when one is found (`refuse_links`, before and after those steps) and `winsvc status` lists them. **Residual:**
  between the check and the `icacls` steps (seconds), the account that owned the files could still make a link
  inside a folder it owned. The second check finds it afterwards, but cannot undo what `icacls` did through it.
* **Update folders.** The work and staging folders beside the program folder are created private to
  administrators; an update, rollback or install is refused when others may change the program folder, the
  version kept beside it, or the folder that holds them; program files that are not in the build manifest and could
  run as code are refused. Details and the recovery after a power loss mid-swap: docs/08 section 10.
* **Archive copy service.** It now refuses to start, like the recorder, when its program files or configuration
  can be changed by non-administrators (listed open since review 2026-11-12, #172).
* **Settings.** Empty `[storage]` folder names are refused (`""` became the configuration folder, which Users may
  read). The data and log folders may not be the recordings folder or lie inside it (*Start a new recording log*
  deletes everything in the recordings folder). `nan` and `inf` are refused in every number (#131: a `nan` threshold
  switched its check off).
* **`set-camera`** writes the configuration first and the camera sign-in second; if the sign-in cannot be written,
  the earlier configuration is put back, so the address and the sign-in always belong together. A camera reached
  over `rtsps` stays `rtsps`.
