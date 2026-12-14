"""Shared helpers for the TC-INT / TC-LOG / TC-EXP / TC-PROV validation scripts.

Run every script FROM THE REPOSITORY ROOT with
    PYTHONPATH="src;tests;tests/unit;tests/integration"
and the project's Python (3.14). Nothing here changes product code.

Three kinds of checker are used, and the results always say which one produced a verdict:

* "sentinel"   Sentinel's own code (``python -m sentinel.ledgerchain verify`` as a separate process, the
               same code as ``Sentinel.exe ledger verify``; the archive copier's attach reconcile; the
               review exporter's records in its own log).
* "verifier"   tools/sentinel_verify.py, run as an examiner runs it: ``python -I`` (isolated: no PYTHONPATH,
               it cannot import Sentinel), its own process, ``--json``.
* "stdtools"   Windows' own tools only: PowerShell ``Get-FileHash`` / .NET SHA256 (Windows CNG), and
               ``certutil -hashfile``. Python's ``sqlite3`` module (the SQLite library) is used to READ the
               database because no sqlite3 command-line program is installed on this PC (stated in every
               result that uses it).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sqlite3
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
TOOL = REPO / "tools" / "sentinel_verify.py"
STD_CHAIN_PS1 = Path(__file__).resolve().parent / "std_chain_check.ps1"
# SENTINEL_VALIDATION_RESULTS: write a later run somewhere else, so the results of an earlier version stay as they are
RESULTS = Path(os.environ.get("SENTINEL_VALIDATION_RESULTS", str(REPO / "validation" / "results" / "integrity")))
PWSH = shutil.which("pwsh") or shutil.which("powershell")
DIST = Path(os.environ.get("SENTINEL_DIST", str(REPO.parent.parent.parent / "dist" / "Sentinel")))


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def scrub(text: str) -> str:
    """No user names or home paths in committed results (brief rule 7)."""
    home = str(Path.home())
    for h in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:
        text = text.replace(h, "<home>")
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if user and len(user) > 2:
        text = text.replace("\\" + user + "\\", "\\<user>\\").replace("/" + user + "/", "/<user>/")
    import re
    for host in {platform.node(), os.environ.get("COMPUTERNAME", "")}:
        if host and len(host) > 2:
            text = re.sub(re.escape(host), "<host>", text, flags=re.IGNORECASE)
    return text


def write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(scrub(json.dumps(doc, indent=2, sort_keys=False, default=str)) + "\n", "utf-8")


def writable(p: Path) -> None:
    os.chmod(p, stat.S_IREAD | stat.S_IWRITE)


def make_tree_writable(root: Path) -> None:
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            try:
                writable(Path(dp) / f)
            except OSError:
                pass


def copytree(src: Path, dst: Path) -> Path:
    if dst.exists():
        make_tree_writable(dst)
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    make_tree_writable(dst)
    return dst


def flip_bit(p: Path, at: int = 1000, bit: int = 0) -> None:
    writable(p)
    with open(p, "r+b") as fh:
        fh.seek(at)
        b = fh.read(1)
        fh.seek(at)
        fh.write(bytes([b[0] ^ (1 << bit)]))


def same_size_change(p: Path, at: int = 2000, n: int = 188) -> None:
    """Overwrite n bytes in place with different bytes: size unchanged."""
    writable(p)
    with open(p, "r+b") as fh:
        fh.seek(at)
        old = fh.read(n)
        fh.seek(at)
        fh.write(bytes((x ^ 0x5A) for x in old))


# ------------------------------------------------------------------------------------------- standard tools
def ps(script: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    assert PWSH, "PowerShell not found"
    return subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          text=True, timeout=timeout, encoding="utf-8", errors="replace")


def get_filehash_many(paths: list[Path]) -> dict[str, str]:
    """SHA-256 of each file by PowerShell Get-FileHash (Windows CNG through .NET), lowercase."""
    if not paths:
        return {}
    lst = Path(os.environ.get("TEMP", ".")) / f"gfh_{os.getpid()}.txt"
    lst.write_text("\n".join(str(p) for p in paths), "utf-8")
    cp = ps("$ErrorActionPreference='Stop'; Get-Content -LiteralPath '%s' -Encoding utf8 | ForEach-Object { "
            "$h = Get-FileHash -LiteralPath $_ -Algorithm SHA256; $h.Hash.ToLower() + '|' + $h.Path }" % lst)
    lst.unlink(missing_ok=True)
    if cp.returncode != 0:
        raise RuntimeError(cp.stderr)
    out = {}
    for ln in cp.stdout.splitlines():
        if "|" in ln:
            h, p = ln.split("|", 1)
            out[str(Path(p).resolve())] = h
    return out


def certutil_sha256(p: Path) -> str:
    cp = subprocess.run(["certutil", "-hashfile", str(p), "SHA256"], capture_output=True, text=True,
                        timeout=300, errors="replace")
    if cp.returncode != 0:
        raise RuntimeError(cp.stdout + cp.stderr)
    lines = [ln.strip().replace(" ", "") for ln in cp.stdout.splitlines()]
    return next(ln.lower() for ln in lines if len(ln) == 64 and all(c in "0123456789abcdefABCDEF" for c in ln))


def std_chain(db: Path, anchors_from: list[Path] | None = None, spool: Path | None = None) -> dict[str, Any]:
    """The examiner's standard-tools chain procedure (std_chain_check.ps1): Python sqlite3 reads the rows,
    PowerShell/.NET hashes them. Returns the JSON the script prints."""
    args = [PWSH, "-NoProfile", "-NonInteractive", "-File", str(STD_CHAIN_PS1), "-Database", str(db),
            "-Python", sys.executable]
    if anchors_from:
        args += ["-AnchorsFrom", ";".join(str(a) for a in anchors_from)]
    if spool is not None:
        args += ["-Spool", str(spool)]
    cp = subprocess.run(args, capture_output=True, text=True, timeout=1200, encoding="utf-8", errors="replace")
    try:
        doc = json.loads(cp.stdout[cp.stdout.index("{"):])
    except ValueError:
        return {"verdict": "ERROR", "exit": cp.returncode, "stdout": cp.stdout[-2000:], "stderr": cp.stderr[-2000:]}
    doc["exit"] = cp.returncode
    return doc


# ------------------------------------------------------------------------------------------- verifier
def verifier(*args: Any, timeout: int = 900) -> dict[str, Any]:
    cp = subprocess.run([sys.executable, "-I", str(TOOL), *map(str, args), "--json"], capture_output=True,
                        timeout=timeout, cwd=str(TOOL.parent))
    try:
        doc = json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        doc = {"stdout": cp.stdout.decode("utf-8", "replace")[-2000:], "stderr": cp.stderr.decode("utf-8", "replace")}
    doc["exit"] = cp.returncode
    doc["result"] = {0: "CONSISTENT", 1: "ALTERED", 2: "NOT CONFIRMED"}.get(cp.returncode, "ERROR")
    return doc


def vsum(doc: dict[str, Any]) -> dict[str, Any]:
    """Short form of a verifier report for the results files."""
    return {"result": doc.get("result"), "exit": doc.get("exit"),
            "problems": sorted({p["code"] for p in doc.get("problems", [])}),
            "not_checked": sorted({p["code"] for p in doc.get("not_checked", [])}),
            "first_problem": (doc.get("first_problem") or {}).get("code"),
            "first_position": (doc.get("first_problem") or {}).get("position"),
            "problem_paths": sorted({str(p.get("path")) for p in doc.get("problems", []) if p.get("path")})[:20]}


# ------------------------------------------------------------------------------------------- Sentinel
def write_config(cfg_dict: dict[str, Any], path: Path) -> Path:
    out = []
    for sec, vals in cfg_dict.items():
        out.append(f"[{sec}]")
        for k, v in vals.items():
            if isinstance(v, bool):
                out.append(f"{k} = {'true' if v else 'false'}")
            elif isinstance(v, (int, float)):
                out.append(f"{k} = {v}")
            else:
                out.append(f"{k} = {json.dumps(str(v))}")
        out.append("")
    path.write_text("\n".join(out), "utf-8")
    return path


def sentinel_ledger_cli(config: Path, anchors_from: list[Path] | None = None, expect: list[str] | None = None,
                        no_local: bool = False, check_files: bool = False) -> dict[str, Any]:
    """``python -m sentinel.ledgerchain verify`` (the code of ``Sentinel.exe ledger verify``), its own process."""
    args = [sys.executable, "-m", "sentinel.ledgerchain", "verify", "--config", str(config), "--json"]
    for a in anchors_from or []:
        args += ["--anchors-from", str(a)]
    for e in expect or []:
        args += ["--expect-head", e]
    if no_local:
        args.append("--no-local-anchors")
    if check_files:
        args.append("--check-files")
    env = dict(os.environ, PYTHONPATH=str(REPO / "src"))
    cp = subprocess.run(args, capture_output=True, timeout=900, env=env, cwd=str(REPO))
    text = cp.stdout.decode("utf-8", "replace")
    try:
        doc = json.loads(text[text.index("\n{") + 1:] if not text.startswith("{") else text)
    except ValueError:
        doc = {"stdout": text[-2000:], "stderr": cp.stderr.decode("utf-8", "replace")[-2000:]}
    doc["exit"] = cp.returncode
    doc["result"] = {0: "INTACT", 1: "ALTERED", 2: "NOT CONFIRMED", 3: "INTACT WITH PROTECTION GAPS"}.get(
        cp.returncode, "ERROR")
    return doc


def ssum(doc: dict[str, Any]) -> dict[str, Any]:
    f = doc.get("findings") or []
    u = doc.get("not_checked") or []
    g = doc.get("protection_gaps") or []
    first = doc.get("first_problem") or {}
    out = {"result": doc.get("result"), "exit": doc.get("exit"),
           "findings": sorted({x.get("code") for x in f}), "not_checked": sorted({x.get("code") for x in u}),
           "protection_gaps": sorted({x.get("code") for x in g}),
           "first_problem": first.get("code"), "first_position": first.get("position")}
    if "stderr" in doc:
        out["stderr"] = doc["stderr"][-500:]
    return out


def env_record() -> dict[str, Any]:
    """OS, Python, SQLite library, FFmpeg versions and SHA-256 of the binaries used."""
    out: dict[str, Any] = {"date_utc": now_utc(), "os": platform.platform(), "python": sys.version.split()[0],
                           "sqlite_library": sqlite3.sqlite_version, "openssl": __import__("ssl").OPENSSL_VERSION}
    try:
        cp = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True)
        out["repo_commit"] = cp.stdout.strip()
    except OSError:
        pass
    tools = {}
    for name, p in (("ffmpeg_path", shutil.which("ffmpeg")), ("ffprobe_path", shutil.which("ffprobe")),
                    ("ffmpeg_bundled", str(DIST / "ffmpeg" / "ffmpeg.exe")),
                    ("ffprobe_bundled", str(DIST / "ffmpeg" / "ffprobe.exe"))):
        if p and Path(p).is_file():
            v = subprocess.run([p, "-version"], capture_output=True, text=True, errors="replace").stdout.splitlines()
            tools[name] = {"version": v[0] if v else None, "sha256": hashlib.sha256(Path(p).read_bytes()).hexdigest(),
                           "where": "PATH" if "path" in name else "dist/Sentinel/ffmpeg (0.3.32 build)"}
    out["tools"] = tools
    out["pwsh"] = ps("$PSVersionTable.PSVersion.ToString()").stdout.strip() if PWSH else None
    return out


def verdict(ok: bool) -> str:
    return "PASS" if ok else "FAIL"
