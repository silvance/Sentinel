# Upgrade test (hardening 2026-12-11)

Checks that an update leaves genuine evidence genuine: a recording log, archive drives and a set-aside log
written by an OLD version must verify INTACT under the NEW one, and the new version must record on in the
same folders. It does not run under pytest. It needs the old version's code, which you get with a git worktree.

1. `git worktree add --detach <old> <commit of the old version>`. The laptop's version 0.3.28 is ecc67cb.
2. From `<old>`:
   `PYTHONPATH="src;tests;tests/unit;tests/integration" <python> <repo>/tests/upgrade/phase1_old_version.py <site>`
   The old version records (simulated camera) and copies to drive A. It starts a new recording log with only
   drive B plugged in, as on the laptop on 2026-11-20, then records again and copies to drive B.
3. From this repository:
   `PYTHONPATH="src;tests;tests/unit;tests/integration" <python> tests/upgrade/phase2_new_version.py <site> .`
   This checks:
   * Sentinel's and the independent verifier's results on the old log, on both drives and on the set-aside log;
   * the new version's start-up self-test, and its alerts while it records on the same folders;
   * the log again after the new version has copied to drive B.
   It ends with `UPGRADE TEST: PASS` or `FAIL`.

Expected: drive A gives NOT CONFIRMED (exit 2) for the current log, because it holds only the earlier log's
copies. The set-aside earlier log verifies INTACT against drive A.
