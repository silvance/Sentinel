"""Known-answer self-tests and tool identification (hardening 2026-12-11).

Every recorder start runs these before it records, and ``Sentinel.exe self-test`` runs them and more
(``sentinel.selftest_run``). They answer two questions a tool validator asks:

* **Does the arithmetic the evidence depends on still give the published answers on this computer?**
  Each check feeds a fixed input to the code Sentinel uses and compares the result with a value from a
  standard or worked out independently:
  * SHA-256: the two-block test vectors of FIPS 180-4, through ``hashlib`` and through the file-hashing path
    that seals the recordings;
  * canonical JSON: RFC 8785 number and string forms;
  * the recording log's chain entry hash: docs/07 / ledgerchain format 1;
  * Ed25519: RFC 8032 section 7.1 test 1, which checks the signatures of update files;
  * the picture hash: FFmpeg's decoded-picture SHA-256 of a black test picture, against the SHA-256 Python
    computes of the same pixels.
  A failure means the program or the computer cannot be trusted to seal evidence. The recorder then does not
  start (C-001), the way a FIPS module refuses to work after a failed power-on self-test.
* **Which tool made the recordings?** The SHA-256 of the FFmpeg and FFprobe programs actually used, compared
  with the build manifest when this is a built program. They are written into the recording log at every start
  (event ``self_test``), so each recording period names the exact binaries that made it.
* **Which Sentinel made them?** (F-PROV-1, 0.3.38.) The same event names the build: the SHA-256 of the build
  manifest (which lists the SHA-256 of every file of the build), the source commit and build time the manifest
  states, and the SHA-256 of the program file that is running, compared with the manifest. A version string
  alone does not tell two builds of one version apart.

Nothing here reads or changes recordings, settings or the network.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .hashing import sha256_file


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


# FIPS 180-4 (NIST CSRC "SHA256.pdf" example values)
_SHA256_KAT = [
    (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
    (b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
     "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"),
    (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
]

# RFC 8785 section 3.2.2.3 number forms, and a string with control characters and a non-ASCII character
_JCS_KAT: list[tuple[Any, str]] = [
    (1e21, "1e+21"), (1e-7, "1e-7"), (0.000001, "0.000001"), (-0.0, "0"), (333333333.3333333, "333333333.3333333"),
    (5.0, "5"), (2 ** 60, "1152921504606846976"),
    ({"€": 1, "\r": 2, "1": 3, "b": "x\u000fy\n"}, '{"\\r":2,"1":3,"b":"x\\u000fy\\n","€":1}'),
]

# Recording-log chain format 1: entry 0 of a log whose data is {"x": 1, "a": [1.0, "e€\n"], "n": null}.
# entry_hash = SHA-256(ASCII(64 zeros) || UTF-8(record)); worked out from the specification, not from the code.
_CHAIN_KAT_RECORD = ('{"data":{"a":[1,"e€\\n"],"n":null,"x":1},"key":null,"kind":"genesis","seq":0,'
                     '"table":null,"utc":"2026-01-01T00:00:00.000000Z","v":1}')
_CHAIN_KAT_HASH = "1a8960a76cb36349e75fa6011b6c423598ae63a8555b675d2c3ada6986187393"
# Chain format 2 (2026-12-11): the next entry, for a native sound file (docs/12 section 3.1)
_CHAIN2_KAT_RECORD = ('{"data":{"duration_s":2.5,"seq":0,"sha256":"ab"},"key":"a1","kind":"audio_sealed","seq":1,'
                      '"table":"audio_files","utc":"2026-01-01T00:00:01.000000Z","v":2}')
_CHAIN2_KAT_HASH = "a5327055a89bb8c2cb35c6953e03ad832933b3b3d569a7ad5e2f6ab3c3121a00"

# RFC 8032 section 7.1, TEST 1 (empty message)
_ED_PUBLIC = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
_ED_SIGNATURE = ("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25b"
                 "f5f0595bbe24655141438e7a100b")

# Black 16x16 yuv420p picture (limited range): Y = 16 everywhere, U = V = 128. Its SHA-256 is worked out here
# from the pixel bytes, independently of FFmpeg.
_BLACK_FRAME_SHA256 = hashlib.sha256(b"\x10" * 256 + b"\x80" * 128).hexdigest()


def _check_sha256(work_dir: Path | None = None) -> Check:
    for data, want in _SHA256_KAT:
        got = hashlib.sha256(data).hexdigest()
        if got != want:
            return Check("sha256", False, f"SHA-256 of a FIPS 180-4 test message gave {got}, expected {want}")
    # The same answer through the path that seals recordings (chunked file reading).
    with tempfile.TemporaryDirectory(prefix="sentinel-selftest-", dir=work_dir) as d:
        p = Path(d) / "kat.bin"
        p.write_bytes(_SHA256_KAT[1][0] * 100_000)            # several read chunks
        want = hashlib.sha256(_SHA256_KAT[1][0] * 100_000).hexdigest()
        got, size = sha256_file(p)
        if got != want or size != len(_SHA256_KAT[1][0]) * 100_000:
            return Check("sha256", False, f"the file-hashing path gave {got} ({size} bytes), expected {want}")
    return Check("sha256", True, "FIPS 180-4 test vectors; file-hashing path")


def _check_canonical_json() -> Check:
    from .ledgerchain import canonical_json

    for value, want in _JCS_KAT:
        got = canonical_json(value)
        if got != want:
            return Check("canonical_json", False, f"canonical form of {value!r} is {got!r}, expected {want!r}")
    return Check("canonical_json", True, "RFC 8785 number and string forms")


def _check_chain() -> Check:
    from .ledgerchain import ZERO_HASH, canonical_json, entry_hash, make_record

    rec = make_record(0, "2026-01-01T00:00:00.000000Z", "genesis", None, None,
                      canonical_json({"x": 1, "a": [1.0, "e€\n"], "n": None}))
    if rec != _CHAIN_KAT_RECORD:
        return Check("ledger_chain", False, f"chain record text is {rec!r}, expected {_CHAIN_KAT_RECORD!r}")
    got = entry_hash(ZERO_HASH, rec)
    if got != _CHAIN_KAT_HASH:
        return Check("ledger_chain", False, f"chain entry hash is {got}, expected {_CHAIN_KAT_HASH}")
    rec2 = make_record(1, "2026-01-01T00:00:01.000000Z", "audio_sealed", "audio_files", "a1",
                       canonical_json({"sha256": "ab", "seq": 0, "duration_s": 2.5}))
    if rec2 != _CHAIN2_KAT_RECORD:
        return Check("ledger_chain", False, f"chain record text is {rec2!r}, expected {_CHAIN2_KAT_RECORD!r}")
    got = entry_hash(got, rec2)
    if got != _CHAIN2_KAT_HASH:
        return Check("ledger_chain", False, f"chain entry hash is {got}, expected {_CHAIN2_KAT_HASH}")
    return Check("ledger_chain", True, "recording-log chain format 1 and 2 entry hashes")


def _check_ed25519() -> Check:
    from .update import ed25519

    pub, sig = bytes.fromhex(_ED_PUBLIC), bytes.fromhex(_ED_SIGNATURE)
    if not ed25519.verify(pub, b"", sig):
        return Check("ed25519", False, "the RFC 8032 test signature was not accepted")
    if ed25519.verify(pub, b"\x00", sig) or ed25519.verify(pub, b"", sig[:-1] + bytes([sig[-1] ^ 1])):
        return Check("ed25519", False, "a changed message or signature was accepted")
    return Check("ed25519", True, "RFC 8032 test 1; changed message and signature refused")


def _check_picture_hash(ffmpeg: str | None, work_dir: Path | None = None) -> Check:
    if not ffmpeg:
        return Check("picture_hash", False, "FFmpeg is not available")
    from .media.videohash import compute_content_hash
    from .media.probe import ProbeError

    flags = {"creationflags": 0x08000000} if sys.platform == "win32" else {}   # CREATE_NO_WINDOW
    with tempfile.TemporaryDirectory(prefix="sentinel-selftest-", dir=work_dir) as d:
        clip = Path(d) / "black.nut"
        try:
            cp = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi",
                                 "-i", "color=c=black:s=16x16:r=5:d=0.6", "-c:v", "rawvideo", "-pix_fmt", "yuv420p",
                                 "-f", "nut", str(clip)], capture_output=True, timeout=60, check=False, **flags)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return Check("picture_hash", False, f"FFmpeg could not make the test picture: {exc}")
        if cp.returncode != 0:
            return Check("picture_hash", False, "FFmpeg could not make the test picture: "
                         + cp.stderr.decode("utf-8", "replace").strip()[-200:])
        try:
            ch = compute_content_hash(clip, ffmpeg=ffmpeg, timeout=60, popen_kwargs=flags,
                                      frames_out=Path(d) / "frames.txt")
        except ProbeError as exc:
            return Check("picture_hash", False, f"FFmpeg could not hash the test picture: {exc}")
        from .media.videohash import parse_framehash

        frames = parse_framehash((Path(d) / "frames.txt").read_text("ascii"))
    want_content = hashlib.sha256("\n".join([_BLACK_FRAME_SHA256] * len(frames)).encode("ascii")).hexdigest()
    if not frames or any(f.sha256 != _BLACK_FRAME_SHA256 for f in frames) or ch.sha256 != want_content:
        return Check("picture_hash", False, f"FFmpeg's picture hash of a black test picture is "
                     f"{frames[0].sha256 if frames else 'missing'}, expected {_BLACK_FRAME_SHA256}")
    return Check("picture_hash", True, f"{len(frames)} decoded test pictures hashed as computed independently")


def known_answer_tests(ffmpeg: str | None, work_dir: Path | None = None) -> list[Check]:
    """All known-answer tests. ``ffmpeg``: the FFmpeg the recorder uses (None: the picture test fails).
    ``work_dir``: where the two tests that need files make them (the recorder passes its data folder: the system's
    temporary folder can be missing or not writable for a service account, which must not stop recording)."""
    out = []
    for fn in (lambda: _check_sha256(work_dir), _check_canonical_json, _check_chain, _check_ed25519):
        try:
            out.append(fn())
        except Exception as exc:  # noqa: BLE001 - a crash is a failed self-test, never a crash of the recorder
            name = "sha256" if fn.__name__ == "<lambda>" else fn.__name__.removeprefix("_check_")
            out.append(Check(name, False, f"{type(exc).__name__}: {exc}"))
    try:
        out.append(_check_picture_hash(ffmpeg, work_dir))
    except Exception as exc:  # noqa: BLE001
        out.append(Check("picture_hash", False, f"{type(exc).__name__}: {exc}"))
    return out


# ---------------------------------------------------------------------- tool identification
def _program_folder() -> Path | None:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return None


def _manifest(folder: Path | None) -> dict[str, Any] | None:
    if folder is None:
        return None
    try:
        doc = json.loads((folder / "BUILD-MANIFEST.json").read_text("utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def tool_identity(tools: dict[str, str | None], folder: Path | None = None,
                  manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """SHA-256 and size of each tool program, and whether it is the bundled copy listed in the build manifest.

    ``tools``: name -> path (``cfg.tools.ffmpeg`` / ``ffprobe``). A tool found on PATH is resolved to its file.
    Each entry's ``manifest`` is "matches", "DIFFERS", "not bundled" (a tool outside the program folder) or
    "no build manifest" (a source checkout)."""
    import shutil

    folder = folder if folder is not None else _program_folder()
    manifest = manifest if manifest is not None else _manifest(folder)
    listed = (manifest or {}).get("files") or {}
    out: dict[str, Any] = {}
    for name, path in tools.items():
        entry: dict[str, Any] = {"path": path}
        resolved = shutil.which(path) if path else None
        if resolved is None and path and Path(path).is_file():
            resolved = path
        if resolved is None:
            entry["problem"] = "not found"
            out[name] = entry
            continue
        p = Path(resolved).resolve()
        entry["path"] = str(p)
        try:
            entry["sha256"], entry["size_bytes"] = sha256_file(p)
        except OSError as exc:
            entry["problem"] = f"cannot be read: {exc}"
            out[name] = entry
            continue
        rel = None
        if folder is not None:
            try:
                rel = p.relative_to(folder.resolve()).as_posix()
            except ValueError:
                rel = None
        if manifest is None:
            entry["manifest"] = "no build manifest"
        elif rel is None or rel not in listed:
            entry["manifest"] = "not bundled"
        else:
            entry["manifest"] = "matches" if listed[rel] == entry["sha256"] else "DIFFERS"
        out[name] = entry
    return out


def _source_commit(root: Path) -> str | None:
    """The commit a source checkout is at, read from its ``.git`` (no program is run). None when it cannot be
    read; a built program takes the commit from its build manifest instead."""
    try:
        git = root / ".git"
        if git.is_file():                              # a worktree: "gitdir: <folder>"
            line = git.read_text("utf-8").strip()
            if not line.startswith("gitdir:"):
                return None
            git = (root / line[7:].strip()).resolve()
        head = (git / "HEAD").read_text("utf-8").strip()
        if not head.startswith("ref:"):
            return head if len(head) == 40 else None
        ref = head[4:].strip()
        common = git
        if (git / "commondir").is_file():              # a worktree keeps its branches in the main checkout
            common = (git / (git / "commondir").read_text("utf-8").strip()).resolve()
        for base in (git, common):
            if (base / ref).is_file():
                return (base / ref).read_text("utf-8").strip()[:40] or None
        for line in (common / "packed-refs").read_text("utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0][:40]
    except (OSError, ValueError):
        pass
    return None


def build_identity(folder: Path | None = None, program: Path | None = None) -> dict[str, Any]:
    """Which Sentinel is running, for the recording log (F-PROV-1).

    A built program: the SHA-256 of ``BUILD-MANIFEST.json`` (the manifest lists the SHA-256 of every file of the
    build, so its own hash names the whole build), what the manifest states (version, source commit, whether
    the source was changed, build time), and the SHA-256 of the program file that is running with ``manifest``
    "matches", "DIFFERS" or "not listed". ``manifest_state`` is "present", "missing" or "unreadable".
    A source checkout: ``frozen`` false and the commit of the checkout when it can be read."""
    from . import __version__

    frozen = bool(getattr(sys, "frozen", False))
    if folder is None and not frozen:
        return {"version": __version__, "frozen": False, "manifest_state": "source checkout",
                "git_commit": _source_commit(Path(__file__).resolve().parents[2])}
    folder = folder if folder is not None else _program_folder()
    assert folder is not None
    out: dict[str, Any] = {"version": __version__, "frozen": frozen}
    path = folder / "BUILD-MANIFEST.json"
    manifest: dict[str, Any] = {}
    try:
        raw = path.read_bytes()
        out["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
        doc = json.loads(raw.decode("utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("not an object")
        manifest = doc
        out["manifest_state"] = "present"
        out.update(manifest_version=manifest.get("version"), git_commit=manifest.get("git_commit"),
                   git_dirty=manifest.get("git_dirty"), built_utc=manifest.get("built_utc"),
                   file_count=manifest.get("file_count"))
    except FileNotFoundError:
        out["manifest_state"] = "missing"
    except (OSError, ValueError):
        out["manifest_state"] = "unreadable"
    program = program if program is not None else Path(sys.executable)
    entry: dict[str, Any] = {"name": program.name}
    try:
        p = program.resolve()
        entry["sha256"], entry["size_bytes"] = sha256_file(p)
        try:
            rel: str | None = p.relative_to(folder.resolve()).as_posix()
        except ValueError:
            rel = None
        listed = manifest.get("files") or {}
        if out["manifest_state"] != "present":
            entry["manifest"] = "no build manifest"
        elif rel is None or rel not in listed:
            entry["manifest"] = "not listed"
        else:
            entry["manifest"] = "matches" if listed[rel] == entry["sha256"] else "DIFFERS"
    except OSError as exc:
        entry["problem"] = f"cannot be read: {exc}"
    out["program"] = entry
    return out


def build_concerns(build: dict[str, Any]) -> list[str]:
    """What about :func:`build_identity` an administrator should be told (it does not stop the recorder: the
    recording log names what ran, and the update and self-test commands check the whole program folder)."""
    if not build.get("frozen"):
        return []
    out = []
    if build.get("manifest_state") != "present":
        out.append(f"the program folder's build manifest is {build.get('manifest_state')}")
    elif build.get("manifest_version") is not None and str(build["manifest_version"]) != str(build.get("version")):
        out.append(f"the build manifest is for version {build['manifest_version']}, the program is "
                   f"{build.get('version')}")
    prog = build.get("program") or {}
    if prog.get("manifest") == "DIFFERS":
        out.append(f"the running program file {prog.get('name')} differs from the build manifest")
    elif prog.get("problem"):
        out.append(f"the running program file {prog.get('name')} {prog['problem']}")
    return out


def startup_check(ffmpeg: str | None, ffprobe: str | None,
                  work_dir: Path | None = None) -> tuple[list[str], dict[str, Any]]:
    """What the recorder runs before it records: (problems that must stop it, the record for the log).

    A failed known-answer test, or a bundled FFmpeg / FFprobe that differs from the build manifest, is a
    problem. A tool outside the program folder (a source checkout, or a configured path) is identified by
    its hash but not judged."""
    checks = known_answer_tests(ffmpeg, work_dir)
    tools = tool_identity({"ffmpeg": ffmpeg, "ffprobe": ffprobe})
    problems = [f"self-test {c.name} failed: {c.detail}" for c in checks if not c.ok]
    for name, t in tools.items():
        if t.get("manifest") == "DIFFERS":
            problems.append(f"the bundled {name} differs from the build manifest ({t['path']}); install this "
                            "version again from its signed update file")
    record = {"checks": [asdict(c) for c in checks], "tools": tools, "build": build_identity(),
              "pid": os.getpid(), "frozen": bool(getattr(sys, "frozen", False))}
    return problems, record
