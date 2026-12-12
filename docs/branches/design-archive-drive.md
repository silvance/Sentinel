# Branch `design/archive-drive` — continuous archive drive (built on `req/review-drive-export`)

> **Rebased** onto `req/review-drive-export` @ `94c778c` (its review fixes). Conflicts were only in
> `config.py` (both branches add an optional section: `[export]` and `[archive]` kept side by side)
> and `config/sentinel.example.toml` (both examples kept). Reused from the updated export branch:
> fail-closed `protected_volume_conflicts` / `system_paths` (the archive now refuses the spool, ledger,
> log **and** system volumes, and refuses when the volume cannot be examined) and `retry_locked` for
> every archive ledger call. `fileio.py` / `db.py` / `alerts.py` merged without conflict (my
> `write_new(fsync_every=...)`, `ARCHIVE_DDL`, WAL-open retry and A-codes are unchanged). Export's new
> content-check levels do not apply: the archive copies originals only, verified byte-for-byte.

## 1. Summary
Recordings still always land on the internal disk first. A new background program copies every
finished recording, oldest first, to an attached archive drive (for example a 3.5" disk in a
dock), reads each copy back from the drive and checks its fingerprint before counting it as
archived. If the drive is slow, missing or full, recordings simply wait on the internal disk and
the status shows "Not yet archived: N h"; nothing is ever deleted. An operator can press "Swap"
(today: a command) to make the drive safe to remove; the next drive continues automatically.
The drive always carries its own index of what is on it.

## 2. Requirements addressed
| ID | What | Stated / design choice |
|---|---|---|
| S1 | Onboard buffer + chunked copy to a slow/absent platter drive; drives swappable | Stated. **Mechanism is a design choice** (below) |
| R3 | Recording never writes to the removable drive (the archive worker only reads the spool) | Stated |
| E2 | Every archived file read back bypassing the OS cache and compared with the SHA-256 recorded at sealing; recorded in `archive_copies` only after that | Stated |
| E3 | Gap list on every drive (`gaps.csv`, `gaps[]`), plus footage in the drive's span that is on another drive / not yet archived | Stated (format is a design choice) |
| E4/E6 | Originals copied unchanged; local recordings never modified or deleted (no retention implemented) | Stated |
| E7 | Tests for drive absent/full/removed/swap, recording undisturbed | Stated |
| U6/U7 | Archive runs independently of the recorder; plain-language A-0xx alerts shown in the recorder's status | Stated; codes are a design choice |

**Design choices (owner may revisit):**
* **Separate low-priority process** `python -m sentinel.archive run` (the worker class can also run as
  a thread, used by tests). Why: a failing USB disk can block a system call for minutes — only the
  archive process stalls, never the recorder, its watchdog or its shutdown; Windows background mode
  (CPU + I/O + memory priority, `PROCESS_MODE_BACKGROUND_BEGIN`) and Linux `nice`/`ioprio` apply
  cleanly per process; no GIL contention with the recorder's threads; same model as the export.
  The two processes share the SQLite ledger (WAL).
* **Copy mechanism:** per file, 8 MiB chunks through a byte-rate throttle (default 40 MB/s ≈ 27×
  a 12 Mbit/s camera), `.partial` with fsync every 64 MiB, final fsync, no-replace rename (reused
  `TargetIO.write_new`, which also refuses bytes that do not hash to the sealed value), then
  uncached read-back (reused `open_unbuffered`, 8 MiB reads, throttled at 2× the rate) and
  comparison with the sealed hash; then mark read-only, insert `archive_copies`, append a journal
  line. Read-back failure → the bad file is renamed `*.unverified-<UTC>` (kept, never claimed,
  never deleted) and copied again, up to `verify_attempts` (3), then alert A-006 and skip.
* **Order:** oldest first by ledger insertion order (never wall-clock text). Per segment: media
  file, then its per-frame sidecar; sidecars that the deferred content hasher produces later are
  picked up in a later pass. CORRUPT segments go to `Sentinel/<camera>/Quarantine/`.
* **Layout:** `Sentinel/<camera>/<YYYY-MM-DD>/<HHMMSS>Z_<HHMMSS>Z_<seg8>.ts`; since 0.3.5 the sidecar
  is `Sentinel/<camera>/Fingerprints/<YYYY-MM-DD>/<same name>.framehash.txt` (before: next to the
  video; copies made then keep their recorded path) and `Sentinel/<camera>/Playlists/<local date>.m3u`
  plays a local day's verified originals in order (not evidence, not in SHA256SUMS; see §Two drives),
  **UTC** names (no DST ambiguity; the reviewer-friendly local names are the review export's job),
  `<seg8>` = first 8 hex digits of the segment id (unique even for two segments in the same second).
* **Self-describing drive:** `Sentinel/<camera>/INDEX/archive_index.json` (`format: sentinel-archive-index`,
  v2 — per camera since the QA review: copies with UTC + local times, flags, verify method; gaps; `not_on_this_drive[]`; coverage),
  `archive_index.csv`, `gaps.csv`, `SHA256SUMS.txt` (`sha256sum -c` from the drive root), and
  `README_ARCHIVE.txt`. Built **only** from verified `archive_copies` rows. Each file is written as
  `.partial`, fsynced, read back uncached, then atomically replaced (SHA256SUMS last). Rewritten on
  attach, after each `index_every_s` (1 h) of copied footage, after 1 h of wall time with new copies,
  and on swap. Because copies are only ever added, an older index is always a correct subset; between
  rewrites `verified_journal.csv` (one fsynced line per verified file; torn last line ignored) documents
  the newest copies — so a drive pulled at any moment documents everything verified on it (index ∪ journal,
  checked by every test). Every generation is recorded in `archive_indexes`.
* **Swap:** `request_swap()` / `python -m sentinel.archive swap` (control file in `data_dir/archive_control/`)
  → the file in flight is finished and verified if that takes ≤ `swap_max_wait_s` (120 s), otherwise
  abandoned (its `.partial` discarded) → stray partials removed → index written and read back →
  `SafeRemover.flush` + `eject` (the export branch's protocol; only `ManualRemovalFallback` ships, so
  the status is REMOVE_MANUALLY with "Safely Remove Hardware" wording; a real ejector from
  `sentinel.drives` makes it SAFE_TO_REMOVE) → the swapped drive is never written again until it has
  been removed or the operator runs `resume`.
* **Unexpected removal:** the failing copy is not recorded; the `.partial` stays on the drive and is
  deleted on the next attach (only `*.partial` files are ever deleted, and only on the archive drive);
  a final file renamed but not yet verified is re-verified on return (`already_present=1`).
* **Resume policy** `resume_policy = this_drive` (default, as specified: a new drive gets everything
  from the oldest segment not verified on *that* drive) or `any_drive` (continue with what is on no
  archive drive yet). "Not yet archived: N h" always means *not verified on any archive drive*.
* **Drive acceptance (revised after QA, see §8):** `VolumeScanLocator` finds archive drives by marker
  (`role: "archive"`) on every mounted volume (Windows: volume GUID paths), never by letter. Originally:
  `ConfiguredPathLocator` watched `[archive] drive_path`; with
  `require_drive_marker = true` (default) only a drive with `SENTINEL_DRIVE.json` (`drive_uuid`,
  written by the drive-preparation branch) is used, else A-005 and nothing is written. An archive
  location on the volume of the recording storage, the ledger, the logs or the operating system is
  refused (fail closed, same check as the review export). Identity/`drives` row reused from the export.
* **Index cadence is not "after every copy"**: the journal covers the gap, so a large index is not
  rewritten every few minutes onto a platter drive.

## 3. What changed
* New `src/sentinel/archive/`: `worker.py` (loop, attach/detach, copy+verify, swap, index, status),
  `io.py` (`ArchiveIO(TargetIO)`, `Throttle`, atomic index replace, journal append, partial cleanup),
  `ledger.py` (`ArchiveLedger`: pending/backlog queries, `record_verified` refuses a hash ≠ sealed),
  `index.py`, `layout.py`, `status.py` (`archive_status.json`, `Condition`→alerts, `recorder_view`),
  `locator.py`, `priority.py`, `hosting.py`, `__main__.py`; benchmark + synthetic segments moved to
  `tests/tools/archive_bench.py` (not shipped)
  (`run | swap | resume | status | bench`).
* `src/sentinel/db.py`: separate `ARCHIVE_DDL` (`archive_copies`, `archive_indexes`), one line in
  `_migrate`; **and** a retry around `PRAGMA journal_mode=WAL` — found by the tests: recorder and
  archive opening a *new* ledger at the same moment failed with "database is locked" (SQLite does not
  apply `busy_timeout` to the WAL switch). This would have hit a first boot.
* `src/sentinel/config.py`: optional `[archive]` section (`ArchiveConfig`, validated; default disabled).
* `src/sentinel/export/fileio.py`: `TargetIO.write_new(..., fsync_every=None)` + `_fsync` hook
  (backward compatible; export behaviour unchanged).
* `src/sentinel/alerts.py`: A-001 no drive, A-002 drive full, A-003 removed without preparing,
  A-004 backlog too long (critical), A-005 drive cannot be used, A-006 files could not be verified,
  A-007 archive copying not running, A-008 local recording unreadable. None stops recording.
  Escalation: A-001 WARNING (NOTICE right after a proper swap); A-002 WARNING → CRITICAL when the
  backlog exceeds `backlog_alert_hours` (24 h), which also raises A-004 CRITICAL.
* `src/sentinel/service.py` / `status.py`: when `[archive] enabled`, the recorder's `status.json` gets
  an `archive` section (state, drive, message incl. "Not yet archived: N h") and the A-0xx alerts
  (missing/stale archive status ⇒ A-007). Additive field; overall recording status unaffected.
* `config/sentinel.example.toml` `[archive]` example; `packaging/systemd/sentinel-archive.service`
  (draft, NOT EXECUTED); `docs/04` implementation note.
* Tests: `tests/archive_helpers.py`, `tests/unit/test_archive_units.py` (30),
  `tests/integration/test_archive_drive.py` (3).

## 4. Tests (Windows 11, Python 3.14, FFmpeg 9.0.1, i7-12700K, 96 GB RAM, internal NVMe SSD)
* After the rebase onto `94c778c`: `"…\.venv\Scripts\python.exe" -m pytest tests/unit -q -p no:cacheprovider`
  → **120 passed** (90 from the export base + 30 archive). Before the rebase: 113 (84 + 29).
* `… -m pytest tests/integration/test_archive_drive.py -q -p no:cacheprovider -s` → **3 passed**
  (after the rebase: 3 passed, 138 s; lag −0.034..0.012 s, max progress interval 1.024 s while archiving).
* After the rebase: `… -m pytest tests/integration/test_review_export.py -q -p no:cacheprovider` →
  **26 passed** (81 s) — the export branch is unaffected by the archive hooks.
* Full integration suite: see §4a.

Unit tests cover: backlog drains oldest first, sidecars, periodic fsync, local spool byte-identical
and read-only afterwards; CORRUPT → Quarantine; drive absent → A-001 → inserted → copies; unplug
mid-write (partial left, nothing claimed, A-003, resume discards partial and copies again); unplug
during read-back (renamed file not claimed, re-verified on return); EIO with drive present (partial
discarded, retried); full before copy (A-002, nothing written); ENOSPC mid-copy then a new drive
(this_drive restarts from the oldest); backlog over threshold → A-004 + A-002 critical; corrupted
writes → moved aside ×2, A-006, nothing claimed; tampered local file → A-008, not archived; existing
identical file re-verified; unprepared drive refused (A-005, nothing written); swap with fake ejector
for both policies (swapped drive not written again while still inserted; A-001 NOTICE after removal);
`any_drive` index lists segments held on another drive; manual-removal fallback + `resume`; swap
mid-copy finishing vs abandoning the file in flight; thread start/stop; hourly index cadence + journal;
torn journal line; alert rules and catalogue wording; stale status → A-007; throttle; config validation;
ledger refuses an unverified hash. Every test that touches a drive runs `check_drive`: every claimed
file exists with the sealed hash, the index lists only verified copies, SHA256SUMS = index,
index ∪ journal = all verified copies (and = index after a swap).

**Recording undisturbed (measured, `test_recording_unaffected_while_archive_drains_large_backlog`):**
simulated camera 1280×720 @ 30 fps, 4 Mbit/s target, 2 s segments; archive and spool on the **same**
internal SSD (worse than production). Sampled the recorder's own measurements every 50 ms:

| Window | samples | stream lag min..max (s) | max time since FFmpeg progress (s) |
|---|---|---|---|
| baseline, recording only (8 s) | 159 | 0.000 .. 0.031 | 1.008 |
| archiving 1.2 GB at 40 MB/s throttle (45.5 s) | 904 | 0.000 .. 0.031 | 1.025 |
| archiving 4 GB unthrottled (9.0 s, ≈ 444 MB/s) | 178 | 0.000 .. 0.032 | 1.018 |

One recording run, no gap row, all 40 real segments contiguous and FINALIZED, max seal latency
0.25 s; all sealed segments (synthetic + real) verified on the drive, index complete. (FFmpeg reports
progress about once a second, hence ~1.0 s.) An earlier run of the same test with a 0.7 GB
unthrottled phase (2.2 s) gave the same picture (lag −0.015..0.036 s, max progress interval 0.97 s).

**Throughput / CPU** (`tests/tools/archive_bench.py`, formerly `python -m sentinel.archive bench`; real worker code path, to a folder on the
internal NVMe SSD; source files freshly written, so likely served from the OS cache; read-back uncached):

| Run | data | end-to-end | copy | verify | CPU | CPU per GB |
|---|---|---|---|---|---|---|
| unthrottled | 16 × 256 MB | 328.7 MB/s | 499.3 MB/s | 1016 MB/s | 66.6 % of one core | 2.03 s |
| default 40 MB/s | 8 × 256 MB | 26.4 MB/s | 39.7 MB/s | 79.1 MB/s | 5.6 % of one core | 2.14 s |

Expected margin vs a 4–12 Mbit/s camera (0.5–1.5 MB/s): at the default throttle 26.4 MB/s end to end
= **17.6× (12 Mbit/s) to 52.7× (4 Mbit/s)**; 24 h of 12 Mbit/s footage (≈130 GB) drains in ≈1.4 h;
steady state costs ≈0.3 % of one core. A USB 3 3.5" disk typically sustains 100–200 MB/s sequential, so
the throttle, not the disk, should be the limit; over USB 2 (~30 MB/s) expect roughly 15 MB/s end to end
(≈10×). **A real USB platter drive was NOT tested; these expectations are not measurements.**

### 4a. Full integration suite
* `… -m pytest tests/integration -q -p no:cacheprovider` (all files, one run) → **46 passed, 2 failed**
  (556 s): `test_recorder_faults.py::test_short_freeze_is_recorded_as_internal_gap` and
  `::test_corrupted_stream_data_does_not_stop_recording` (timing-sensitive recorder fault tests; the
  archive is disabled in them — `[archive]` defaults to off).
* Rerun `test_recorder_faults.py` alone → **10 passed, 1 failed** (freeze test); the freeze test alone →
  **1 passed**.
* **Same file on the unmodified base `req/review-drive-export`** (temporary worktree, same machine) →
  **10 passed, 1 failed** (the same freeze test). So the failure is pre-existing flakiness (also noted
  in the export branch's notes), not caused by this branch.
* Final rerun of `test_archive_drive.py` after the last code change → **3 passed** (133 s); metrics
  consistent with §4 (lag −0.031..0.003 s, max progress interval 1.024 s while archiving).

## 5. NOT executed / not verified
* **No real USB 3.5" platter drive, no real unplug, no real disk-full, no exFAT/NTFS-on-USB volume.**
  Drives were temporary folders on the internal NVMe SSD; unplug/full/EIO/corruption were injected.
  Platter seek behaviour (index rewrite + journal fsync interleaved with large writes), spin-up delays,
  USB bridge caches and drive sleep were not exercised.
* **Software eject not implemented here** (by design: `sentinel.drives` owns it). Only the
  `ManualRemovalFallback` and a fake ejector were run.
* `ConfiguredPathLocator` + Windows volume identity was exercised against a temp folder with a
  `SENTINEL_DRIVE.json`; detection of a *different* disk appearing at the same drive letter was only
  tested with fake identities.
* Linux: `ioprio_set`/`nice`, O_DIRECT read-back, hard-link no-replace rename, the systemd unit —
  NOT EXECUTED. Windows background mode was applied (return value checked; the status shows
  `windows-process-background-mode`), but its effect was not isolated from the throttle.
* The cache-bypass of read-back cannot be proven from user space (see export notes); the drive's own
  cache is not bypassed.
* No GUI button: "Swap Archive Drive" is the `swap` CLI / control file; a GUI branch must call it.
* Throughput was measured with warm source files (96 GB RAM); a cold backlog read from the spool SSD
  was not measured separately.

## 6. Risks, limitations, open decisions for the owner
1. **Resume policy (owner decision).** Default `this_drive` (as specified) means a fresh drive first
   receives the *whole* history still on the internal disk, oldest first, while new footage waits —
   with weeks of history this can take many hours and trigger A-004. If drives are meant as
   successive volumes (swap when full / weekly), `any_drive` is the natural choice. Recommend deciding
   with S6 (swap interval).
2. Once a file has been verified on a drive, the ledger keeps counting it even if the drive is later
   damaged or files are deleted elsewhere; (QA fix: missing/damaged copies are now marked LOST on attach,
   re-queued and alerted — see §8) — originally: on re-attach missing files are detected (A-006) but not
   re-copied automatically (needs support). Retention (local deletion) must not rely on a single
   archive copy — it is deliberately not implemented (E6).
3. (Fixed after QA, §8: A-006 now persists until an administrator acknowledges it.) A-005 clears when
   the unusable drive is removed.
4. Index cadence: up to 1 h of copies are documented only in the journal until the next rewrite/swap.
5. Archive and review drives are different drives; the archive worker refuses the recording,
   ledger, log and system volumes, not a review drive inserted at the archive location (require the marker, and in
   future a role in `SENTINEL_DRIVE.json`, to prevent mix-ups).
6. Merge risks: `config.py` (new section), `db.py` (new DDL block + WAL retry), `alerts.py` (A-codes,
   no collision with R/S/V/T/C/D/X/Z/E/M), `service.py` (status hook), `fileio.py` (optional parameter).
   Depends on `req/review-drive-export` (target, fileio, drives table) — must merge after it.
7. Default throttle 40 MB/s is a judgement: unthrottled archiving did not disturb the simulated
   recording on this host, but a slower spool disk in the appliance might differ. Tune after
   hardware measurement.

## 7. Recommendation
**Merge after** `req/review-drive-export`, once the owner picks the resume policy (§6.1), and with a
hardware test on the real dock + 3.5" drive (sustained throughput, unplug mid-copy, full drive, swap)
before operational use. The logic is covered end to end with real recordings; the hardware-facing
parts are not.

## 8. Independent QA review findings (review of `7f003e4`) — status

| # | Finding | Status | Fix / regression test (`tests/unit/test_archive_units.py` unless noted) |
|---|---|---|---|
| 1 HIGH | Verified copy could be lost: Windows directory not flushed after the no-replace rename; on attach all `*.partial` were deleted **before** checking claimed-but-missing files | **Fixed** | (a) `platform.windows.flush_directory`: CreateFileW(dir, GENERIC_WRITE, FILE_FLAG_BACKUP_SEMANTICS) + FlushFileBuffers — works without admin on NTFS here; used by `TargetIO.fsync_dir` (shared with export) and best-effort by the recorder platform; if refused, `ArchiveIO.confirm_in_place` requires the final name (and no `.partial`) in a fresh listing before the claim. (b) attach reconciles FIRST: a claimed-but-missing file whose `.partial` re-verifies against the sealed hash is restored, else the `.partial` is deleted afterwards. (c) `archive_copies.state` VERIFIED/LOST (row kept, `lost_utc`, `lost_reason`), LOST re-queued, counted in backlog, excluded from the index, persistent A-006. Tests: `test_rename_rolled_back_by_unplug_is_restored_not_deleted`, `test_missing_copy_is_marked_lost_requeued_and_counted`, `test_lost_copy_counts_in_backlog_until_recopied`, `test_directory_flush_refused_falls_back_to_fresh_listing`, `test_directory_flush_really_runs_on_windows` |
| 2 HIGH | Exception inside the error handler killed the worker; A-004 depended on the archive process | **Fixed** | `_report_error` fully guarded (each part in try/except, minimal status fallback); `RecorderArchiveView` (in the recorder) computes the backlog and open problems from the ledger itself, so A-004/A-006 fire with the archive dead; A-007 WARNING → CRITICAL after `not_running_critical_after_s` (1800 s). Hosting: `sentinel.archive.hosting` + `python -m sentinel.archive service-plan` generate the `SentinelArchive` Windows service commands (sc.exe create/failure/failureflag/sidtype/privs + icacls) consistent with `design/windows-service` — **NOT EXECUTED**; the actual service host (SCM control handler) is that branch's ctypes host, wired after merge. Tests: `test_worker_survives_errors_inside_its_error_handler`, `test_recorder_view_computes_backlog_itself_when_archive_is_dead`, `test_recorder_view_reports_stale_archive_status`, `test_windows_service_plan_commands` |
| 3 MED-HIGH | One fixed path; marker role unchecked | **Fixed** | `VolumeScanLocator`: every volume (Windows `FindFirstVolumeW`, GUID paths kept for I/O; Linux mountinfo, NOT EXECUTED) + optional `drive_path`; only `SENTINEL_DRIVE.json` with `drive_uuid` and `"role": "archive"`; marker present-but-unreadable / other role → A-005; review layout or `export_batches` for the drive → refused. `python -m sentinel.archive designate` (admin, audit event) adds the role to a prepared marker. Sticky selection; the swapped drive is never chosen; a new drive inserted before the old one is removed is used. Tests: `test_unprepared_or_non_archive_drive_is_never_written`, `test_designate_adds_archive_role_and_refuses_review_drives`, `test_drive_found_by_marker_not_by_letter_new_drive_before_old_removed`, `test_live_volume_enumeration_lists_the_volume_of_this_folder` (read-only enumeration) |
| 4 MED | INDEX rebuilt from this ledger only | **Fixed** | Per-camera `Sentinel/<camera>/INDEX/`; `carried_forward[]` keeps entries of an earlier index/journal unknown to this ledger while the file is present with its size; `ledger_instance` UUID in every index; journal has `camera_id`; README wording updated. Test: `test_index_carries_forward_entries_unknown_to_this_ledger` |
| 5 MED | Buffered read-back recorded as verified | **Fixed** | `record_verified` raises `UnverifiableCopy` for `buffered-cache-not-bypassed`; worker records an `unverifiable` problem (A-006) and skips. Test: `test_buffered_read_back_is_never_recorded_as_verified` |
| 6 MED | Wording invited unsafe unplugging | **Fixed** | FULL / A-002 / REMOVE_MANUALLY / COPYING / SWAP_PENDING lead with "Do not unplug … yet" and the action; only SAFE_TO_REMOVE says it is safe. Tests: `test_alert_rules_and_catalog`, `test_swap_with_manual_removal_fallback` |
| 7 MED | A-006 cleared on removal | **Fixed** | `archive_problems` table; A-006 stays (worker and recorder status, across restarts) until `python -m sentinel.archive acknowledge --admin-id` (audit event `archive_problems_acknowledged`). Test: `test_verify_alert_persists_after_removal_until_acknowledged` |
| 8 LOW-MED | Priority inversion on ledger lock; WAL not asserted | **Fixed** | `priority.normal_priority()` ends background mode (PROCESS/THREAD_MODE_BACKGROUND_END) around every archive ledger write; `retry_locked` on all calls; `Ledger` checks the `journal_mode` result is `wal` (raises otherwise). Tests: `test_ledger_writes_leave_background_mode`, `test_ledger_is_in_wal_mode` |
| 9 LOW | journal/claim order; exFAT replace; `.unverified-*`; swapped drive with unreadable marker; bench in package | **Fixed** (exFAT: documented) | Journal line written and flushed **before** the ledger claim; index replace is write-then-verify (final file read back) and the non-atomicity of `os.replace` on exFAT/FAT is documented in `ArchiveIO.replace_file`; set-aside files recorded (`archive_problems.kind=set_aside`) and listed in `set_aside_files[]`; `_swapped_drive` is kept while any drive is present-but-unusable and cleared only after two empty scans; bench + synthetic segments moved to `tests/tools/archive_bench.py`. Tests: `test_journal_written_before_the_claim`, `test_set_aside_files_are_listed_in_the_index`, swap tests |

Remaining / not verified after the fixes:
* The directory flush and volume-GUID handling were exercised only on this host's internal NTFS
  volume; behaviour on exFAT/NTFS over USB, and whether a USB bridge honours the flush, is unknown.
* Volume scanning reads `SENTINEL_DRIVE.json` at every volume root each poll (5 s); a sleeping
  platter drive may be woken by this (not measured). Tests never scan real volumes (`scan_volumes =
  false`); only the read-only enumeration was run.
* The Windows service for the archive is a generated plan only (NOT EXECUTED) and needs the
  `design/windows-service` host; drive preparation should write `role` itself (today: `designate`).
* Reconcile checks size, not hash, of present files on every attach (a full re-hash of a 4 TB drive
  would take hours); bit rot inside a present file is not detected at attach.

Tests after the QA fixes (this host): `tests/unit` → **138 passed** (90 export base + 48 archive, of
which 18 are new regression tests for the findings); `tests/integration/test_archive_drive.py` → **3
passed** (107 s; while archiving: lag −0.019..0.016 s, max progress interval 1.016 s, no gap, one run);
`tests/integration/test_review_export.py` → **26 passed** (83 s).

## Two drives, one-hour files and playlists (owner request 2026-11-11)

The owner found hundreds of 5-minute files per day on the archive drive hard to handle, and asked
whether Sentinel should instead record straight onto a drive in the two-bay dock and pause while drives
are changed. Decision: keep recording on the laptop's own disk and copying verified files to the drive.
Recording straight to the dock would turn every USB or dock reset into a gap or a damaged file, would make
every drive change a gap, and would leave a single copy on the least reliable part; it would not reduce
the number of files either. Instead:

* **One file per clock hour** (`[recording] segment_seconds` default 3600, aligned to the clock; the
  window's Settings › General offers 15 / 30 / 60 minutes). 24 files a day instead of 288. A file reaches
  the archive drive when it is finished, so up to an hour later than before; it is on the laptop's disk
  meanwhile. The self-check measures "recordings being saved" from the later of the last saved file and the
  start of the current run (the first file of a run is open for up to an hour).
  The worker refreshes its status heartbeat every 10 s while it copies or reads back one file
  (0.3.6); before, a one-hour file took longer than the 60 s after which the window reports
  "Archive copying is not running" (A-007; field report 2026-11-11).
* **Fingerprints/** holds the per-frame sidecars, so a day folder shows only video.
* **Playlists/** holds `<local date>.m3u` (display time zone), ASCII, CRLF, paths relative to the playlist
  with `/`. Built after every index write from the verified copies of this ledger and the carried-forward
  entries; quarantined files and sidecars are left out. Only changed playlists are rewritten; a failure is
  logged and never stops archiving.
* **Rollover:** with two archive drives inserted, the drive with the lowest key is used first. When it is
  full (attach probe, space check before a copy, or ENOSPC), its index is written and read back, the
  recording-log fingerprint is appended, it is flushed, and copying moves on to the other drive without the
  "removed without preparing" warning (event `archive_drive_rollover`). A full drive is not chosen again
  while another has room; it is looked at again after 10 minutes or once it has been taken out. With every
  drive full the status stays FULL (A-002).
* **Swap with two drives:** while a full drive waits in the dock, Swap prepares that one (flush, recorded
  as `archive_swap_ready` with `full: true`) and copying continues on the other. The status file gains
  `drives[]` (label, `use` = in_use | full | standby | take_out, free bytes) and `removal`; the window's
  Drives page lists every drive. Because Windows' "Safely Remove Hardware" ejects the whole dock (both
  bays share one USB bridge), the message for a swapped drive while another archive drive is inserted says
  to take out only that drive and not to use Safely Remove. Sentinel has written, read back and flushed
  everything on it by then, and Windows uses "quick removal" (no write cache) for USB disks by default.
  **Field result on the Sabrent EC-HD2B (2026-11-11, 0.3.7, docs/09 step 5.5a): taking one disk out
  drops BOTH bays.** Windows went on listing the removed disk for about a minute, then listed neither disk;
  the disk left in the dock came back only when a disk was inserted (the shared USB-SATA bridge resets). No
  recording is at risk (originals stay on the laptop until a copy is verified, and the swapped drive was
  finished and flushed), but the drive left in the dock can be cut off in the middle of a write, the
  operator sees a false "removed without preparing" (A-003) for it, its presence session is closed as
  "removed" while it is still in the dock (the retention rule reads that as "has left the machine"), and
  copying stops until a disk is inserted.
* **Operating decision (owner, 2026-11-11): one archive drive at a time in this dock.** Swap with a single
  drive (flush, Windows' Safely Remove Hardware, take it out, insert the next one; the whole-dock eject
  does no harm with one disk in it). The spare drive is kept out of the dock. The two-drive code stays (it is
  inactive with one drive inserted) for docks with a separate USB bridge per bay, or two single-bay
  enclosures; it must not be used with the EC-HD2B. A considered alternative, not built: on a swap with
  two drives, finish the current file, flush and pause both, expect the dock to drop out (no A-003, the
  remaining drive's presence session kept open), and resume once the drives are back.
* **Recommendation (2026-11-11): separate external USB drives instead of a multi-bay dock.** One USB-SATA
  bridge per drive: removal affects only that drive and is reported to Windows at once, Safely Remove
  ejects only that drive, and most such drives report their real serial (stronger identification before
  erasing, no lookalike refusals). External SSDs for a laptop that is moved; 2.5" portable hard drives if
  cost per TB matters; not USB flash sticks. Sentinel needs no change (drives are found by their marker).
  The two-drive mode should work with two such drives on separate USB ports, but must be bench-tested
  first (docs/09 U.1-U.4). Next trial: two 2 TB external SSDs the owner already has.
* **Two Samsung T7 drives on separate USB ports; the screen says what a second drive does (end-user
  request 2026-11-17).** The end user asked for copying to move to a second drive when the first is full:
  that is the rollover above, but nothing on the screen said so. The Drives page now adds one sentence under
  the archive status ("A second archive drive can stay plugged in: when SSD_1 is full, copying moves to the
  other drive by itself"; with two inserted, "When SSD_1 is full, copying moves to SSD_2 by itself…"), a
  standby drive is listed as "Standing by" (was "Next"), and the Status page shows "second drive standing
  by". After the rollover, Swap and safely remove now ends with the page's own Safely remove for the full
  drive (button and, for an administrator, automatically), as with one drive; before, the button was
  withheld and the message warned about a two-bay dock. In a dock whose bays share one USB device that
  removal refuses (`shared_device`) and says to take out only that drive. Not changed: a drive taken out
  with Swap is still not written again until Return to service or Cancel swap. Tests: `test_archive_two_drives`
  (hint, message), `test_gui_app` (button with two drives), `test_drives_review_1112_medium` (shared dock).
  **Not run on the real T7 drives** (docs/09 U.4 still applies). Version 0.3.17.

## The way in for people: playlists at the top of the drive (owner request 2026-11-18, 0.3.22)

The owner looked at an archive drive and found "the individual segments and the playlist just there": the
playlists were in `Sentinel\<camera>\Playlists\`, three folders down and beside the day folders, so whoever
opens the drive ends up in a day folder opening hour files one by one. The agent who uses the system will be
on leave; whoever takes over must find the way without being told.

What the top of an archive drive looks like now (and the office's copy of it, which is the same):

    1 - Watch the recordings\          <- the one folder for people
        2026-11-18 Wednesday - CAM01.m3u      one per local day: double-click, the day plays in order
        2026-11-19 Thursday - CAM01.m3u
        How to watch.txt
    Sentinel\                          <- the recorder's own files (originals, fingerprints, index); unchanged
    SENTINEL_DRIVE.json
    START HERE.txt                     <- six lines: open the folder above, double-click a day, leave "Sentinel" alone

* The "1" makes the folder sort before `Sentinel` in Explorer. The names avoid `README_FIRST.txt` and
  `Recordings`, by which a review drive is recognised (and an archive drive carrying them refused).
* Playlist names carry the **weekday** and the camera: people ask for "last Thursday", and one folder serves
  every camera on the drive.
* **Where the originals are does not change**, so nothing recorded in the recording log or the index moves,
  and the office check (docs/10 step 5) is the same. The playlists point at them with relative paths
  (`../Sentinel/CAM01/2026-11-18/...ts`), so they work from the office's copy as long as the whole drive
  was copied into one folder, which docs/10 already asks for.
* The folder and the two notes are written with the first index, also on an empty drive. The notes are plain
  ASCII with Windows line ends, hold no dates or names, and are rewritten only if their text differs.
* A drive written by 0.3.21 or earlier: the next index write (attach, hourly, swap) writes the new playlists
  and **removes the old `.m3u` files** from `Sentinel\<camera>\Playlists\` (and the folder, if empty). Two sets
  would send people back to the folder beside the day folders. Only `.m3u` files in that one folder are
  deleted; playlists are not evidence and are not in the checksum list.
* Return to service deletes this camera's playlists at the top of the drive with the recordings they point
  at; the folder and the notes stay.
* `Sentinel\README_ARCHIVE.txt` names the new folder on drives set up from now on (it is written once; on an
  older drive it still describes the old place, and `START HERE.txt` is what people see first).

Not done: the day folders are not hidden or renamed. Hiding them would make Explorer's "select everything,
copy" at the office skip the originals; renaming `Sentinel` would change every recorded path.

Tests: `tests/unit/test_archive_two_drives.py` (names and relative paths; the names are not a review drive's;
the worker writes the folder, the notes and the playlists and rewrites none that is unchanged; playlists left
by an earlier version are replaced and nothing else in that folder is touched), `test_archive_return.py` (no
day file points at nothing after a return; the notes stay). **Not tried:** on a real drive in Explorer, or
opening a playlist in VLC or Windows Media Player from the new folder (docs/09 step 5.6).

## The date and time while a day is played (field request 2026-12-02, 0.3.30, off unless switched on)

The agents asked for a clear date and time on the screen while they watch recordings, to compare what they
see with other records. The camera's picture carries none that can be relied on at a glance.

**Owner decision, 2026-12-02.** Sentinel was built to record what the camera sends and nothing else. A date
and time that Sentinel supplies, even only for viewing, is something Sentinel adds, and it invites questions
about the recorder that the camera's own picture does not. So: it is built, it is an option
(`[archive] day_clock`, Settings › Storage), it is **off** until the field office has decided, and the hashed
recordings are never changed. An earlier attempt on the same day (a second, smaller copy of each recording
with the time drawn into the picture) was removed again: it made new video files that could be mistaken for
the recordings.

### What it is

With the option on, the day files in `1 - Watch the recordings` are written so that **the player** shows the
date and time, to the second, as a caption at the bottom of the picture: `2026-12-02  14:03:27 EST`. Nothing
is drawn into any video and no video is copied. The recordings on the drive are the same bytes with the same
hashes as without the option; the V key in VLC hides the caption and shows it again.

    1 - Watch the recordings\
        2026-12-02 Wednesday - CAM01.m3u                       the day, as before
        Date and time (used by the day files)\CAM01\2026-12-02\
            130000Z_140000Z_ff5104be.m3u8                      per unbroken stretch of recordings: three lists
            130000Z_140000Z_ff5104be.video.m3u8                  the recordings, as byte ranges of about 10 s
            130000Z_140000Z_ff5104be.times.m3u8                  their caption files
            times\
                130000Z_140000Z_ff5104be.vtt                   per recording: one caption for every second
                130000Z_140000Z_ff5104be.clock.json            per recording: where its key pictures are
        How to watch.txt                                       says what the date and time are, and are not
    Sentinel\                                                  unchanged

For a one-hour recording of 1.8 GB the files are about 210 KB together. They are text. They are in no index,
no checksum list and no table of the recording log; the office check (docs/10 step 5) looks only at `*.ts`
and `*.framehash.txt` and does not see them. The recording log gets one line per drive and start
(`day_clock_written`) saying that this computer wrote day files that show the date and time.

**Where the time comes from.** The captions are the start and end times of each recording in the recording
log, spread evenly over the recording's pictures, shown in the display time zone with its abbreviation (so
the hour that comes twice in autumn reads `01:30:00 EDT` and then `01:30:00 EST`). They are exactly as right
as those times are, which is the computer's clock (docs/11, G1). Each caption file is tied to its recording's
own time stamps (`X-TIMESTAMP-MAP`), so a pause in the camera's stream inside a recording does not shift what
follows it. The captions end in `(approximate)` when the recording log marks the recording's times as
uncertain (the computer's clock was changed during the run), when the recording's length and its times differ
by more than 2 %, or when its end is not after its start.

### How it works, and why in this form

All measured on 2026-12-02 with VLC 3.0.23 on Windows 11, test recordings made with FFmpeg's segment muxer the
way the recorder cuts its files (stream copy, MPEG-TS, time stamps running on through a run).

* A caption file beside a recording does not work: with any subtitle file loaded, VLC does not play these
  MPEG-TS recordings at all, and the option that would make it (`demux=avformat`) is refused in a playlist as
  unsafe.
* A caption track of an **HLS list** over the unchanged `.ts` files does work. VLC does not switch such a
  track on by itself, whatever the list says; the day file does it with `#EXTVLCOPT:sub-track=0` on the line
  before the stretch. So the viewer double-clicks a day as before and chooses nothing.
* The caption files are one folder below the lists. A `.vtt` of the same name beside the list is picked up by
  VLC by itself as one more caption track, ahead of the real one, with no tie to the recording's time stamps.
  It shows nothing, and it is the track `sub-track=0` then switches on. (Found when the first day file the
  worker wrote played without a caption.)
* A whole one-hour recording as one HLS piece does not work: VLC loaded the piece into memory (1.9 GB) and
  every jump landed on the start of the hour. Listed as byte ranges of about ten seconds, each beginning at
  the programme table before a key picture, VLC used about 165 MB and jumps landed on the right second. That
  is why each recording is read once more (FFprobe, packet list only, at low priority) after it is copied and
  checked: to find its key pictures. Two one-hour recordings took 13 s together, copy and check included.
* A restart of the recorder inside one list stopped VLC (`#EXT-X-DISCONTINUITY`), so each unbroken stretch of
  recordings is its own line of the day file, titled with its start and end. Recordings follow on when they
  are consecutive files of one run and their time stamps carry on within a second.
* MPEG-TS time stamps start again every 26.5 hours of recording. VLC follows that inside a recording and
  from one recording to the next; FFprobe reports the file that holds the point with a negative start, which
  the caption file's tie allows for.

The worker prepares recordings only when nothing waits to be copied, newest first, from the file on this
computer or, where that is gone, from the checked copy on the drive. A stop or a swap ends the read at once.
With less than 50 MB free beyond the reserve nothing is written. A recording that cannot be prepared is
logged once per drive and start (`day_clock_failed`, a warning, no alarm) and plays as it always did, without
the caption. Return to service removes the files with the recordings they belong to. Switched off again, the
day files are written plain at the next index; the small files stay on the drive, unused, until it is
returned to service. As before, a day file lists a new recording from the next index on (hourly and at a
swap).

### What it is not

* Not part of the recording, and not evidence. `How to watch.txt` on the drive says so, and says where the
  times come from.
* Not a statement by the camera. It is Sentinel's recording log, shown by the player.
* Only in VLC. Without VLC the recordings are opened from the `Sentinel` folder as before, and whether another
  player plays these day files at all was not tried. If the office uses another player, leave the option off.
* Not validated. It was looked at in one version of one player with test recordings.

Looked at on the screen, in day files the archive worker itself wrote: two one-hour recordings as one line,
jumps to 55 min, 1 h 30 min (the second recording) and back to 20 min, each showing the second that the test
picture's own running timer showed; three recordings across the 26.5-hour point; a second run as a second
line.

Tests: `tests/unit/test_day_clock.py` (the caption text and its spread over a recording, the tie to the time
stamps, the pieces, what is kept per recording and that damaged files of it are not used, which recordings
form a stretch, the lists and the day files, that no caption file lies beside a list, the worker: off by
default, after every copy and newest first, failure once and no alarm, swap and stop, nearly full drive,
switched on later, power cut, return to service), `tests/integration/test_day_clock_ffprobe.py` (real
recordings read with FFprobe; every piece cut out by its byte range starts with a key picture at the time the
list says), `tests/unit/test_gui_app.py` (the setting is off until ticked).

**Not tried:** a recording from the real camera; H.265; a VLC other than 3.0.23; the USB archive drives; a
whole real day; VLC on the office's computers. Before the option is switched on at the site: docs/09 step 5.7.

Full suite on 0.3.30 (2026-12-02, this PC): 1824 passed, 2 skipped, 1 failed, with the timing test
`test_absorbed_freeze_is_still_a_gap_under_drift` left out as before. The one failure is
`test_continuous_recording_segments_are_contiguous_hashed_sealed`, a test of the recorder (which 0.3.30 does
not touch) that wants no warning at all and got `time_correction_limited` (docs/03, "Pictures lost to damaged
camera data": this PC does that on some evenings whatever the version). Run in turn straight afterwards it
failed 6 times of 6 on 0.3.30 and 5 times of 6 on the unchanged commit before (a8d64f4). A first full run had
also failed `test_service_host_preshutdown_stops_recorder_gracefully` (a locked status file; it passed in the
second run) and the user guide's page count: the PDF made on its own was drawn for this PC's screen and came
out a page longer than the same text drawn inside the test run. `packaging/userguide.py` now draws without a
screen in both cases.

## Hardening 2026-12-11 (open archive findings of the 2026-12-10 review)

Tests: `tests/unit/test_hardening_2026_12_11_archive.py`. Each test was run on the unchanged code first and
failed there, except the read-back test below, which was added because no test covered every kind of claim.

### Drives in the dock and the retention rule

**Found.** Retention relies only on copies on drives that have left the computer: the drive's presence session
must be closed. The copier closed the session of a standby or full drive in the dock as soon as ONE scan did
not see it (a volume briefly not ready). The next scan often came only after the next file was copied and
checked, minutes later, so retention (every 60 s) could delete recordings whose only copy was on that drive,
still in the dock. Debouncing existed for the drive in use and the drive waiting to be taken out only.

**Now.**
* The copier closes the presence session of any drive only when it was missing from `SESSION_GONE_SCANS` (3)
  scans in a row, and the first of them is at least `SESSION_GONE_S` (300 s) ago. A scan that cannot prove
  absence (the volume list or a Sentinel drive unreadable) is not counted. A drive seen again keeps its session.
* Before relying on any drive, each retention pass looks for the archive drives itself, the way the copier
  does (marker on every volume). A drive found connected is not relied on, whatever its sessions say. When
  that look cannot tell (volume list unreadable, a Sentinel drive whose marker cannot be read), nothing that
  depends on a drive is removed in that pass. Copies recorded as moved to the office (TRANSFERRED) still count.
* Drives taken out with Swap (on the awaiting-return list) are recorded as `swapped`, also when their session
  closes minutes after the swap.

**Trade-off.** A drive really taken out counts as gone about 5 minutes later instead of at the next scan;
retention starts later by that much, which does not matter at a level of 150 GB free. A drive that stays in
the dock but cannot be seen by any scan for 5 minutes or more (a failed or unpowered drive) still counts as
gone, as it must: Sentinel cannot tell it from a drive taken out. Retention's own look makes the rule fail
safe if the copier stops while a session is closed wrongly. While a Sentinel drive is connected whose marker
cannot be read, retention removes nothing that needs a drive; L-002 then shows if space runs out.

### Three ways a genuine drive failed the office check

1. **Files of an earlier recording log after Return to service.** A drive holding copies verified by an
   earlier log (a reinstalled laptop) lists them in its index as `carried_forward`, and the office copies and
   checks them with the rest. Return deleted only this log's files and the index, so from then on nothing
   listed the earlier files: every later office check said NOT LISTED. Now Return deletes them too, on the
   word of the index this ledger wrote: the index on the drive must have the SHA-256 recorded for the drive's
   last index generation. The return event (`archive_drive_returned`, written before anything is deleted)
   lists them: path, SHA-256, size, the log that verified them. An interrupted return finishes them, and files
   a return could not delete are deleted later, as for this log's files. An index changed since Sentinel wrote
   it is not believed: nothing of the earlier log is deleted, and a warning event
   `archive_return_index_changed` is written. Only paths of this camera's recordings and per-frame lists under
   `Sentinel/` are ever deleted this way.
2. **Safely remove while copying is stopped.** With one-hour files the index lags the drive by up to an hour
   of copies (the journal lists them, the office check reads only SHA256SUMS.txt). Drives › Safely remove of an
   archive drive while copying is stopped recorded the drive as taken out for the office but left that index.
   Now `drives eject` first brings the index up to date exactly as the copier does when a drive is attached
   (reconcile, index written and read back), in its own process and only while holding the copier's lock
   (`archive.lock`): if the copier runs after all, nothing is written. Nothing is copied, and the copier's
   status file is not touched (event `archive_index_for_removal`). If it cannot be done, the drive is still
   taken out as before, and the output says to plug it in again with copying running and take it out with
   Swap before the office copies it. The copier also writes the index when it stops normally (reason `stop`).
3. **A journal line torn by an unplug.** The next line was appended onto the torn one and both were skipped
   by the reader, so a copy could be missing from index ∪ journal (and, read by a reinstalled laptop, from its
   carried-forward list). `ArchiveIO.append_line` now starts a new line when the file does not end with one,
   and `index.parse_journal` reads a line glued onto a torn one (drives written before) from its end.

A drive changed after its swap still fails the office check: a changed file is a PROBLEM, an extra file NOT
LISTED (asserted in the tests above).

### Smaller

* **The drive waiting to be taken out** was forgotten after two scans in which the volume list could not be
  read. Return to service relies on it to refuse a drive prepared for removal but never taken out. It is now
  kept as long as the drive in use would be (`UNCERTAIN_MISSES` scans) while the list cannot be read.
* **Every verified claim is backed by a read-back.** Checked in the code: new copies, a file already at the
  place of a copy (re-hashed; a different one is set aside, never claimed), a copy restored from its
  `.partial`, and the index files (read back before and after the replace). New test
  `test_every_copy_recorded_as_verified_was_read_back_from_the_drive_after_it_was_written`: every VERIFIED row
  has a complete read-back of that file on the drive after its last write.

### Not done

* Two-drive Swap still does not rewrite the full drive's index (`_swap_idle`); if the roll-over index write
  failed, the office check fails (safe). Listed as low on 2026-11-12.
* Linux read-back after `posix_fadvise` (`M_POSIX_FADVISE`) is still accepted when O_DIRECT is refused; not
  executed here.
* No real USB drive, no real "not ready" volume: drives are temporary folders and scans are simulated.

## How long the archive drive lasts (owner request 2026-12-12)

Settings › Storage, under "Archive drive", shows the drive in use, its free space and how long it lasts, for
example: "SSD_1: 400 GB free. At the rate recordings were added over the last day (13.3 GB a day), it is full in
about 30 days, around Sunday 14 February 2027."

* **The rate** is the bytes of recordings added per second of real time over the last day
  (`ArchiveLedger.fill_rate`), or since the first recording if that is more recent. Pauses by the schedule and
  motion standby therefore count, which `recording_rate` (bytes per second of footage, used by alert A-009) does
  not.
* **Under an hour of history,** the footage rate stands in, and the text says "if it records all the time". With
  no rate at all, the text says the estimate follows after an hour of recording.
* **Recordings not yet copied** take space first and are subtracted from the free space.
* **Where the numbers live:** the copier publishes them as `capacity` in its status (refreshed at most once a
  minute), and the recorder passes them to the window. The page refreshes every 30 seconds while it is shown.
* **It is an estimate,** and the page says so. It is not a reason to delay a swap: A-009 still warns when the drive
  holds less than `capacity_warning_days` of footage.
* **Native camera sound (0.3.34)** fills the drive too: `fill_rate` and the backlog (`Backlog.audio_bytes`) count
  the `.mka` files, as `recording_rate` already does for A-009.
