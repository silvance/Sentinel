"""TC-HISTORY repro: a recording log rebuilt from its first entry, checked against the archive drive that holds the
true fingerprints (REVIEW-2026-12-10 row 1, critical; fixed in 0.3.32). Runs against WHATEVER version of Sentinel
is first on PYTHONPATH, so it can be run on old versions from their worktrees:

    git worktree add --detach <old> ecc67cb       # 0.3.28 (655107a for 0.3.31)
    cd <old>
    set PYTHONPATH=src;tests
    <python> <repo>/validation/tests/history/repro_rebuilt_log.py <out_dir>

Steps (the reviewer's experiment, through the version's own API):
 1. a log with five events; its head saved on a simulated archive drive (Sentinel/CAM01 chain_heads.log);
    one more event; head saved again. Verified against the drive: expected INTACT.
 2. the log is altered (an event edited, one deleted), the chain table and genesis emptied, the local fingerprint
    log deleted; the version's own Ledger opens it and starts a new chain; one head of the new chain is saved on
    the drive (as the archive copier does at the next attach/swap).
 3. verified again against the drive with the version's `ledger verify --anchors-from` logic.

Writes <out_dir>/rebuilt_log_result.json (version, exit status, the report text) and keeps the altered log and the
drive under <out_dir>/case so the examiner check and the independent verifier can be run on them.
Exit status of the verifier: 0 INTACT, 1 ALTERED, 2 NOT CONFIRMED.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path

from sentinel import __version__
from sentinel import ledgerchain as lc
from sentinel.archive import layout
from sentinel.db import Ledger


def _verify(db: Path, drive: Path):
    found, _ = lc.anchors_from(drive)
    try:
        return lc.verify_ledger(db, anchors=found, use_local_anchors=False, drives=[str(drive)], camera_id="CAM01")
    except TypeError:                     # older signatures
        return lc.verify_ledger(db, anchors=found, use_local_anchors=False)


def _exit(rep) -> int:
    """The version's own exit status; versions before 0.3.13 have no exit_status(): their main() returned
    1 if not rep.ok else (3 if rep.faults else 0) (ledgerchain.main at 7e7bf24)."""
    if hasattr(lc, "exit_status"):
        return lc.exit_status(rep)
    return 1 if not rep.ok else (3 if rep.faults else 0)


def main(out: Path) -> int:
    case = out / "case"
    if case.exists():
        shutil.rmtree(case)
    case.mkdir(parents=True)
    db, drive = case / "sentinel.db", case / "drive"
    heads = drive / layout.chain_heads_path("CAM01")
    led = Ledger(db)
    for i in range(5):
        led.add_event("info", "recorder", f"e{i}", "something happened")
    lc.append_anchor(heads, lc.current_chain_head(led), "archive_attach")
    led.add_event("info", "recorder", "e5", "something else happened")
    lc.append_anchor(heads, lc.current_chain_head(led), "archive_swap")
    led.close()
    before = _verify(db, drive)
    c = sqlite3.connect(db)
    c.execute("UPDATE events SET message='nothing happened' WHERE code='e2'")
    c.execute("DELETE FROM events WHERE code='e3'")
    c.execute("DELETE FROM ledger_chain")
    c.execute("DELETE FROM schema_meta WHERE key='chain_genesis_utc'")
    c.commit()
    c.close()
    for local in (case / lc.ANCHOR_LOG_NAME, case / "status.json"):
        local.unlink(missing_ok=True)
    led = Ledger(db)
    lc.append_anchor(heads, lc.current_chain_head(led), "archive_swap")
    led.close()
    with sqlite3.connect(db) as c2:
        c2.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    after = _verify(db, drive)
    res = {"version": __version__,
           "before_alteration": {"exit": _exit(before), "text": before.render_text()},
           "after_rebuild": {"exit": _exit(after), "text": after.render_text()},
           "defect_reproduced": _exit(after) == 0}
    (out / "rebuilt_log_result.json").write_text(json.dumps(res, indent=1), "utf-8")
    print(json.dumps({"version": __version__, "before": res["before_alteration"]["exit"],
                      "after_rebuild": res["after_rebuild"]["exit"], "defect_reproduced": res["defect_reproduced"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
