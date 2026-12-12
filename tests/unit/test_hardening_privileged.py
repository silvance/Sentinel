"""Hardening 2026-12-11, work package B: privileged and destructive operations (findings of the 2026-12-10 review).

* storage settings: an empty folder, and the data or log folder inside the recordings folder, are refused;
* "Start a new recording log": cut off at any moment it never leaves a log reported ALTERED, and the next run
  finishes it; with the data folder in the recordings folder it refuses;
* set-camera: a failed camera sign-in write leaves the configuration as it was;
* service install: the owner of every existing file and folder of the protected trees is set, not only the top's;
* updates: work and staging folders are created private to administrators, a program folder that others may change
  is refused, unlisted program files are refused, and a swap cut off by a power loss can be undone.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import base_config_dict, make_config
from tools.archive_bench import add_synthetic_run

from sentinel import ledgerchain as lc
from sentinel import newlog
from sentinel.config import ConfigError, load_config_dict
from sentinel.db import Ledger

MIB = 1024 * 1024
ON_WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows")


# ---------------------------------------------------------------------- storage settings
@pytest.mark.parametrize("key", ["spool_dir", "data_dir", "log_dir", "status_dir"])
def test_an_empty_storage_folder_is_refused(tmp_path: Path, key: str) -> None:
    """Review 2026-12-10: Path("") became the configuration folder (Users may read it in the installed layout)."""
    d = base_config_dict(tmp_path)
    d["storage"][key] = ""
    with pytest.raises(ConfigError, match=key):
        load_config_dict(d, base_dir=tmp_path)
    d["storage"][key] = "   "
    with pytest.raises(ConfigError, match=key):
        load_config_dict(d, base_dir=tmp_path)


@pytest.mark.parametrize("key,value", [("data_dir", "spool"), ("data_dir", "spool/data"), ("log_dir", "spool"),
                                       ("log_dir", "spool/logs")])
def test_the_data_or_log_folder_may_not_be_in_the_recordings_folder(tmp_path: Path, key: str, value: str) -> None:
    d = base_config_dict(tmp_path)
    d["storage"][key] = str(tmp_path / value)
    with pytest.raises(ConfigError, match=key):
        load_config_dict(d, base_dir=tmp_path)


def test_the_recordings_folder_inside_the_data_folder_is_still_accepted(tmp_path: Path) -> None:
    d = base_config_dict(tmp_path)
    d["storage"]["spool_dir"] = str(tmp_path / "data" / "spool")
    assert load_config_dict(d, base_dir=tmp_path).spool_path == tmp_path / "data" / "spool"


# ---------------------------------------------------------------------- new recording log
class Control:
    name = "test"

    def __init__(self) -> None:
        self.running = True

    def is_running(self) -> bool:
        return self.running

    def stop(self, timeout_s: float = 90.0) -> bool:
        self.running = False
        return True

    def start(self) -> Any:
        self.running = True
        return SimpleNamespace(ok=True, code=None, detail="ok")


def _site(tmp: Path) -> tuple[Any, Path, lc.ChainHead]:
    cfg = make_config(tmp)
    db = cfg.data_path / "sentinel.db"
    led = Ledger(db)
    add_synthetic_run(led, cfg, 2, MIB)
    head = led.chain_head()
    lc.append_anchor(db.parent / lc.ANCHOR_LOG_NAME, head, "periodic")
    led.close()
    return cfg, db, head


def _run(tmp: Path, cfg: Any, **kw: Any) -> newlog.Result:
    return newlog.run(tmp / "sentinel.toml", cfg, who="tech", reason="testing over", control=Control(),
                      empty_drives=False, sleep=lambda s: None, **{"say": lambda s: None, **kw})


def _recorder_starts(db: Path) -> None:
    led = Ledger(db)                        # what "Open Sentinel" does first
    led.add_event("info", "recorder", "service_start", "started")
    led.close()


def _started_entry(db: Path) -> dict[str, Any]:
    led = Ledger(db, readonly=True)
    try:
        rows = led.query("SELECT detail FROM events WHERE code='recording_log_started'")
    finally:
        led.close()
    assert len(rows) == 1
    return json.loads(rows[0][0])


def _aside_head(folder: Path) -> lc.ChainHead:
    led = Ledger(folder / "sentinel.db", readonly=True)
    try:
        h = led.chain_head()
    finally:
        led.close()
    assert h is not None
    return h


def test_a_run_cut_off_while_setting_the_log_aside_leaves_it_whole(tmp_path: Path, monkeypatch) -> None:
    """The reviewer's experiment (cr_ledger/exp3_newlog.py, part 1): killed when chain_heads.log was to be moved.
    The log had already been emptied, and the recorder's next start made it ALTERED for good."""
    cfg, db, _ = _site(tmp_path)
    size = db.stat().st_size

    def killed(*_a: Any, **_k: Any) -> None:
        raise KeyboardInterrupt("process killed here (simulated)")

    with monkeypatch.context() as m:
        m.setattr(newlog.os, "replace", killed)
        with pytest.raises(KeyboardInterrupt):
            _run(tmp_path, cfg)
    assert db.stat().st_size >= size                      # not emptied
    _recorder_starts(db)
    rep = lc.verify_ledger(db)
    assert rep.ok, rep.render_text()

    res = _run(tmp_path, cfg)                             # the next run puts things back and does the step
    aside = cfg.data_path / newlog.SET_ASIDE_DIR
    assert [p.name for p in aside.iterdir()] == [Path(res.set_aside).name]
    assert (Path(res.set_aside) / lc.ANCHOR_LOG_NAME).is_file()
    _recorder_starts(db)
    assert lc.verify_ledger(db).ok


def test_a_fingerprint_file_that_cannot_be_moved_stops_the_step_before_the_log_is_emptied(
        tmp_path: Path, monkeypatch) -> None:
    """Review 2026-12-10, second path: chain_heads.log could be neither moved nor removed; the step went on."""
    cfg, db, _ = _site(tmp_path)
    real = newlog.os.replace

    def locked(src: Any, dst: Any) -> None:
        if Path(src).name == lc.ANCHOR_LOG_NAME and Path(src).parent == cfg.data_path:
            raise PermissionError(13, "in use")
        real(src, dst)

    monkeypatch.setattr(newlog.os, "replace", locked)
    monkeypatch.setattr(newlog, "_remove", lambda p: [str(p)])
    size = db.stat().st_size
    with pytest.raises(newlog.NewLogRefused, match="could not be set aside"):
        _run(tmp_path, cfg)
    assert db.stat().st_size >= size and (cfg.data_path / lc.ANCHOR_LOG_NAME).is_file()
    assert not (cfg.data_path / newlog.SET_ASIDE_DIR).exists()
    _recorder_starts(db)
    assert lc.verify_ledger(db).ok


def _cut_off_after_emptying(tmp: Path) -> tuple[Any, Path, lc.ChainHead]:
    cfg, db, head = _site(tmp)

    def say(text: str) -> None:
        if text.startswith("Deleting the recordings"):
            raise KeyboardInterrupt("power lost here (simulated)")

    with pytest.raises(KeyboardInterrupt):
        _run(tmp, cfg, say=say)
    assert db.stat().st_size == 0
    return cfg, db, head


def test_a_run_cut_off_after_emptying_the_log_is_finished_by_the_next(tmp_path: Path) -> None:
    cfg, db, head = _cut_off_after_emptying(tmp_path)
    plan = newlog.survey(cfg, empty_drives=False)
    assert plan.interrupted_utc and newlog.confirm_words(plan) == newlog.CONFIRM_WORDS
    assert any("cut off" in line for line in newlog.describe(plan, cfg))
    res = _run(tmp_path, cfg)
    first = _started_entry(db)
    closed = _aside_head(Path(res.set_aside))            # the head after "recording_log_closed"
    assert (first["previous_log"]["chain"], first["previous_log"]["chain_hash"]) == (head.chain, closed.hash)
    assert first["previous_log"]["set_aside_to"] == res.set_aside
    assert first["finishes_run_cut_off_at"]
    assert not (cfg.data_path / newlog.PENDING_NAME).exists()
    assert not [p for p in cfg.spool_path.rglob("*") if p.is_file()]
    _recorder_starts(db)
    assert lc.verify_ledger(db).ok


def test_after_a_cut_off_run_a_log_the_recorder_started_still_names_the_one_set_aside(tmp_path: Path) -> None:
    cfg, db, head = _cut_off_after_emptying(tmp_path)
    _recorder_starts(db)                                  # someone opened Sentinel before running it again
    rep = lc.verify_ledger(db)
    assert rep.ok, rep.render_text()                      # never ALTERED
    res = _run(tmp_path, cfg)
    first = _started_entry(db)
    earlier = sorted(Path(res.set_aside).parent.iterdir())[0]     # the one the cut-off run set aside
    closed = _aside_head(earlier)
    assert {"chain": head.chain, "chain_seq": closed.seq, "chain_hash": closed.hash} in first["earlier_logs"]


def test_the_new_log_step_refuses_when_the_data_folder_is_the_recordings_folder(tmp_path: Path) -> None:
    """The reviewer's experiment, part 2: spool_dir = data_dir deleted the log just set aside. The settings refuse
    it now; the step refuses it too, for settings that were never checked."""
    cfg, db, _ = _site(tmp_path)
    same = dataclasses.replace(cfg, storage=dataclasses.replace(cfg.storage, spool_dir=cfg.storage.data_dir))
    with pytest.raises(newlog.NewLogRefused, match="data folder"):
        _run(tmp_path, same)
    assert db.stat().st_size > 0 and not (cfg.data_path / newlog.SET_ASIDE_DIR).exists()


# ---------------------------------------------------------------------- set-camera
def _camera_set_up(tmp: Path, monkeypatch) -> Path:
    from test_camera_later import FakeControl, _answers, _pending_config

    from sentinel.launcher import setcamera

    path = _pending_config(tmp)
    rc = setcamera.set_camera(path, ask=_answers("192.0.2.44", "s", "", "olduser", ""), ask_secret=lambda _p: "oldpw",
                              out=lambda _s: None, tester=lambda *_a: (True, "ok"),
                              control_for=lambda *_a: FakeControl(False), restart=False)
    assert rc == 0
    return path


def _sign_in(path: Path) -> str:
    from sentinel.config import load_config
    from sentinel.credentials import load_credentials

    return load_credentials(Path(load_config(path).camera.credentials_file)).username


def test_set_camera_leaves_the_sign_in_alone_when_the_configuration_cannot_be_written(tmp_path: Path,
                                                                                      monkeypatch) -> None:
    """Review 2026-12-10 (window review, 9): the new sign-in was written first; a configuration that could not be
    written then left it with the old address, while the command said "The configuration was not changed"."""
    from test_camera_later import FakeControl, _answers

    from sentinel.launcher import setcamera

    path = _camera_set_up(tmp_path, monkeypatch)
    before = path.read_text(encoding="utf-8")
    real = Path.write_text

    def full_disk(self: Path, *a: Any, **k: Any) -> int:
        if self.name.endswith(".partial"):
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", full_disk)
    rc = setcamera.set_camera(path, ask=_answers("192.0.2.45", "s", "", "newuser", ""), ask_secret=lambda _p: "newpw",
                              out=lambda _s: None, tester=lambda *_a: (True, "ok"),
                              control_for=lambda *_a: FakeControl(False), restart=False)
    monkeypatch.undo()
    assert rc != 0
    assert path.read_text(encoding="utf-8") == before and _sign_in(path) == "olduser"


def test_set_camera_puts_the_configuration_back_when_the_sign_in_cannot_be_written(tmp_path: Path,
                                                                                    monkeypatch) -> None:
    from test_camera_later import FakeControl, _answers

    from sentinel.launcher import setcamera

    path = _camera_set_up(tmp_path, monkeypatch)
    before = path.read_text(encoding="utf-8")

    def refused(*_a: Any, **_k: Any) -> None:
        raise setcamera.SetCameraError("Could not save the camera credentials: access denied")

    monkeypatch.setattr(setcamera, "write_credentials", refused)
    out: list[str] = []
    rc = setcamera.set_camera(path, ask=_answers("192.0.2.45", "s", "", "newuser", ""), ask_secret=lambda _p: "newpw",
                              out=out.append, tester=lambda *_a: (True, "ok"),
                              control_for=lambda *_a: FakeControl(False), restart=False)
    assert rc != 0 and any("not changed" in o for o in out)
    assert path.read_text(encoding="utf-8") == before and _sign_in(path) == "olduser"


def test_set_camera_keeps_an_encrypted_camera_connection(tmp_path: Path, monkeypatch) -> None:
    from test_camera_later import FakeControl, _answers

    from sentinel.config import load_config
    from sentinel.launcher import setcamera

    path = _camera_set_up(tmp_path, monkeypatch)
    path.write_text(path.read_text(encoding="utf-8").replace("rtsp://192.0.2.44:554/", "rtsps://192.0.2.44/"),
                    encoding="utf-8")
    assert load_config(path).camera.url == "rtsps://192.0.2.44/s"
    seen: list[str] = []
    rc = setcamera.set_camera(path, ask=_answers("", "", "", "", ""), ask_secret=lambda _p: "",
                              out=lambda _s: None, tester=lambda _f, url, *_a: seen.append(url) or (True, "ok"),
                              control_for=lambda *_a: FakeControl(False), restart=False)
    assert rc == 0 and seen == ["rtsps://192.0.2.44:322/s"]
    assert load_config(path).camera.url == "rtsps://192.0.2.44:322/s"


# ---------------------------------------------------------------------- service install: owners
def test_install_makes_administrators_the_owner_of_everything_in_the_protected_folders() -> None:
    """Review 2026-12-10: /setowner was applied to the top folder only; files made before the services existed kept
    their creator as owner, who could give themselves write access back (cr_privileged/regrant.py)."""
    from test_winsvc_commands import FORBIDDEN, _inputs        # the inputs of the other plan tests

    from sentinel.winsvc.commands import install_plan

    steps = install_plan(_inputs(), forbidden=FORBIDDEN)
    argvs = [s.argv for s in steps if s.argv]
    for d in (r"D:\Sentinel\spool", r"C:\ProgramData\Sentinel\data", r"C:\ProgramData\Sentinel\logs",
              r"C:\ProgramData\Sentinel\status"):
        owner_all = ("icacls", d, "/setowner", "*S-1-5-32-544", "/T", "/C", "/Q")
        assert owner_all in argvs, d
        i_reset = next(i for i, s in enumerate(steps) if s.argv and s.argv[:3] == ("icacls", d + "\\*", "/reset"))
        i_owner = next(i for i, s in enumerate(steps) if s.argv == owner_all)
        checks = [i for i, s in enumerate(steps) if s.action == "refuse_links" and s.params == {"paths": [d]}]
        assert len(checks) == 2 and checks[0] < i_reset < i_owner < checks[1]


@ON_WINDOWS
def test_a_link_in_a_protected_folder_stops_the_install(tmp_path: Path) -> None:
    """icacls /T follows directory junctions, also with /L: a planted junction would carry /reset and /setowner to
    files outside Sentinel's folders."""
    import subprocess

    from sentinel.winsvc.__main__ import _ACTIONS, find_links

    d, elsewhere = tmp_path / "spool", tmp_path / "elsewhere"
    (d / "2026-11-12").mkdir(parents=True)
    elsewhere.mkdir()
    _ACTIONS["refuse_links"](paths=[str(d)])                       # nothing planted: fine
    cp = subprocess.run(["cmd", "/c", "mklink", "/J", str(d / "2026-11-12" / "j"), str(elsewhere)],
                        capture_output=True, text=True)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert find_links(d) == [str(d / "2026-11-12" / "j")]
    with pytest.raises(RuntimeError, match="links"):
        _ACTIONS["refuse_links"](paths=[str(d)])


@ON_WINDOWS
def test_status_reports_files_owned_by_another_account(tmp_path: Path) -> None:
    """What the reviewer's experiment relied on: a file owned by the account that made it. Unelevated, this test's
    own account stands in for first-run setup's account; SYSTEM and Administrators are the allowed owners."""
    from sentinel.platform import winacl
    from sentinel.winsvc.__main__ import foreign_owners

    d = tmp_path / "data"
    (d / "2026-11-12").mkdir(parents=True)
    (d / "sentinel.db").write_bytes(b"x")
    count, example = foreign_owners(d, {winacl.SID_SYSTEM, winacl.SID_ADMINISTRATORS})
    assert count == 3 and winacl.current_user_sid() in example
    assert foreign_owners(d, {winacl.current_user_sid()}) == (0, "")


@ON_WINDOWS
def test_the_install_stops_when_an_owner_could_not_be_set(tmp_path: Path) -> None:
    """icacls /setowner /T /C exits 0 even when it set no owner (tried unelevated: "Failed processing 4 files",
    exit 0), so the plan checks the owners afterwards."""
    from sentinel.platform import winacl
    from sentinel.winsvc.__main__ import _ACTIONS
    from sentinel.winsvc.commands import restrict_dir_steps

    d = tmp_path / "status"
    (d / "requests").mkdir(parents=True)
    (d / "requests" / "swap.request").write_bytes(b"")             # an operator's request: not looked at
    check = restrict_dir_steps(d, winacl.service_sid("SentinelRecorder"))[-1]
    assert check.action == "check_owners"
    with pytest.raises(RuntimeError, match="still owned by another account"):
        _ACTIONS["check_owners"](**check.params)                    # this account owns the folders it made
    _ACTIONS["check_owners"](**{**check.params, "allowed": [*check.params["allowed"], winacl.current_user_sid()]})


# ---------------------------------------------------------------------- updates
def _users_may_change(folder: Path) -> None:
    """What a folder directly under C:\\ allows (Authenticated Users may create and change), on a test folder."""
    import subprocess

    cp = subprocess.run(["icacls", str(folder), "/grant", "*S-1-5-32-545:(OI)(CI)M"], capture_output=True, text=True)
    assert cp.returncode == 0, cp.stdout + cp.stderr


def _others_may_write(path: Path) -> list[str]:
    from sentinel.platform import winacl
    from sentinel.winsvc.codeacl import WRITE_RIGHTS

    dacl = winacl.read_dacl(path)
    return winacl.disallowed_grants(dacl, {winacl.SID_SYSTEM, winacl.SID_ADMINISTRATORS, winacl.current_user_sid()},
                                    WRITE_RIGHTS)


def _package(tmp: Path, app: Path, new: dict[str, bytes]) -> Any:
    import hashlib
    import zipfile

    from sentinel.update.apply import installed_manifest
    from sentinel.update.package import PAYLOAD_PREFIX, Package

    files = {rel: {"sha256": sha, "size": (app / rel).stat().st_size}
             for rel, sha in installed_manifest(app)["files"].items()}
    path = tmp / "u.sntu"
    with zipfile.ZipFile(path, "w") as zf:
        for rel, data in new.items():
            zf.writestr(PAYLOAD_PREFIX + rel, data)
            files[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    return Package(path, {"version": "9.9.9", "min_version": "0.0.0", "files": files}, b"", "test", "ab" * 32,
                   set(new))


@ON_WINDOWS
def test_the_staging_folder_does_not_take_the_permissions_of_the_folder_above(tmp_path: Path) -> None:
    """Review 2026-12-10: installed as C:\\Sentinel, the staged Sentinel.exe (run as administrator by the swap) could be
    replaced by any signed-in user."""
    from test_update_apply import _installed

    from sentinel.update import apply as ap

    root = tmp_path / "root"
    root.mkdir()
    _users_may_change(root)
    app = _installed(root / "Sentinel")
    staging = ap.Folders(app).staging("9.9.9")
    ap.stage(app, _package(tmp_path, app, {"_internal/new.pyd": b"new"}), staging)
    for p in (staging, staging / "Sentinel.exe", staging / "_internal" / "new.pyd"):
        assert _others_may_write(p) == [], p
    from sentinel.platform import winacl

    assert winacl.read_dacl(staging).protected                  # nothing inherited from the folder above


@ON_WINDOWS
def test_the_work_folder_is_made_again_when_others_may_change_it(tmp_path: Path) -> None:
    from sentinel.update import apply as ap

    folders = ap.Folders(tmp_path / "root" / "Sentinel")
    folders.work.mkdir(parents=True)
    _users_may_change(folders.work)
    (folders.work / "pending.json").write_text("{}", "utf-8")
    assert _others_may_write(folders.work)
    ap.prepare_work(folders)
    assert _others_may_write(folders.work) == [] and not (folders.work / "pending.json").exists()
    ap.prepare_work(folders)                                     # now private: left as it is
    assert folders.work.is_dir()


@ON_WINDOWS
def test_an_update_is_refused_when_others_may_change_the_folder_above_the_program(tmp_path: Path, monkeypatch,
                                                                                  capsys) -> None:
    import argparse

    from test_update_apply import _installed

    from sentinel.update import apply as ap
    from sentinel.update import cli as ucli

    root = tmp_path / "root"
    root.mkdir()
    _users_may_change(root)
    app = _installed(root / "Sentinel")
    assert any(str(root) in p and "S-1-5-32-545" in p for p in ap.location_problems(ap.Folders(app)))
    read: list[str] = []
    monkeypatch.setattr(ucli, "_app", lambda: app)
    monkeypatch.setattr(ucli, "_is_admin", lambda: True)
    monkeypatch.setattr(ucli, "_pause", lambda: None)
    monkeypatch.setattr(ucli, "read_package", lambda *a, **k: read.append("read") or (_ for _ in ()).throw(
        ucli.UpdateRefused("stop", "stopped here (test)")))
    args = argparse.Namespace(file=str(tmp_path / "u.sntu"), config=None, yes=True, window_pid=None)
    assert ucli.cmd_apply(args) == ucli.EXIT_REFUSED and read == []
    assert "nothing was changed" in capsys.readouterr().out
    args.unprotected_folder_ok = True                            # an administrator's test bench
    ucli.cmd_apply(args)
    assert read == ["read"] and "WARNING" in capsys.readouterr().out
    assert ucli.build_parser().parse_args(["rollback", "--unprotected-folder-ok"]).unprotected_folder_ok


def test_the_check_after_the_swap_refuses_planted_program_files(tmp_path: Path) -> None:
    """The reviewer's experiment (cr_privileged/extra_file_check.py): a planted version.dll and _internal/planted.pth
    passed 'update finish' (outcome "updated")."""
    import argparse

    from test_update_apply import _installed, _pending

    from sentinel.update import apply as ap
    from sentinel.update import cli as ucli

    app = _installed(tmp_path / "Sentinel")
    (app / "sentinel.toml").write_text("# a technician's settings\n", "utf-8")    # carried over as before
    assert ucli.cmd_finish(argparse.Namespace(state=str(_pending(app, None)))) == 0
    (app / "version.dll").write_bytes(b"planted DLL next to Sentinel.exe")
    (app / "_internal" / "planted.pth").write_text("import os\n", "utf-8")
    assert ap.unlisted_code(app, ap.installed_manifest(app)["files"]) == ["_internal/planted.pth", "version.dll"]
    assert ucli.cmd_finish(argparse.Namespace(state=str(_pending(app, None)))) != 0
    with pytest.raises(ap.UpdateRefused, match="could run as program code"):
        ap.stage(app, _package(tmp_path, app, {}), ap.Folders(app).staging("9.9.9"))


def test_recover_finds_the_program_folder_and_does_nothing_when_it_is_there(tmp_path: Path, monkeypatch,
                                                                           capsys) -> None:
    import argparse

    from sentinel.update import cli as ucli

    assert ucli.recover_target(Path(r"C:\X\Sentinel.previous")) == Path(r"C:\X\Sentinel")
    assert ucli.recover_target(Path(r"C:\X\Sentinel.swap-hold")) == Path(r"C:\X\Sentinel")
    assert ucli.recover_target(Path(r"C:\X\Sentinel")) is None
    app = tmp_path / "Sentinel"
    app.mkdir()
    monkeypatch.setattr(ucli.sys, "platform", "win32")
    monkeypatch.setattr(ucli, "_app", lambda: tmp_path / "Sentinel.previous")
    monkeypatch.setattr(ucli, "launch_finisher", lambda *_a: pytest.fail("nothing to recover"))
    assert ucli.main(["recover", "--yes"]) == ucli.EXIT_REFUSED
    assert "nothing to recover" in capsys.readouterr().out


@ON_WINDOWS
def test_recovery_puts_the_earlier_version_back_after_a_power_loss_mid_swap(tmp_path: Path) -> None:
    """Review 2026-12-10: a power loss between 'Sentinel' -> 'Sentinel.previous' and 'Sentinel.swap-hold' ->
    'Sentinel' left no program folder, and nothing recovered it. The state the finisher leaves there, run for real
    in Windows PowerShell (the stand-in Sentinel.exe cannot start, so no service is asked to start)."""
    import os
    import subprocess
    from dataclasses import asdict

    from test_update_apply import _installed

    from sentinel.update import apply as ap

    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not ps.is_file():
        pytest.skip("no Windows PowerShell")
    folders = ap.Folders(tmp_path / "Sentinel")
    _installed(folders.previous, version="0.3.0")                   # the version that was installed
    _installed(tmp_path / "Sentinel.previous-old", version="0.2.9")  # the one kept before it
    _installed(tmp_path / "Sentinel.swap-hold", version="9.9.9")     # the new one, never checked
    pending = ap.Pending("update", "0.3.0", "9.9.9", str(folders.app), str(folders.staging("9.9.9")),
                         str(folders.previous), None, asdict(ap.RecordingState()))
    pending.write(folders.state)
    script = folders.work / "recover.ps1"
    script.write_text(ap.recovery_script(folders, pending, None), encoding="utf-8-sig")
    r = subprocess.run([str(ps), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert ap.folder_version(folders.app) == "0.3.0" and ap.folder_version(folders.previous) == "0.2.9"
    assert ap.folder_version(tmp_path / "Sentinel.swap-hold") == "9.9.9"
    assert not folders.state.exists() and not script.exists()


# ---------------------------------------------------------------------- other open findings in this area
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_nan_and_infinite_numbers_are_refused_in_the_settings(tmp_path: Path, value: float) -> None:
    """Listed open since review 2026-11-12 (#131): critical_free_gb = nan made the low-space check never fire."""
    d = base_config_dict(tmp_path)
    d["storage"]["critical_free_gb"] = value
    with pytest.raises(ConfigError, match="finite"):
        load_config_dict(d, base_dir=tmp_path)


def test_the_archive_service_refuses_program_files_others_may_change(tmp_path: Path) -> None:
    """Listed open since review 2026-11-12 (#172): the archive copy service had no program-file write check."""
    from gui_support import write_toml

    from sentinel.winsvc.__main__ import run_archive_in_host

    d = base_config_dict(tmp_path, archive={"enabled": True})
    events: list[str] = []
    made: list[Any] = []
    rc = run_archive_in_host(SimpleNamespace(), str(write_toml(tmp_path / "c.toml", d)),
                             worker_factory=lambda c: made.append(c), event_log=events.append,
                             code_check=lambda *_a: [r"C:\Sentinel\_internal is writable by Users"])
    assert rc == 2 and not made and any("non-administrators" in e for e in events)


def test_a_run_cut_off_after_the_log_was_set_aside_but_before_it_was_emptied_leaves_it_whole(
        tmp_path: Path, monkeypatch) -> None:
    """Between the rename of the set-aside folder and the emptying: the log in use is whole; only its fingerprint
    file has moved (docs/branches/req-operator-gui.md 13.2)."""
    cfg, db, _ = _site(tmp_path)

    def cut(*_a: Any) -> None:
        raise KeyboardInterrupt("power lost here (simulated)")

    with monkeypatch.context() as m:
        m.setattr(newlog, "_write_pending", cut)
        with pytest.raises(KeyboardInterrupt):
            _run(tmp_path, cfg)
    assert db.stat().st_size > 0 and not (cfg.data_path / lc.ANCHOR_LOG_NAME).exists()
    _recorder_starts(db)
    assert lc.verify_ledger(db).ok
    res = _run(tmp_path, cfg)
    assert len(list((cfg.data_path / newlog.SET_ASIDE_DIR).iterdir())) == 2 and _started_entry(db)
    _recorder_starts(db)
    assert lc.verify_ledger(db).ok and res.set_aside
