"""``Sentinel update ...`` (administrator):

* ``info FILE``      - check an update file and say what it contains (changes nothing)
* ``apply FILE``     - apply it (also: drop the file onto Sentinel.exe, or System > Updates)
* ``rollback``       - go back to the version kept in ``<program folder>.previous``
* ``install``        - the same swap, for a complete program folder that INSTALL-FULL-FOLDER.cmd has placed
  there (a build with no update file); everything it shows and records says "install"
* ``status``         - installed and previous version, last update result
* ``recover``        - after a power loss in the middle of the swap left no program folder: run from
  ``<program folder>.previous``, puts that version back and starts recording again (hardening 2026-12-11)
* ``finish`` / ``restart`` - used by the update itself (see ``apply``); not for people
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

from .. import __version__
from ..clock import iso_utc
from ..paths import app_dir, find_config
from .apply import (SERVICES, Folders, Pending, RecordingState, abandoned, check_installed, end_state,
                    finisher_script, folder_version, in_progress, is_install, launch_finisher, location_problems,
                    prepare_work, read_result, record_event, recovery_script, restart_after_refusal, stage,
                    start_recording, stop_recording, stop_services, write_result)
from .package import UpdateRefused, read_package

EXIT_OK, EXIT_REFUSED, EXIT_FAILED = 0, 2, 1
PENDING_STALE_S = 3600.0


def _who() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return ""


def _is_admin() -> bool:
    if sys.platform != "win32":
        import os

        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _confirm(prompt: str, word: str) -> bool:
    try:
        return input(f"{prompt}\nType {word} and press Enter to continue: ").strip().upper() == word
    except (EOFError, KeyboardInterrupt):
        return False


def _still_stopping(waited_s: float) -> None:
    print(f"  still finishing the last recording file ({waited_s:.0f} s); please wait, do not close this window",
          flush=True)


def _pause() -> None:
    if sys.stdin is not None and sys.stdin.isatty():
        try:
            input("\nPress Enter to close this window.")
        except (EOFError, KeyboardInterrupt):
            pass


def _app() -> Path | None:
    return app_dir()


def _config(explicit: str | None) -> Path | None:
    p = find_config(explicit)
    return p if p is not None and p.is_file() else None


def _relaunch_elevated(argv: list[str]) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    import subprocess

    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, subprocess.list2cmdline(argv), None, 1)
    return int(rc) > 32


def _busy(folders: Folders) -> str | None:
    if not folders.state.is_file():
        return None
    # Review 2026-11-12: an update whose window is gone (closed, or ended without cleaning up) does not block
    # the next one for an hour; the next one starts again what it had stopped (_take_over).
    if in_progress(folders, stale_s=PENDING_STALE_S) is None:
        return None
    return ("Another update or rollback started less than an hour ago and has not finished "
            f"({folders.state}). Wait for it, or delete that file if it was interrupted.")


def _location_refusal(folders: Folders, args: argparse.Namespace) -> str | None:
    """Hardening 2026-12-11 (review 2026-12-10): the update runs programs as administrator from the program folder and
    from folders it makes beside it. If others may change those, it is refused; ``--unprotected-folder-ok`` (an
    administrator's test bench, docs/08) lets it go on with a warning."""
    problems = location_problems(folders)
    if not problems:
        return None
    text = ("Accounts other than SYSTEM and Administrators may change the program folder, the version kept "
            f"beside it, or the folder that holds them ({folders.app.parent}):\n  " + "\n  ".join(problems[:5]))
    if getattr(args, "unprotected_folder_ok", False):
        print(f"WARNING: {text}\nGoing on because --unprotected-folder-ok was given.\n")
        return None
    return (f"{text}\nThe update folders are made beside the program folder, and what is in them runs as "
            "administrator, so nothing was changed. Install Sentinel under C:\\Program Files, or let only "
            "administrators change that folder (see docs/08_PACKAGING.md, section 10).")


def _take_over(st: RecordingState, folders: Folders) -> RecordingState:
    """Add to ``st`` what an abandoned update or rollback had stopped, so it is started again too."""
    old = abandoned(folders)
    if old is None or not isinstance(old.recording, dict):
        return st
    try:
        prior = RecordingState(**old.recording)
    except TypeError:
        return st
    st.service_managed = st.service_managed or prior.service_managed
    st.recorder_running = st.recorder_running or prior.recorder_running
    st.services = [s for s in SERVICES if s in st.services or s in prior.services]
    return st


def _undo_after_stop(folders: Folders, st: RecordingState | None, cfg_path: Path | None, staging: Path | None,
                     pending: Pending | None, exc: BaseException, what: str) -> int:
    """Review 2026-11-12: something other than a refusal failed after recording was stopped (the state file could
    not be written, PowerShell could not be started, ...). Start recording again, remove the state file, record
    the failure where the window shows it, and say so; never leave the computer without recording."""
    import shutil

    again = ""
    if st is not None:
        try:
            ok, detail = start_recording(st, cfg_path)
            again = ("Recording was started again." if ok else
                     f"Recording could not be started again ({detail}). Restart the computer so that recording "
                     "starts, and contact technical support.")
        except BaseException as exc2:  # noqa: BLE001
            again = (f"Recording could not be started again ({exc2.__class__.__name__}: {exc2}). Restart the "
                     "computer so that recording starts, and contact technical support.")
    if staging is not None:
        shutil.rmtree(staging, ignore_errors=True)
    if st is not None:      # (when nothing was stopped, an older abandoned state stays for the next update)
        end_state(folders)
    msg = (f"The {what} was not carried out ({exc.__class__.__name__}: {exc}); no program file was changed. "
           f"{again}").strip()
    try:
        write_result(folders, "failed", pending, msg)
    except OSError:
        pass
    record_event(str(cfg_path) if cfg_path else None, "software_update_failed", msg,
                 {"outcome": "failed", "reason": f"{exc.__class__.__name__}: {exc}"})
    print(f"\n{msg}")
    _pause()
    return EXIT_FAILED


# ---------------------------------------------------------------------- commands for people
def cmd_info(args: argparse.Namespace) -> int:
    try:
        pkg = read_package(Path(args.file), installed_version=None)
    except UpdateRefused as exc:
        print(f"Not usable: {exc}")
        return EXIT_REFUSED
    print(pkg.summary())
    print(f"\nInstalled version: {__version__}")
    print(f"Update file SHA-256: {pkg.sha256}")
    return EXIT_OK


def cmd_apply(args: argparse.Namespace) -> int:
    app = _app()
    if app is None:
        print("Updates apply to the installed program (Sentinel.exe), not to a source checkout.")
        return EXIT_REFUSED
    if sys.platform != "win32":
        print("Applying updates is available on Windows only so far; install the full program folder.")
        return EXIT_REFUSED
    if not _is_admin():
        print("Updating needs an administrator. Windows will ask for permission.")
        argv = ["update", "apply", str(Path(args.file).resolve())] + (["--config", args.config] if args.config else [])
        argv += ["--unprotected-folder-ok"] if getattr(args, "unprotected_folder_ok", False) else []
        return EXIT_OK if _relaunch_elevated(argv) else EXIT_REFUSED
    folders = Folders(app)
    try:
        busy = _busy(folders)
        if busy:
            raise UpdateRefused("busy", busy)
        where = _location_refusal(folders, args)
        if where:
            raise UpdateRefused("unprotected_folder", where)
        pkg = read_package(Path(args.file), installed_version=__version__)
        print(f"Installed: Sentinel {__version__}\nUpdate:    {pkg.summary()}\n")
        if not args.yes and not _confirm("Recording stops for about a minute while Sentinel updates, then "
                                         "restarts by itself. Sentinel windows close and reopen.", "UPDATE"):
            print("Not confirmed. Nothing was changed.")
            return EXIT_REFUSED
        staging = folders.staging(pkg.version)
        print("Preparing the new version (recording continues)...")
        last = [0.0]

        def progress(done: int, total: int, _rel: str) -> None:
            if time.monotonic() - last[0] > 1.0 or done == total:
                last[0] = time.monotonic()
                print(f"  {done}/{total} files")

        stage(app, pkg, staging, progress)
        cfg_path = _config(args.config)
        print("Stopping the recorder (the current recording file is closed and saved first)...")
        try:
            st = stop_recording(cfg_path, on_wait=_still_stopping)
        except UpdateRefused as exc:
            import shutil

            shutil.rmtree(staging, ignore_errors=True)
            again = restart_after_refusal(exc, cfg_path)      # review 2026-11-12: never leave it stopped
            if again:
                raise UpdateRefused(exc.code, f"{exc} {again}") from None
            raise
        except BaseException as exc:  # noqa: BLE001 - nothing was stopped yet (asking Windows failed)
            return _undo_after_stop(folders, None, cfg_path, staging, None, exc, "update")
        pending = None
        try:
            st = _take_over(st, folders)
            prepare_work(folders)
            pending = Pending("update", __version__, pkg.version, str(app), str(staging), str(folders.previous),
                              str(cfg_path) if cfg_path else None, asdict(st), str(pkg.path), pkg.sha256, pkg.key_id,
                              who=_who(), started_utc=iso_utc(time.time()))
            pending.write(folders.state)
            record_event(pending.config, "software_update_started",
                         f"Software update from Sentinel {__version__} to {pkg.version} started",
                         {"from": __version__, "to": pkg.version, "package_sha256": pkg.sha256, "key_id": pkg.key_id,
                          "who": pending.who})
            launch_finisher(finisher_script(pending, folders, args.window_pid), folders)
        except BaseException as exc:  # noqa: BLE001 - review 2026-11-12: never leave recording stopped
            return _undo_after_stop(folders, st, cfg_path, staging, pending, exc, "update")
    except UpdateRefused as exc:
        print(f"\nThe update was not applied: {exc}")
        _pause()
        return EXIT_REFUSED
    print("\nThe update continues in a new window; this one closes now.")
    time.sleep(2)
    return EXIT_OK


def _switch(args: argparse.Namespace, install: bool) -> int:
    """``rollback`` and ``install``: stop recording and swap to the program folder kept in
    ``<program folder>.previous``. The two differ only in what the step is called: going back to the version that
    was installed before, or installing the version INSTALL-FULL-FOLDER.cmd has placed there (owner 2026-11-19:
    an install must not say "going back")."""
    app = _app()
    if app is None or sys.platform != "win32":
        print(("Installing a program folder" if install else "Going back to a previous version")
              + " is available for the installed Windows program only.")
        return EXIT_REFUSED
    if not _is_admin():
        print(("Installing" if install else "Going back") + " needs an administrator. Windows will ask for permission.")
        argv = ["update", "install" if install else "rollback"] + (["--config", args.config] if args.config else [])
        if args.reason:
            argv += ["--reason", args.reason]
        argv += ["--unprotected-folder-ok"] if getattr(args, "unprotected_folder_ok", False) else []
        return EXIT_OK if _relaunch_elevated(argv) else EXIT_REFUSED
    folders = Folders(app)
    prev_version = folder_version(folders.previous)
    if prev_version is None:
        print(f"No program folder to install was found in {folders.previous}. Nothing was changed." if install
              else "No previous version is kept on this computer. Nothing was changed.")
        return EXIT_REFUSED
    if install and prev_version == __version__:
        print(f"Sentinel {__version__} is installed already. Nothing was changed.")
        return EXIT_REFUSED
    busy = _busy(folders)
    if busy:
        print(busy)
        return EXIT_REFUSED
    where = _location_refusal(folders, args)
    if where:
        print(where)
        _pause()
        return EXIT_REFUSED
    if install:
        ask = (f"Install Sentinel {prev_version} over {__version__}, from the program folder placed beside the "
               "installed one? Recording stops for about a minute.", "INSTALL")
    else:
        ask = (f"Go back from Sentinel {__version__} to {prev_version}? Recording stops for about a minute.", "BACK")
    if not args.yes and not _confirm(*ask):
        print("Not confirmed. Nothing was changed.")
        return EXIT_REFUSED
    what = "install" if install else "going back"
    cfg_path = _config(args.config)
    print("Stopping the recorder (the current recording file is closed and saved first)...")
    try:
        st = stop_recording(cfg_path, on_wait=_still_stopping)
    except UpdateRefused as exc:
        again = restart_after_refusal(exc, cfg_path)          # review 2026-11-12: never leave it stopped
        print((f"Sentinel {prev_version} was not installed: " if install
               else "Sentinel did not go back to the previous version: ") + f"{exc} {again}".rstrip())
        _pause()
        return EXIT_REFUSED
    except BaseException as exc:  # noqa: BLE001 - nothing was stopped yet (asking Windows failed)
        return _undo_after_stop(folders, None, cfg_path, None, None, exc, what)
    pending = None
    try:
        st = _take_over(st, folders)
        reason = args.reason or ("a full program folder placed beside the installed one" if install
                                 else "requested by an administrator")
        prepare_work(folders)
        pending = Pending("install" if install else "rollback", __version__, prev_version, str(app),
                          str(folders.previous), str(folders.previous), str(cfg_path) if cfg_path else None,
                          asdict(st), who=_who(), started_utc=iso_utc(time.time()), reason=reason)
        pending.write(folders.state)
        record_event(pending.config, "software_install_started" if install else "software_rollback_started",
                     (f"Installing Sentinel {prev_version} over {__version__} from a full program folder" if install
                      else f"Going back from Sentinel {__version__} to {prev_version}"),
                     {"from": __version__, "to": prev_version, "who": pending.who, "reason": pending.reason})
        launch_finisher(finisher_script(pending, folders, args.window_pid), folders)
    except BaseException as exc:  # noqa: BLE001 - review 2026-11-12: never leave recording stopped
        return _undo_after_stop(folders, st, cfg_path, None, pending, exc, what)
    print(("The install" if install else "Going back") + " continues in a new window; this one closes now.")
    time.sleep(2)
    return EXIT_OK


def cmd_rollback(args: argparse.Namespace) -> int:
    return _switch(args, install=False)


def cmd_install(args: argparse.Namespace) -> int:
    return _switch(args, install=True)


def cmd_status(_args: argparse.Namespace) -> int:
    app = _app()
    print(f"Installed: Sentinel {__version__}")
    if app is None:
        print("(source checkout: no update folders)")
        return EXIT_OK
    folders = Folders(app)
    prev = folder_version(folders.previous)
    print(f"Previous version kept: {prev or 'none'}")
    res = read_result(folders)
    if res:
        print(f"Last update: {res.get('outcome')} at {res.get('finished_utc')}: {res.get('message')}")
    if folders.state.is_file():
        print(f"An update or rollback is in progress or was interrupted: {folders.state}")
    return EXIT_OK


HELD_SUFFIXES = (".previous", ".swap-hold")


def recover_target(me: Path) -> Path | None:
    """The program folder a copy kept beside it belongs to: ``C:\\X\\Sentinel.previous`` -> ``C:\\X\\Sentinel``."""
    for end in HELD_SUFFIXES:
        if me.name.lower().endswith(end) and len(me.name) > len(end):
            return me.with_name(me.name[:-len(end)])
    return None


def cmd_recover(args: argparse.Namespace) -> int:
    """Hardening 2026-12-11 (review 2026-12-10): a power loss between the two renames of the swap leaves no program
    folder, so neither the services nor the window can start. Run from the version kept as ``<app>.previous``, this
    puts that version back as the program folder and starts recording again (``update restart``)."""
    me = _app()
    if me is None or sys.platform != "win32":
        print("Recovering a program folder is available for the installed Windows program only.")
        return EXIT_REFUSED
    app = Path(args.program_folder) if args.program_folder else recover_target(me)
    if app is None:
        print(f"Run this with the Sentinel.exe in the folder kept beside the program folder, for example "
              f"\"<program folder>.previous\\Sentinel.exe\" update recover (this one runs from {me}).")
        return EXIT_REFUSED
    folders = Folders(app)
    if app.exists():
        print(f"The program folder {app} is there: there is nothing to recover. 'update status' says how the last "
              "update ended; 'update rollback' goes back to the previous version.")
        return EXIT_REFUSED
    version = folder_version(folders.previous)
    if version is None:
        print(f"No complete earlier version was found in {folders.previous}. Nothing was changed. Rename the folder "
              "kept beside it by hand (docs/08_PACKAGING.md, section 10).")
        return EXIT_REFUSED
    if not _is_admin():
        print("Recovering needs an administrator. Windows will ask for permission.")
        argv = ["update", "recover", "--program-folder", str(app)] + (["--yes"] if args.yes else [])
        return EXIT_OK if _relaunch_elevated(argv) else EXIT_REFUSED
    if not args.yes and not _confirm(f"The program folder {app} is missing (an update was cut off while the folders "
                                     f"were being swapped). Put Sentinel {version} back from {folders.previous} and "
                                     "start recording again?", "RECOVER"):
        print("Not confirmed. Nothing was changed.")
        return EXIT_REFUSED
    pending = None
    try:
        pending = Pending.read(folders.state)
    except (OSError, ValueError, TypeError):
        pass
    launch_finisher(recovery_script(folders, pending, os.getpid()), folders)
    print("Recovery continues in a new window; this one closes now.")
    time.sleep(2)
    return EXIT_OK


# ---------------------------------------------------------------------- steps run by the update itself
def cmd_finish(args: argparse.Namespace) -> int:
    """Run by the version just swapped in. Exit 0 = keep it; anything else = the finisher swaps back."""
    pending = Pending.read(Path(args.state))
    folders = Folders(Path(pending.app))
    install = is_install(pending)                 # (asked before a failed check replaces the reason below)
    problems = check_installed(Path(pending.app), pending.config)
    if not problems:
        st = RecordingState(**pending.recording)
        ok, detail = start_recording(st, pending.config)
        if not ok:
            problems.append(f"the recorder did not start: {detail}")
            if st.service_managed and st.services:
                # Review 2026-11-12: a service started from the new folder (or restarted by Windows) keeps that
                # folder in use, and the swap back would fail. Stop them first; the old version starts them again.
                stop_services(st.services)
    if problems:
        pending.reason = "; ".join(problems)
        pending.write(folders.state)
        print("The new version did not pass its check:\n  " + "\n  ".join(problems))
        return EXIT_FAILED
    detail = {"from": pending.from_version, "to": pending.to_version, "package_sha256": pending.package_sha256,
              "key_id": pending.key_id, "who": pending.who}
    if pending.action == "update":
        code, outcome = "software_updated", "updated"
        msg = logged = f"Sentinel updated from {pending.from_version} to {pending.to_version}."
    elif install:
        # A version before 0.3.24 could only ask for this as a "rollback"; it is recorded as what it was.
        pending.action = "install"
        code, outcome = "software_installed", "installed"
        msg = (f"Sentinel {pending.to_version} was installed over {pending.from_version} from a full program "
               f"folder. {pending.from_version} is kept as the previous version.")
        logged = msg + (f" Reason: {pending.reason}." if pending.reason else "")
        detail["reason"] = pending.reason
    else:
        code, outcome = "software_rolled_back", "rolled_back"
        msg = logged = (f"Sentinel went back from {pending.from_version} to {pending.to_version}."
                        + (f" Reason: {pending.reason}." if pending.reason else ""))
    record_event(pending.config, code, logged, {**detail, "action": pending.action})
    write_result(folders, outcome, pending, msg, watch=pending.action == "update")
    print(msg)
    return EXIT_OK


def cmd_restart(args: argparse.Namespace) -> int:
    """Run by the version that stays (after a cancelled or failed update): restart recording, say why."""
    pending = Pending.read(Path(args.state))
    folders = Folders(Path(pending.app))
    ok, detail = start_recording(RecordingState(**pending.recording), pending.config)
    reason = pending.reason or args.reason or "unknown"
    target = ("update to" if pending.action == "update" else "install of" if is_install(pending)
              else "going back to")
    msg = (f"The {target} Sentinel {pending.to_version} was "
           f"{'cancelled' if args.outcome == 'aborted' else 'undone'}: {reason}. "
           f"Sentinel {__version__} is in use"
           + ("." if ok else f", but the recorder did not start again: {detail}."))
    record_event(pending.config, "software_update_failed", msg,
                 {"from": pending.from_version, "to": pending.to_version, "outcome": args.outcome, "reason": reason,
                  "package_sha256": pending.package_sha256, "recorder_restarted": ok})
    write_result(folders, args.outcome, pending, msg)
    print(msg)
    return EXIT_OK if ok else EXIT_FAILED


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="Sentinel update", description="Version updates from a single signed file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info", help="check an update file and show what it contains")
    p.add_argument("file")
    p = sub.add_parser("apply", help="apply an update file (administrator)")
    p.add_argument("file")
    p.add_argument("--config")
    p.add_argument("--unprotected-folder-ok", action="store_true",
                   help="go on although others may change the program folder (test benches only; docs/08)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.add_argument("--window-pid", type=int, default=None, help=argparse.SUPPRESS)
    for name, text in (("rollback", "go back to the previous version (administrator)"),
                       ("install", "install the full program folder placed beside the installed one by "
                                   "INSTALL-FULL-FOLDER.cmd (administrator)")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--config")
        p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
        p.add_argument("--reason", default="")
        p.add_argument("--window-pid", type=int, default=None, help=argparse.SUPPRESS)
        p.add_argument("--unprotected-folder-ok", action="store_true",
                       help="go on although others may change the program folder (test benches only; docs/08)")
    p = sub.add_parser("recover", help="after a power loss during an update left no program folder: put the version "
                                       "installed before back (run the Sentinel.exe in <program folder>.previous)")
    p.add_argument("--program-folder", default=None, help="the program folder that is missing")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    sub.add_parser("status", help="installed and previous version, last update")
    p = sub.add_parser("finish")
    p.add_argument("--state", required=True)
    p = sub.add_parser("restart")
    p.add_argument("--state", required=True)
    p.add_argument("--outcome", choices=("aborted", "rolled_back"), required=True)
    p.add_argument("--reason", default="")
    return ap


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    return {"info": cmd_info, "apply": cmd_apply, "rollback": cmd_rollback, "install": cmd_install,
            "status": cmd_status, "finish": cmd_finish, "restart": cmd_restart, "recover": cmd_recover}[args.cmd](args)
