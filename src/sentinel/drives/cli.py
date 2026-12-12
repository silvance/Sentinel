"""Administrator command line for drives.

    python -m sentinel.drives list      [--config FILE] [--json]
    python -m sentinel.drives classify  --disk ID [--config FILE] [--json]
    python -m sentinel.drives prepare   --disk ID --config FILE [--who NAME] [--admin]
                                        [--yes --serial-tail XXXX] [--dry-run]
                                        [--fingerprint FP --expect-class CLASS]
    python -m sentinel.drives eject     --disk ID [--config FILE] [--fingerprint FP]
    python -m sentinel.drives snapshot  (raw read-only enumeration JSON, for support)
    python -m sentinel.drives rename    --drive E: --name SSD_1 --config FILE [--who NAME] [--expect-uuid UUID]
                                        (administrator)

``--disk`` is the Windows disk number or Linux kernel name shown by ``list``. It only *locates*
the disk: the confirmation is bound to the disk's identity, which is re-checked before erasing.

``prepare`` is the administrator name of the operator action "Erase and Set Up Drive". It requires
the installed recorder configuration (see ``installed.py``; otherwise refused with M-008) and never
erases a drive classified SENTINEL_EVIDENCE. It never runs without a confirmation. Interactively it asks the person to type ERASE
(BLANK / WRONG_FORMAT) or the last characters of the serial number (FOREIGN_DATA). When standard
input is not a terminal it refuses unless both ``--yes`` and ``--serial-tail`` are given, and the
serial tail is then checked for every drive class.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..alerts import Severity, make_alert
from .classify import Classification, classify_all
from .errors import DriveError, PrepareFailed, PrepareRefused
from . import installed as _installed
from .known import KnownDrives, load_known
from .model import HIDDEN_SERIAL_WORD, DiskInfo, DriveClass, confirm_text, human_size
from .policy import DrivePolicy
from .protected import ProtectedStorage, default_paths, resolve

EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_FAILED = 0, 1, 2, 3


class _Env:
    def __init__(self, args: argparse.Namespace) -> None:
        self.policy = DrivePolicy()
        self.cfg = None
        self.config_path: Path | None = None
        if args.config:
            from ..config import ConfigError, load_config

            self.config_path = Path(args.config)
            try:
                self.cfg = load_config(self.config_path)   # validates [drives] too (finding 1.5)
            except (OSError, ConfigError) as exc:
                raise SystemExit(f"configuration problem: {exc}") from None
            self.policy = self.cfg.drives
        st = self.cfg.storage if self.cfg else None
        self.protected: ProtectedStorage = resolve(default_paths(st.spool_dir if st else None,
                                                                 st.data_dir if st else None,
                                                                 st.log_dir if st else None))
        self.windows = sys.platform == "win32"

    def enumerate(self) -> list[DiskInfo]:
        if self.windows:
            from .windows_enum import enumerate_windows

            return enumerate_windows()
        from .linux_enum import enumerate_linux

        return enumerate_linux()

    def known(self) -> KnownDrives:
        """Drives the ledger knows (read-only). Without a config no ledger is known: listing still
        works, and erasing is refused anyway (prepare needs the installed configuration)."""
        if self.cfg is None:
            return KnownDrives()
        db = self.cfg.data_path / "sentinel.db"
        present, why = _installed.path_state(db)
        if present is None:   # review 2026-11-10: access denied is NOT "no ledger" (fail closed)
            # Review 2026-11-12: normal for the operator window (no administrator rights), not a fault.
            return KnownDrives(error=f"Sentinel's records ({db}) cannot be read by this account ({why}); checking "
                                     "and erasing drives need administrator rights (in the window: Unlock…; "
                                     "on the command line: run it as administrator)", needs_admin=True)
        if not present:
            return KnownDrives()
        from ..db import Ledger

        try:
            led = Ledger(db, readonly=True)
        except Exception as exc:  # noqa: BLE001 - unreadable ledger => fail closed
            return KnownDrives(error=str(exc))
        try:
            return load_known(led)
        finally:
            led.close()

    def classify(self) -> tuple[list[Classification], list[str]]:
        return classify_all(self.enumerate(), self.policy, self.protected, known=self.known())


def _print_table(classes: list[Classification]) -> None:
    print(f"{'Disk':<6}{'Class':<14}{'Size':>9}  {'Bus':<8}{'Model':<26}{'Serial':<24}")
    for c in classes:
        d = c.disk
        print(f"{d.disk_id:<6}{c.drive_class:<14}{human_size(d.size_bytes):>9}  {(d.bus_type or '?')[:7]:<8}"
              f"{(d.model or '?')[:25]:<26}{(d.serial or '-')[:23]:<24}")
        print(f"      {c.message}")
        if c.reasons:
            print(f"      reasons: {', '.join(c.reasons)}")


def _alert_line(code: str | None) -> str:
    return make_alert(code, Severity.WARNING).message if code else ""


def cmd_list(env: _Env, args: argparse.Namespace) -> int:
    classes, problems = env.classify()
    if args.json:
        print(json.dumps({"drives": [c.to_dict() for c in classes], "protection_problems": problems,
                          "policy": asdict(env.policy)}, indent=2))
    else:
        if problems:
            print("WARNING: erasing and setting up drives is blocked (fail closed):")
            for p in problems:
                print(f"  - {p}")
            print()
        _print_table(classes)
    return EXIT_OK


def _find(classes: list[Classification], disk_id: str) -> Classification:
    c = next((x for x in classes if x.disk.disk_id == disk_id), None)
    if c is None:
        raise SystemExit(f"no disk {disk_id!r}; run 'list' to see disk identifiers")
    return c


def cmd_classify(env: _Env, args: argparse.Namespace) -> int:
    classes, problems = env.classify()
    c = _find(classes, args.disk)
    if args.json:
        print(json.dumps({**c.to_dict(), "protection_problems": problems}, indent=2))
    else:
        _print_table([c])
        from .prepare import requirements

        req = requirements(c)
        print(f"      erase and set up allowed: {req['can_prepare']}  administrator needed: {req['needs_admin']}  "
              f"serial confirmation needed: {req['needs_serial']}")
        for p in problems:
            print(f"      blocked: {p}")
    return EXIT_OK


def _ask(prompt: str, reader: Callable[[str], str]) -> str:
    try:
        return reader(prompt).strip()
    except EOFError:
        return ""


def cmd_prepare(env: _Env, args: argparse.Namespace, *, reader: Callable[[str], str] = input,
                interactive: bool | None = None) -> int:
    from .prepare import Authorization, Confirmation, PrepareContext, build_plan, next_label, os_administrator_check

    if env.cfg is None:
        print("prepare needs --config (to know where recordings are kept and where to write the audit record).")
        return EXIT_USAGE
    if not env.policy.erase_enabled and not args.dry_run:
        from .classify import ERASE_DISABLED_MESSAGE

        print(f"{_alert_line('M-010')}\n{ERASE_DISABLED_MESSAGE} Nothing was erased.")
        print("(Administrators: see docs/branches/design-drive-prepare.md section 9 before setting "
              "[drives] erase_enabled = true.)")
        return EXIT_REFUSED
    not_installed = _installed.installed_config_problems(env.config_path, env.cfg)
    if not_installed and not args.dry_run:
        print(_alert_line("M-008"))
        print("Erasing drives is refused because the recording storage cannot be confirmed (fail closed):")
        for p in not_installed:
            print(f"  - {p}")
        return EXIT_REFUSED
    interactive = sys.stdin.isatty() if interactive is None else interactive
    classes, problems = env.classify()
    c = _find(classes, args.disk)
    _print_table([c])
    if not c.can_prepare:
        print(f"\nThis drive cannot be erased and set up ({c.refusal}). Nothing was erased.")
        for p in problems:
            print(f"  blocked: {p}")
        return EXIT_REFUSED
    # Review 2026-11-12: bind the erase to the drive the person was shown (the window's list may be minutes old;
    # another drive can get the same disk number), not to this new listing.
    seen_fp = (getattr(args, "fingerprint", None) or "").strip()
    seen_class = (getattr(args, "expect_class", None) or "").strip().upper()
    if (seen_fp and seen_fp != c.disk.identity.fingerprint()) or (seen_class and seen_class != str(c.drive_class)):
        print(f"\n{_alert_line('M-006')}\nDisk {args.disk} is not the drive that was shown when you confirmed: it "
              f"was replaced or has changed (now: {c.message}). Nothing was erased. Select the drive again, check "
              "the drive and try again.")
        return EXIT_REFUSED

    from ..db import Ledger

    ledger = Ledger(env.cfg.data_path / "sentinel.db")
    try:
        if env.windows:
            from .prepare import WindowsUacRunner

            runner: Any = WindowsUacRunner()
        else:
            from .prepare import LinuxPkexecRunner, udisks_mount

            runner = LinuxPkexecRunner()
        ctx = PrepareContext(policy=env.policy, protected=env.protected, enumerate=env.enumerate, runner=runner,
                             audit=ledger, work_dir=env.cfg.data_path / "prepare")
        if not env.windows:
            ctx.mount_volume = udisks_mount
        if args.dry_run:
            label = next_label(env.policy, ledger, [x.disk for x in classes])
            plan = build_plan(ctx, c.disk, label, "00000000-0000-4000-8000-000000000000")
            print("\nDRY RUN - nothing will be executed. Script that would run elevated:\n")
            print(plan.script)
            return EXIT_OK

        print(f"\nTHIS WILL ERASE EVERYTHING on: {c.disk.describe()}")
        if c.drive_class is DriveClass.FOREIGN_DATA:
            print(f"It currently holds about {human_size(c.used_bytes)} of other files.")
        admin = False
        method = "not requested"
        if c.needs_admin or args.admin:
            ok, method = os_administrator_check()
            if not args.admin:
                print("An administrator must approve erasing this drive: re-run with --admin as an administrator.")
                return EXIT_REFUSED
            if not ok:
                print("--admin was given but this account is not a computer administrator. Nothing was erased.")
                return EXIT_REFUSED
            admin = True
        want = confirm_text(c.disk.serial, env.policy.serial_confirm_chars)
        if not interactive or args.yes:
            if not (args.yes and args.serial_tail):
                print("Refusing to erase without a person confirming: give both --yes and --serial-tail. "
                      "Nothing was erased.")
                return EXIT_REFUSED
            typed = args.serial_tail.strip().upper()
            if typed != want:
                print("The confirmation given does not match this drive. Nothing was erased.")
                return EXIT_REFUSED
        elif c.needs_serial and c.disk.serial_hidden:
            print("The drive dock hides this drive's serial number, so it cannot be checked against the label.")
            typed = _ask(f"Type {HIDDEN_SERIAL_WORD} to erase the drive described above: ", reader).upper()
        elif c.needs_serial:
            typed = _ask(f"Type the last {env.policy.serial_confirm_chars} characters of the serial number "
                         "shown above to erase it: ", reader).upper()
        else:
            if _ask("Type ERASE to erase this drive and set it up: ", reader) != "ERASE":
                print("Not confirmed. Nothing was erased.")
                return EXIT_REFUSED
            typed = None
        who = args.who or _default_who()
        conf = Confirmation.for_classification(c, typed)
        if seen_fp or seen_class:      # what the person saw, so prepare_drive's own re-check compares to that
            conf = Confirmation(c.disk.disk_id, seen_fp or conf.fingerprint,
                                DriveClass(seen_class) if seen_class else conf.drive_class, typed)
        auth = Authorization(who=who, administrator=admin, method=method)
        if env.windows:
            print("A Windows permission prompt will appear. Approve it to continue.")
        from .prepare import prepare_drive

        try:
            res = prepare_drive(ctx, c.disk.disk_id, conf, auth)
        except PrepareRefused as exc:
            print(f"\n{_alert_line(exc.code)}\n{exc}")
            return EXIT_REFUSED
        except PrepareFailed as exc:
            print(f"\n{_alert_line(exc.code)}\n{exc}")
            return EXIT_FAILED
        except sqlite3.Error as exc:   # prepare_drive turns every ledger error after its first write into the above
            print(f"\nSentinel's records could not be read ({exc}). Nothing was erased. Try again in a minute.")
            return EXIT_FAILED
        print(f"\nDrive erased and set up: {res.label} ({res.filesystem}). Write test passed "
              f"({'cache bypassed' if res.write_test.get('uncached') else 'cache NOT bypassed'}).")
        return EXIT_OK
    finally:
        ledger.close()


def _default_who() -> str:
    from .prepare import _os_user

    return _os_user()


def _archive_doc(env: _Env) -> dict[str, Any]:
    """The archive copier's own status document; empty when there is none or it cannot be read."""
    if env.cfg is None:
        return {}
    from ..archive.status import STATUS_FILE, read_archive_status

    doc = read_archive_status(env.cfg.data_path / STATUS_FILE)
    return doc if isinstance(doc, dict) else {}


SWAPPED, WAITING = "swap", "awaiting_return"


def _done_with(doc: dict[str, Any], marker: dict[str, Any]) -> str | None:
    """Why the running copier does not write to this archive drive, or None when it may be writing to it.

    ``SWAPPED``: it finished with the drive for a swap and waits for it to be taken out (field report 2026-11-13:
    the swap said to remove it with Windows when its own eject failed, and Safely remove refused it because
    copying was running).
    ``WAITING``: the drive was taken out with a swap before and is plugged in again; the copier does not copy to
    it until it is returned to service (0.3.27: Safely remove refused it and told the person to press Swap, and
    Swap prepares nothing for a drive that is not in use, so neither button took it out).

    In both cases the swap is already recorded, so nothing is recorded a second time."""
    from ..archive.status import copier_running

    if not copier_running(doc):
        return None
    key = f"drive_uuid:{marker.get('drive_uuid')}"
    rem = doc.get("removal")
    if isinstance(rem, dict) and rem.get("drive_id") == key:
        return SWAPPED
    waiting = doc.get("awaiting_return")
    if isinstance(waiting, list) and any(isinstance(w, dict) and w.get("drive_id") == key for w in waiting):
        return WAITING
    return None


def _not_removed(env: _Env, disk: DiskInfo, marker: dict[str, Any] | None, reason: str, text: str, *,
                 code: str | None = "M-007", detail: dict[str, Any] | None = None) -> None:
    """Say why a drive was not removed, then write it into the recording log (0.3.27: nothing recorded which
    M-007 a person had seen, so it could not be found out afterwards). The record is for technical support: it
    never changes what the person is told or the command's result."""
    head = _alert_line(code)
    print(f"{head}\n{text}" if head else text, flush=True)
    if env.cfg is None:
        return
    from ..db import Ledger

    db = env.cfg.data_path / "sentinel.db"
    try:
        present, _why = _installed.path_state(db)
        if not present:
            return
        ledger = Ledger(db)
    except Exception:  # noqa: BLE001 - no access (the operator's window), locked, damaged: nothing to record in
        return
    try:
        vol_label = next((v.label for v in disk.volumes if v.label), None)
        ledger.add_event("warning", "drives", "drive_not_removed", "A drive was not removed with Safely remove",
                         {"disk": disk.disk_id, "label": (marker or {}).get("label") or vol_label,
                          "drive_id": f"drive_uuid:{marker['drive_uuid']}" if marker else None,
                          "model": disk.model, "size_bytes": disk.size_bytes, "code": code, "reason": reason,
                          "text": text[:600], **({"detail": detail} if detail else {}), "via": "drives_eject"})
    except Exception:  # noqa: BLE001 - see above
        pass
    finally:
        ledger.close()


def cmd_eject(env: _Env, args: argparse.Namespace) -> int:
    from ..archive.status import copier_running
    from .eject import archive_marker, record_archive_removal, safe_remove

    disks = env.enumerate()
    d = next((x for x in disks if x.disk_id == args.disk), None)
    if d is None:
        raise SystemExit(f"no disk {args.disk!r}")
    # Review 2026-11-12: bind the removal to the drive the person was shown (disk numbers are reused).
    seen_fp = (getattr(args, "fingerprint", None) or "").strip()
    if seen_fp and seen_fp != d.identity.fingerprint():
        _not_removed(env, d, None, "not_the_drive_shown",
                     f"Disk {args.disk} is not the drive that was shown when you chose Safely remove: it was "
                     "replaced or has changed. Nothing was removed. Select the drive in the list again and try again.")
        return EXIT_REFUSED
    arc = archive_marker(d, getattr(env, "inspector", None))
    doc = _archive_doc(env) if arc is not None else {}
    done = _done_with(doc, arc) if arc is not None else None
    name = (arc or {}).get("label") or "This drive"
    if arc is not None and copier_running(doc) and done is None:
        # Review 2026-11-12: the copier may be writing to it; Swap finishes the copy and records the removal.
        # 0.3.27: the Drives page no longer offers Safely remove… for such a drive (the owner pressed it for the
        # drive in use and got this refusal); it is still refused here for the command line.
        _not_removed(env, d, arc, "archive_drive_in_use",
                     f"{name} is an archive drive and archive copying is running, so it was not removed. Do not "
                     "unplug it. To take an archive drive out, press Swap and safely remove at the top of the "
                     "Drives page: it finishes the copying, records the drive as taken out and says when it is "
                     "safe to remove.")
        return EXIT_REFUSED
    if arc is not None and done is None:
        # Hardening 2026-12-11 (review 2026-12-10): copying is stopped, so its index may lag the drive by up to an
        # hour of copies, and the office check would then say NOT LISTED. Brought up to date first.
        stale = _refresh_archive_index(env, d, arc)
        if stale:
            print(stale, flush=True)
    try:
        res = safe_remove(d, disks, env.protected, enumerate_fn=env.enumerate)
    except DriveError as exc:
        if done == SWAPPED and exc.reason == "shared_device":
            # 2026-11-17: a drive the swap prepared, in a dock whose bays share one USB device. Switching it off
            # would stop the drive copying continues on; nothing is written to this one any more.
            _not_removed(env, d, arc, "shared_device_after_swap",
                         f"{name} shares its dock with the archive drive in use, so it cannot be switched off by "
                         "itself. Sentinel has finished writing to it: take out only that drive and leave the other "
                         "one in.", code=None, detail=exc.detail)
            return EXIT_REFUSED
        _not_removed(env, d, arc, exc.reason, str(exc), code=exc.code, detail=exc.detail)
        return EXIT_REFUSED
    if res.ok:
        print(res.message)
        if arc is not None and done is None:     # otherwise a swap already recorded the drive as taken out
            print(_record_removal(env, arc, record_archive_removal))
    else:
        _not_removed(env, d, arc, "refused_by_windows" if res.veto else "not_disconnected", res.message,
                     detail={"veto": res.veto, "steps": res.steps})
    if args.verbose:
        print(json.dumps(res.steps, indent=2))
    return EXIT_OK if res.ok else EXIT_FAILED


def _refresh_archive_index(env: _Env, disk: DiskInfo, marker: dict[str, Any]) -> str | None:
    """Write the archive drive's index as the copier would (sentinel.archive.worker.refresh_index_for_removal).
    None when done; otherwise the sentence for the person (the removal still goes ahead, as before)."""
    cfg = env.cfg
    if cfg is None or not hasattr(cfg, "archive"):
        return None                       # no configuration: nothing is recorded either (see _record_removal)
    from ..archive.worker import refresh_index_for_removal

    roots = [p for v in disk.volumes for p in v.mount_paths]
    ok, why = refresh_index_for_removal(cfg, str(marker.get("drive_uuid")), roots,
                                        locator=getattr(env, "archive_locator", None),
                                        allow_same_volume=bool(getattr(env, "archive_allow_same_volume", False)))
    if ok:
        return None
    name = marker.get("label") or "The archive drive"
    return (f"{name}: Sentinel could not bring the drive's list of recordings up to date ({why}). Before the office "
            "copies it, plug it in again with archive copying running (press Cancel swap if the Drives page says it "
            "is back from the office) and take it out with Swap and safely remove; otherwise the office check "
            "reports files that are not listed.")


def _record_removal(env: _Env, marker: dict[str, Any], record: Callable[..., None]) -> str:
    """Record an archive drive taken out with Safely remove like one taken out with Swap (review 2026-11-12:
    otherwise Return to service refuses it for ever). The sentence for the person."""
    name = marker.get("label") or "The archive drive"
    later = ("When it comes back from the office, plug it in and press Swap and safely remove before returning it "
             "to service, or contact technical support.")
    if env.cfg is None:
        return f"{name} was taken out, but Sentinel could not record it (no configuration given). {later}"
    from ..db import Ledger

    db = env.cfg.data_path / "sentinel.db"
    present, why = _installed.path_state(db)
    if not present:
        return f"{name} was taken out, but Sentinel could not record it ({why or 'no ledger found'}). {later}"
    try:
        ledger = Ledger(db)
    except (OSError, sqlite3.Error) as exc:
        return f"{name} was taken out, but Sentinel could not record it ({exc}). {later}"
    try:
        record(ledger, marker)
    except sqlite3.Error as exc:
        return f"{name} was taken out, but Sentinel could not record it ({exc}). {later}"
    finally:
        ledger.close()
    try:        # the copier's own list too, so it does not write to the drive when it comes back
        from ..archive.worker import mark_awaiting_return

        mark_awaiting_return(env.cfg, f"drive_uuid:{marker['drive_uuid']}", marker.get("label"))
    except OSError as exc:
        return (f"{name} is recorded as taken out, but the archive copier's list could not be updated ({exc}). "
                f"{later}")
    return f"{name} is recorded as taken out for the office (as with Swap and safely remove)."


def cmd_rename(env: _Env, args: argparse.Namespace) -> int:
    """Give a Sentinel drive a new permanent name (administrator; sentinel.drives.rename)."""
    from .prepare import os_administrator_check
    from .rename import RenameNotRecorded, RenameRefused, rename_drive

    if env.cfg is None:
        print("rename needs --config (to know where Sentinel's records are kept).")
        return EXIT_USAGE
    ok, _how = os_administrator_check()
    if not ok:
        print("Renaming a drive needs an administrator. Nothing was changed.")
        return EXIT_REFUSED
    root = args.drive if args.drive.endswith(("\\", "/")) else args.drive + ("\\" if env.windows else "/")
    key = Path(root).anchor.upper() if env.windows else str(Path(root))
    others = [v.label or "" for d in env.enumerate() for v in d.volumes
              if not any(Path(m).anchor.upper() == key for m in v.mount_paths)]
    from ..db import Ledger

    ledger = Ledger(env.cfg.data_path / "sentinel.db")
    try:
        detail = rename_drive(root, args.name, args.who or _default_who(), ledger, env.policy, other_labels=others,
                              expect_uuid=getattr(args, "expect_uuid", None) or None)
    except RenameRefused as exc:
        print(str(exc))
        return EXIT_REFUSED
    except RenameNotRecorded as exc:
        print(str(exc))
        return EXIT_FAILED
    except OSError as exc:
        print(f"The drive could not be renamed: {exc}. Nothing else was changed.")
        return EXIT_FAILED
    except sqlite3.Error as exc:     # rename_drive turns ledger errors after its first write into the above
        print(f"Sentinel's records could not be read ({exc}). Nothing was changed. Try again in a minute.")
        return EXIT_FAILED
    finally:
        ledger.close()
    print(f"{detail['old_label']} is now called {detail['new_label']}. Write {detail['new_label']} on the drive's "
          "label. Its recordings and records are unchanged; the rename is recorded.")
    return EXIT_OK


def cmd_snapshot(env: _Env, args: argparse.Namespace) -> int:
    if env.windows:
        from .windows_enum import capture_windows_snapshot

        print(json.dumps(capture_windows_snapshot(), indent=1, sort_keys=True))
    else:
        from .linux_enum import capture_lsblk

        print(json.dumps(capture_lsblk(), indent=1, sort_keys=True))
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m sentinel.drives", description="Sentinel drive tools (administrators)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "classify", "prepare", "eject", "snapshot", "rename"):
        p = sub.add_parser(name)
        p.add_argument("--config", help="Sentinel TOML configuration (storage locations, [drives] policy)")
        if name in ("list", "classify"):
            p.add_argument("--json", action="store_true")
        if name in ("classify", "prepare", "eject"):
            p.add_argument("--disk", required=True, help="disk identifier from 'list'")
        if name == "prepare":
            p.add_argument("--who", help="name/ID of the person erasing the drive (recorded in the audit trail)")
            p.add_argument("--admin", action="store_true", help="act as administrator (verified against the OS)")
            p.add_argument("--yes", action="store_true", help="non-interactive confirmation (needs --serial-tail)")
            p.add_argument("--serial-tail", help="last characters of the drive's serial number (ERASE when the dock hides the serial)")
            p.add_argument("--dry-run", action="store_true", help="print the elevated script; change nothing")
            p.add_argument("--fingerprint", help="refuse unless the disk is still the drive with this identity "
                                                 "fingerprint (the one the person was shown)")
            p.add_argument("--expect-class", help="refuse unless the disk is still in this class (e.g. BLANK)")
        if name == "eject":
            p.add_argument("--verbose", action="store_true")
            p.add_argument("--fingerprint", help="refuse unless the disk is still the drive with this identity "
                                                 "fingerprint (the one the person was shown)")
        if name == "rename":
            p.add_argument("--drive", required=True, help="the drive's letter or folder, e.g. E:")
            p.add_argument("--name", required=True, help="the new name, e.g. SSD_1")
            p.add_argument("--who", help="name/ID of the person renaming the drive (recorded)")
            p.add_argument("--expect-uuid", help="refuse unless the drive at --drive has this drive_uuid "
                                                 "(the drive the person selected)")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env = _Env(args)
    try:
        return {"list": cmd_list, "classify": cmd_classify, "prepare": cmd_prepare, "eject": cmd_eject,
                "snapshot": cmd_snapshot, "rename": cmd_rename}[args.cmd](env, args)
    except DriveError as exc:
        print(f"{_alert_line(exc.code)}\n{exc}", file=sys.stderr)
        return EXIT_FAILED

