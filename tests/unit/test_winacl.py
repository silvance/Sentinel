"""Windows ACL helpers: SDDL parsing (any OS) and real DACL checks / icacls round trips (Windows).

The SDDL strings below were captured on the Windows 11 development host with
``ConvertSecurityDescriptorToStringSecurityDescriptorW`` (see sentinel.platform.winacl).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from sentinel.platform import winacl
from sentinel.platform.winacl import (SID_ADMINISTRATORS, SID_SYSTEM, SID_USERS, disallowed_grants, effective_allow,
                                      parse_sddl, service_sid)

ME = "S-1-5-21-1111111111-2222222222-3333333333-1001"
# Captured: a file in a temp folder of the user profile.
SDDL_TEMP_FILE = f"O:{ME}D:(A;ID;FA;;;SY)(A;ID;FA;;;BA)(A;ID;FA;;;OW)"
# Captured: the same file after `icacls <file> /grant *S-1-5-32-545:(R)`.
SDDL_TEMP_FILE_USERS_READ = f"O:{ME}D:AI(A;;FR;;;BU)(A;ID;FA;;;SY)(A;ID;FA;;;BA)(A;ID;FA;;;OW)"
# Captured: C:\ProgramData
SDDL_PROGRAMDATA = ("O:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICIIO;GA;;;CO)(A;OICI;0x1200a9;;;BU)"
                    "(A;CI;DCLCRPCR;;;BU)")
# Captured: per-user Python install (python.exe)
SDDL_USER_PYTHON = f"O:{ME}D:AI(A;ID;FA;;;SY)(A;ID;FA;;;BA)(A;ID;FA;;;{ME})"

ON_WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows security APIs")


def test_service_sid_matches_sc_showsid() -> None:
    # `sc.exe showsid SentinelRecorder` on the development host printed exactly this SID.
    assert service_sid("SentinelRecorder") == "S-1-5-80-3978339998-2545952871-631246257-1716324596-627421672"
    assert service_sid("sentinelrecorder") == service_sid("SentinelRecorder")  # case-insensitive by design


def test_parse_sddl_abbreviations_and_rights() -> None:
    d = parse_sddl(SDDL_PROGRAMDATA)
    assert d.present and not d.null and d.protected and d.owner == SID_SYSTEM
    assert [a.sid for a in d.aces] == [SID_SYSTEM, SID_ADMINISTRATORS, "S-1-3-0", SID_USERS, SID_USERS]
    assert d.aces[2].inherit_only and not d.aces[0].inherit_only
    assert d.aces[3].mask == 0x1200A9
    assert d.aces[4].mask == 0x2 | 0x4 | 0x10 | 0x100


def test_owner_rights_ace_is_allowed_only_when_owner_is_allowed() -> None:
    d = parse_sddl(SDDL_TEMP_FILE)
    assert disallowed_grants(d, {SID_SYSTEM, SID_ADMINISTRATORS, ME}) == []
    probs = disallowed_grants(d, {SID_SYSTEM, SID_ADMINISTRATORS})
    assert len(probs) == 1 and "owner" in probs[0]


def test_users_read_grant_is_reported() -> None:
    probs = disallowed_grants(parse_sddl(SDDL_TEMP_FILE_USERS_READ), {SID_SYSTEM, SID_ADMINISTRATORS, ME})
    assert len(probs) == 1 and SID_USERS in probs[0] and "Users" in probs[0]


def test_inherit_only_and_deny_entries_do_not_count() -> None:
    d = parse_sddl("O:BAD:P(D;;FA;;;WD)(A;OICIIO;GA;;;BU)(A;;FA;;;SY)(A;;FA;;;BA)")
    assert disallowed_grants(d, {SID_SYSTEM, SID_ADMINISTRATORS}) == []


def test_null_and_missing_dacl_are_reported() -> None:
    assert "NULL" in disallowed_grants(parse_sddl("O:BAD:NO_ACCESS_CONTROL"), {SID_SYSTEM})[0]
    assert "no access control list" in disallowed_grants(parse_sddl("O:BA"), {SID_SYSTEM})[0]


def test_unknown_rights_code_is_treated_as_full_access() -> None:
    d = parse_sddl("D:(A;;QQ;;;BU)")
    assert d.aces[0].mask & winacl.GENERIC_ALL


def test_effective_allow_for_service_readability() -> None:
    py = parse_sddl(SDDL_USER_PYTHON)
    readers = [service_sid("SentinelRecorder"), winacl.SID_SERVICE, winacl.SID_AUTHENTICATED_USERS, SID_USERS]
    assert not any(effective_allow(py, s, winacl.FILE_READ_DATA) for s in readers)
    pd = parse_sddl(SDDL_PROGRAMDATA)
    assert effective_allow(pd, SID_USERS, winacl.FILE_READ_DATA)


@ON_WINDOWS
def test_real_file_dacl_and_secret_file_problems(tmp_path: Path) -> None:
    from sentinel.platform.windows import WindowsPlatform

    f = tmp_path / "camera.secret"
    f.write_text('username = "u"\npassword = "p"\n', encoding="utf-8")
    plat = WindowsPlatform()
    assert plat.secret_file_problems(f) == []          # profile temp: user, SYSTEM, Administrators only
    cp = subprocess.run(["icacls", str(f), "/grant", "*S-1-5-32-545:(R)"], capture_output=True, text=True)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    probs = plat.secret_file_problems(f)
    assert len(probs) == 1 and SID_USERS in probs[0]


@ON_WINDOWS
def test_generated_icacls_commands_execute_and_produce_the_intended_acl(tmp_path: Path) -> None:
    """Runs the exact generated icacls argv on a temporary folder. The current user's SID stands
    in for the service SID (granting a not-yet-existing service account works the same way, but
    we must keep access to clean up). /setowner to Administrators needs elevation: NOT EXECUTED."""
    from sentinel.winsvc.commands import restrict_dir_steps, secret_file_acl_argv

    me = winacl.current_user_sid()
    d = tmp_path / "data"
    (d / "sub").mkdir(parents=True)
    child = d / "sub" / "seg.ts"
    child.write_bytes(b"x")
    subprocess.run(["icacls", str(child), "/grant", "*S-1-5-32-545:(R)"], check=True, capture_output=True)
    restrict, owner, drop, links, reset, _owner_all, _links_again, _owners = restrict_dir_steps(d, me, "M")
    assert links.action == "refuse_links"
    assert drop.action == "remove_account_aces" and drop.params == {"paths": [str(d)], "accounts": "users"}
    for step in (restrict, reset):
        assert step.argv is not None
        cp = subprocess.run(list(step.argv), capture_output=True, text=True)
        assert cp.returncode == 0, cp.stdout + cp.stderr
    top = winacl.read_dacl(d)
    assert top.protected
    assert disallowed_grants(top, {SID_SYSTEM, SID_ADMINISTRATORS, me}) == []
    assert effective_allow(top, me, winacl.FILE_WRITE_DATA)
    sub = winacl.read_dacl(child)
    assert disallowed_grants(sub, {SID_SYSTEM, SID_ADMINISTRATORS, me}) == []   # extra Users grant removed
    assert all("ID" in a.flags for a in sub.aces)                                # inherited only

    secret = tmp_path / "camera.dpapi"
    secret.write_bytes(b"x")
    cp = subprocess.run(list(secret_file_acl_argv(secret, me)), capture_output=True, text=True)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    s = winacl.read_dacl(secret)
    assert s.protected and {a.sid for a in s.aces} == {SID_SYSTEM, SID_ADMINISTRATORS, me}
    mine = [a for a in s.aces if a.sid == me][0]
    assert mine.mask & winacl.FILE_READ_DATA and not mine.mask & winacl.FILE_WRITE_DATA


# ---------------------------------------------------------------------- from design/single-executable
# (merged at integration; constants prefixed EXE_ to avoid clashing with the ones above)
# DACL of C:\ProgramData on the development host (read with GetNamedSecurityInfoW).
EXE_PROGRAMDATA = "D:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICIIO;GA;;;CO)(A;OICI;0x1200a9;;;BU)(A;CI;DCLCRPCR;;;BU)"
EXE_ME = "S-1-5-21-1-2-3-1001"


def test_rights_parsing() -> None:
    assert winacl.parse_rights("FA") == 0x1F01FF
    assert winacl.parse_rights("0x1200a9") == 0x1200A9
    assert winacl.parse_rights("DCLCRPCR") == 0x2 | 0x4 | 0x10 | 0x100
    assert winacl.parse_rights("ZZ") == 0xFFFFFFFF          # unknown => assume everything


def test_programdata_is_writable_by_users_but_read_only_ace_is_not_counted() -> None:
    assert winacl.broad_write_aces(EXE_PROGRAMDATA) == ["Users"]
    assert winacl.broad_write_aces("D:(A;OICI;0x1200a9;;;BU)") == []          # read & execute only
    assert winacl.broad_write_aces("D:(A;OICIIO;FA;;;WD)") == []              # inherit-only: not this object
    assert winacl.broad_write_aces("D:(A;;FW;;;AU)(A;;GA;;;S-1-1-0)") == ["Authenticated Users", "Everyone"]
    assert winacl.broad_write_aces("D:NO_ACCESS_CONTROL")


def test_private_sddl_has_no_foreign_trustees() -> None:
    sddl = winacl.private_sddl(EXE_ME)
    assert sddl.startswith("D:P") and winacl.foreign_trustees(sddl, EXE_ME) == []
    assert winacl.broad_write_aces(sddl) == []
    assert winacl.foreign_trustees(EXE_PROGRAMDATA, EXE_ME) == ["BU", "CO"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACLs")
def test_real_programdata_is_flagged() -> None:
    from sentinel.platform import get_platform
    assert "can be changed by Users" in get_platform().write_access_problems(Path("C:/ProgramData"))


# ---------------------------------------------------------------------- review 2026-11-12 (C-001)
def test_strip_account_aces_keeps_everything_else_verbatim() -> None:
    sddl = ("O:S-1-5-21-1-2-3-1001D:PAI(A;;FA;;;S-1-5-21-1-2-3-1001)(A;;FA;;;SY)(A;;FA;;;BA)"
            "(A;;FR;;;S-1-5-80-9-9)")
    new, removed = winacl.strip_account_aces(sddl, lambda s: s.startswith("S-1-5-21-"))
    assert new == "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;S-1-5-80-9-9)" and removed == ["S-1-5-21-1-2-3-1001"]
    # inherited entries are recomputed by Windows, never kept or dropped as explicit ones
    new, removed = winacl.strip_account_aces("D:AI(A;ID;FA;;;S-1-5-21-1-2-3-1001)(A;;FA;;;BA)", lambda s: True)
    assert new == "D:" and removed == ["S-1-5-32-544"]
    assert winacl.strip_account_aces("D:P(A;;FA;;;SY)", lambda s: False)[0] == "D:P(A;;FA;;;SY)"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACLs")
def test_a_secret_written_for_the_service_does_not_keep_the_writers_full_control(tmp_path: Path) -> None:
    """The reviewers' C-001 reproduction: the writer's own Full Control stayed after icacls /grant:r and the
    recorder service refused its credentials file. EXECUTED on this machine (no elevation needed)."""
    from sentinel.winsvc.commands import secret_file_acl_argv
    from sentinel.winsvc.credstore import write_protected_credentials

    svc = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"   # TrustedInstaller stands in
    target = tmp_path / "camera.dpapi"
    write_protected_credentials(target, "cam", "pw", acl_argv=lambda p: secret_file_acl_argv(p, svc))
    dacl = winacl.read_dacl(target)
    assert winacl.disallowed_grants(dacl, {winacl.SID_SYSTEM, winacl.SID_ADMINISTRATORS, svc}) == []
    assert winacl.current_user_sid() not in {a.sid for a in dacl.aces}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACLs")
def test_known_good_and_restored_secrets_keep_their_own_permissions(tmp_path: Path) -> None:
    """First review run, 2026-11-12: copy2 gave camera.secret.good (and a restored secret) the configuration
    folder's ACL, which grants Users read. EXECUTED on this machine."""
    from sentinel.selfcheck import write_secret_like

    me = winacl.current_user_sid()
    cfg = tmp_path / "config"
    cfg.mkdir()
    winacl.set_dacl(cfg, f"D:P(A;OICI;FA;;;{me})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)")
    secret = cfg / "camera.secret"
    winacl.write_private_file(secret, b"blob")
    good = cfg / "camera.secret.good"
    write_secret_like(good, secret.read_bytes(), secret)
    assert winacl.SID_USERS not in {a.sid for a in winacl.read_dacl(good).aces}
    assert good.read_bytes() == b"blob" and not list(cfg.glob("*.partial"))
    (cfg / "plain").write_bytes(b"x")                     # (the folder does grant Users read)
    assert winacl.SID_USERS in {a.sid for a in winacl.read_dacl(cfg / "plain").aces}
