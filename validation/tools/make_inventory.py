"""Dependency inventory and software bill of materials (SBOM) of a built Sentinel program folder.

usage: python validation/tools/make_inventory.py <program folder> <out folder> [--build-python <python.exe>]

Reads only what the build recorded (BUILD-MANIFEST.json) and the program folder itself; changes nothing.
Writes:
* `INVENTORY.md`, for people;
* `sbom.cdx.json`, a CycloneDX 1.5 JSON SBOM;
* `key-binaries.sha256`, SHA-256 of the binaries an examiner most often needs to identify.

The versions of OpenSSL (behind Python's hashlib, so behind SHA-256) and of SQLite (the recording log) are
asked of the Python that built the program (`--build-python`), because they are compiled into it and the
manifest does not list them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import uuid
from pathlib import Path

KEY = ["Sentinel.exe", "SentinelService.exe", "ffmpeg/ffmpeg.exe", "ffmpeg/ffprobe.exe", "tools/sentinel_verify.py",
       "_internal/python3.dll", "_internal/python314.dll", "_internal/libcrypto-3.dll", "_internal/libssl-3.dll",
       "_internal/sqlite3.dll", "_internal/_hashlib.pyd", "_internal/_sqlite3.pyd", "BUILD-MANIFEST.json"]


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def runtime_libs(py: str | None) -> dict[str, str]:
    if not py:
        return {}
    code = "import ssl,sqlite3,sys,zlib;print(ssl.OPENSSL_VERSION);print(sqlite3.sqlite_version);print(sys.version.split()[0]);print(zlib.ZLIB_RUNTIME_VERSION)"
    out = subprocess.run([str(Path(py).resolve()), "-I", "-c", code], capture_output=True, text=True, timeout=60).stdout.splitlines()
    return dict(zip(["openssl", "sqlite", "python", "zlib"], out)) if len(out) == 4 else {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("out")
    ap.add_argument("--build-python")
    a = ap.parse_args()
    folder, out = Path(a.folder), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    m = json.loads((folder / "BUILD-MANIFEST.json").read_text("utf-8"))
    libs = runtime_libs(a.build_python)
    ff = m.get("ffmpeg") or {}
    tl = m.get("third_party_licences") or {}
    files = m.get("files") or {}

    comps = []

    def comp(name: str, version: str, kind: str = "library", licence: str | None = None, purl: str | None = None,
             note: str | None = None, hashes: list[str] | None = None) -> None:
        c: dict = {"type": kind, "name": name, "version": version or "unknown", "bom-ref": f"{name}@{version}"}
        if licence:
            c["licenses"] = [{"expression": licence}] if " " in licence or "-or-" in licence else [{"license": {"id": licence}}]
        if purl:
            c["purl"] = purl
        if note:
            c["description"] = note
        if hashes:
            c["hashes"] = [{"alg": "SHA-256", "content": h} for h in hashes]
        comps.append(c)

    comp("FFmpeg", str(ff.get("version")), "application", str(ff.get("license") or ""), None,
         f"bundled; configuration recorded in the build manifest; commit {tl.get('ffmpeg_commit')}",
         [files[k] for k in ("ffmpeg/ffmpeg.exe",) if k in files])
    for lib in tl.get("ffmpeg_libraries") or []:
        if isinstance(lib, dict):
            comp(str(lib.get("name")), str(lib.get("version", "")), "library", str(lib.get("license") or "") or None,
                 None, "linked into the bundled FFmpeg")
    comp("Python", libs.get("python") or str(m.get("python")), "framework", "PSF-2.0", "pkg:generic/python@" +
         (libs.get("python") or str(m.get("python"))), "frozen into the program folder by PyInstaller")
    if libs.get("openssl"):
        comp("OpenSSL", libs["openssl"].split()[1] if len(libs["openssl"].split()) > 1 else libs["openssl"], "library",
             "Apache-2.0", None, "behind Python hashlib: SHA-256 of every file and of the recording-log chain")
    if libs.get("sqlite"):
        comp("SQLite", libs["sqlite"], "library", None, None, "the recording log (public domain)")
    if libs.get("zlib"):
        comp("zlib", libs["zlib"], "library", "Zlib", None, "diagnostic report archives")
    for pin in m.get("build_environment") or []:
        if "==" in pin:
            n, v = pin.split("==", 1)
            role = "build tool" if n.lower().startswith(("pyinstaller", "pip", "setuptools", "altgraph", "pefile",
                                                        "packaging", "pywin32-ctypes")) else "runtime"
            comp(n, v, "library", None, f"pkg:pypi/{n.lower()}@{v}", f"{role} (PyPI)")
    if tl.get("qt_modules"):
        comp("Qt", str((tl.get("qt_for_python") or {}).get("version") if isinstance(tl.get("qt_for_python"), dict)
                       else tl.get("qt_for_python")), "framework", "LGPL-3.0-only", None,
             "Qt modules: " + ", ".join(map(str, tl.get("qt_modules"))))

    sentinel = {"type": "application", "name": "Sentinel", "version": str(m.get("version")),
                "bom-ref": f"Sentinel@{m.get('version')}",
                "description": f"commit {m.get('git_commit')}, built {m.get('built_utc')}, "
                               f"uncommitted changes: {m.get('git_dirty')}",
                "hashes": [{"alg": "SHA-256", "content": files.get("Sentinel.exe", "")}],
                "externalReferences": [{"type": "vcs", "url": "https://github.com/silvance/Sentinel"}]}
    bom = {"bomFormat": "CycloneDX", "specVersion": "1.5",
           "serialNumber": "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"sentinel-{m.get('git_commit')}")),
           "version": 1, "metadata": {"timestamp": m.get("built_utc"), "component": sentinel,
                                      "tools": [{"name": "validation/tools/make_inventory.py"}]},
           "components": comps}
    (out / "sbom.cdx.json").write_text(json.dumps(bom, indent=1), "utf-8")

    key_lines = []
    for k in KEY:
        p = folder / k
        if p.is_file():
            h = sha(p)
            listed = files.get(k)
            key_lines.append(f"{h}  {k}" + ("" if listed in (None, h) else "   (DIFFERS FROM THE BUILD MANIFEST)"))
    (out / "key-binaries.sha256").write_text("\n".join(key_lines) + "\n", "utf-8")

    md = [f"# Sentinel {m.get('version')}: dependency inventory", "",
          "Made by `validation/tools/make_inventory.py` from the program folder's BUILD-MANIFEST.json and the files "
          "themselves.", "",
          "## The build", "",
          f"* Version {m.get('version')}, commit `{m.get('git_commit')}`, built {m.get('built_utc')}, "
          f"uncommitted changes: {m.get('git_dirty')}.",
          f"* Build host: {m.get('build_host')}. PyInstaller {m.get('pyinstaller')}. Settings: "
          f"{json.dumps(m.get('pyinstaller_settings'))}.",
          f"* {m.get('file_count')} files, {m.get('total_bytes')} bytes; every file's SHA-256 is in BUILD-MANIFEST.json "
          "(`Sentinel.exe about --verify` checks them).", "",
          "## Components", "", "| Component | Version | Licence | Role |", "|---|---|---|---|"]
    for c in comps:
        lic = (c.get("licenses") or [{}])[0]
        lic_s = lic.get("expression") or (lic.get("license") or {}).get("id") or ""
        md.append(f"| {c['name']} | {c['version']} | {lic_s} | {c.get('description', '')} |")
    md += ["", "## FFmpeg configuration (as recorded)", "", "```", str(ff.get("configuration")), "```", "",
           f"Licence check: {m.get('ffmpeg_license_status')}", "",
           "## Key binaries (SHA-256)", "", "```", *key_lines, "```", ""]
    (out / "INVENTORY.md").write_text("\n".join(md), "utf-8")
    print(f"{len(comps)} components; {len(key_lines)} key binaries; written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
