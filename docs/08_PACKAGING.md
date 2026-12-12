# 08 — Packaging: one click-to-run program (U9)

Status: implemented on branch `design/single-executable`; Windows build **built and tested on the
development host**; Linux build **built and tested under WSL (Fedora 43)**, not on a real Linux
desktop. Nothing here claims forensic validation.

Requirement U9 (owner): *"a single executable. You can toss all dependencies in a folder
alongside it, but it needs to be incredibly user friendly in the 'just click this one program'
area."* Fully Windows-compatible; Linux needs a very simple executable option.

## 1. What the operator gets

```
Sentinel\                      copy this whole folder (e.g. to C:\Program Files\Sentinel)
    Sentinel.exe               <- the one program anyone starts (double-click)
    READ-ME-FIRST.txt          plain-language instructions
    Sentinel User Guide.pdf    the guide for the people who use it (0.3.23; docs/user-guide/README.md says
                               how it is made and what keeps it up to date; Help > User guide opens it)
    _internal\                 Python runtime + Sentinel code (PyInstaller one-folder)
    ffmpeg\ffmpeg.exe          bundled FFmpeg / FFprobe, used before anything on PATH
    ffmpeg\ffprobe.exe
    ffmpeg\LICENSE.txt ...     FFmpeg licence text, build readme, FFMPEG-LICENCE-NOTE.txt
    licences\                  LGPL/GPL texts, THIRD-PARTY-NOTICES.txt, SOURCE-OFFER.txt, third-party\ (§8.7)
    tools\sentinel_verify.py   the independent verifier for examiners (docs/13); runs with any Python 3.8+,
                               not by Sentinel itself; listed in BUILD-MANIFEST.json like every other file
    BUILD-MANIFEST.json        what was built, from which commit, with SHA-256 of every file
    SHA256SUMS.txt             the same hashes in `sha256sum -c` format
```

Double-clicking `Sentinel.exe`:

1. **Not set up yet** → the screen shows `Error C-002: This computer has not been set up for
   recording yet. Setup must be done by the installing technician. Contact technical support.`
   Only someone who types `SETUP` continues to the technician questions (§4).
2. **Set up, recorder not running** → starts the recorder as a background process with no
   window (§5) and waits until the recorder's own status heartbeat confirms it.
3. **Always** → shows the recorder's *measured* status as the large banner already used by the
   `status` command (`RECORDING NORMALLY`, or the error code and fixed message), refreshed every
   2 s, with "Recording continues in the background when this window is closed."

The launcher never stops recording, and closing its window has no effect on the recorder (U6).

## 2. Packaging options compared (design choice)

| Option | Startup | Antivirus / SmartScreen | Reproducible / offline | Code signing | Fit with a Windows service | Verdict |
|---|---|---|---|---|---|---|
| **PyInstaller one-folder** (chosen) | Measured 0.32 s warm, 1.3 s first run after build | No self-extraction, no UPX; ordinary exe + DLLs. Lowest false-positive profile of the PyInstaller modes | Two builds on one machine: all bundled files identical except BUILD-MANIFEST.json timestamps (§7); builds offline from a wheel folder | Sign `Sentinel.exe` (and optionally every PE in `_internal\`) in place | Same exe can be the service host; one process, real PID | **Chosen** |
| PyInstaller one-file | Unpacks ~20 MB (plus 444 MB FFmpeg if bundled inside) to `%TEMP%` on **every** start | Self-extracting bootloaders are a well-known AV heuristic trigger; temp-dir writes of executables | Same as above | Signing covers the outer file only; extracted DLLs unsigned | Two processes (bootloader parent + child): signals, job objects, PIDs and the single-instance lock become indirect; temp folder cleanup on hard kill | Rejected |
| Nuitka standalone/one-file | Faster Python start (irrelevant: the recorder is I/O bound and runs for days) | Compiled binaries have also drawn AV false positives; one-file mode has the same extraction issue | Needs a C compiler toolchain (MSVC or a downloaded MinGW) on the build machine; longer, compiler-dependent builds | Fine | Fine in standalone mode | Rejected: heavier toolchain, no benefit for this workload |
| Embeddable Python zip + native launcher | Fast | Clean (signed python.exe from python.org) | Very transparent | Needs our own signed launcher stub (C) | Fine | Viable fallback; rejected for now because it needs a compiled launcher and hand-maintained dependency copying that PyInstaller already does |
| MSI/installer only | — | — | — | — | — | Complementary, not an alternative: an installer can later wrap the one-folder output (Program Files + service registration). Not built here. |

Why the folder is acceptable: U9 explicitly allows dependencies "in a folder alongside it". The
operator still sees and starts exactly one program.

## 3. Resolution rules (`src/sentinel/paths.py`, unit-tested in `tests/unit/test_paths_tools.py`)

**FFmpeg / FFprobe.** `[tools] ffmpeg/ffprobe` in the configuration always win. When not set, a
*frozen* build **always** uses `<app>\ffmpeg\ffmpeg.exe` / `ffprobe.exe` (`<app>/ffmpeg/ffmpeg` on
Linux); if that file is missing the recorder and the launcher refuse to start (C-001) — there is
no fallback to PATH. A source checkout searches only the *absolute* directories on PATH itself
(never the current directory or relative PATH entries, unlike `shutil.which` on Windows). Every
tool path handed to the recorder is absolute (configured relative paths are resolved against
the configuration folder). The recorder changes its working directory to
`%SystemRoot%\System32` (`/` on Linux) before recording, and the launcher starts it there, so
neither it nor FFmpeg ever runs from a user-writable folder.

**Configuration file**, first that exists:
1. `--config FILE` (returned even if missing, so the named file is reported as missing);
2. per-machine file (table below) — nothing a user can set or create outranks it;
3. `<app>\sentinel.toml` — frozen builds only: a folder a technician pre-configured ("portable");
4. `%SENTINEL_CONFIG%` / `$SENTINEL_CONFIG` (development convenience; skipped if missing);
5. Linux without root only: the per-user file.

**Refusal of changeable locations** (`src/sentinel/install_check.py`, run by
`service.run_recorder`, by the launcher before it starts anything, and reported by
`check-config`): the configuration file and folder, the credentials file and folder, the FFmpeg
programs and their folder, and the spool/data/log folders (or, if not created yet, their nearest
existing parent) must not be changeable by Everyone, Authenticated Users, Users, Interactive,
Guests, Anonymous or Power Users (Windows: evaluated from the DACL read with
`GetNamedSecurityInfoW`; an unreadable ACL counts as a problem) — on Linux: not world-writable,
not group-writable unless group root, owned by root or the recorder's account. `%ProgramData%`
itself fails this check (standard users may create files and folders in it), so a hand-written
configuration whose folders are plain sub-folders of `%ProgramData%` is refused until they are
protected (run setup, or restrict them). Consequence for technicians: an FFmpeg configured in a
folder like `C:\ffmpeg\bin` (which inherits "Authenticated Users: Modify" from `C:\`) is refused.

**Default locations** (used by first-run setup, and when `[storage]` keys are omitted):

| Platform | Configuration and camera credentials | Recordings (spool), ledger + status (data), logs |
|---|---|---|
| Windows | `%ProgramData%\Sentinel\config\sentinel.toml`, `...\config\camera.secret` (DPAPI content; integration: same layout as the Windows service) | `%ProgramData%\Sentinel\spool`, `\data`, `\logs`, `\status` (status_dir) |
| Linux as root (systemd) | `/etc/sentinel/sentinel.toml`, `/etc/sentinel/camera.secret` | `/var/lib/sentinel/spool`, `/var/lib/sentinel/data`, `/var/log/sentinel` |
| Linux as a user | `$XDG_CONFIG_HOME/sentinel/` (default `~/.config/sentinel/`) | `$XDG_DATA_HOME/sentinel/spool|data|logs` (default `~/.local/share/sentinel/`) |

`Sentinel.exe about` prints the resolved folders, tools and configuration file. First-run setup
always writes the storage folders explicitly into the configuration, so the evidence location
is visible in the file and in diagnostic reports.

Edit to `config.py`: only `load_config_dict` changed — omitted `[tools]`/`[storage]` keys are
filled from the rules above; the `[storage]` section is no longer mandatory. All validation is
unchanged.

## 4. First-run setup (technician)

`Sentinel.exe setup` (or `SETUP` on the C-002 screen) asks only what the installing technician
knows: camera IP address or host name; the camera's stream path *from its documentation* (never
guessed — docs/02 risk A1); the stream port (default 554); the camera account user name and
password (hidden input); a camera label; the display time zone (IANA name, validated); the folder
for recordings (default `%ProgramData%\Sentinel`). Each answer is validated and re-asked when
wrong; the complete configuration is then validated by `sentinel.config` before anything is
written. Everything else keeps the tested defaults (one-hour files since 0.3.5, audio excluded, …),
except that archive copying and local retention are written ON (owner decision 2026-11-10,
docs/branches/design-local-retention.md §7); the file's header says how to switch retention off.

* An existing configuration is never overwritten silently: `setup --force` moves it to
  `sentinel.toml.<UTC>.bak` first (the recorder also audits configuration changes).
* Folders: before anything is written, setup creates the configuration folder and the
  spool/data/log folders **private from creation** (`CreateDirectoryW` with a protected DACL:
  setup account, SYSTEM, Administrators, inherited by everything the recorder later creates;
  Linux `0750`). An existing folder is re-protected only if it is empty or holds nothing but
  Sentinel's own files; otherwise setup stops rather than re-permission someone else's data.
* Credentials go to `camera.secret` next to the configuration, never into it. Windows: the file
  is created by `CreateFileW` with an explicit protected DACL (setup account, SYSTEM,
  Administrators) under a temporary name, so it is never readable by others even for an instant;
  its DACL is read back and verified, then it is renamed over the target (a rename keeps the
  file's own DACL) and verified again. Linux: `O_CREAT|O_EXCL` with mode `0600`, verified, renamed.
  **Any failure aborts setup and deletes the plaintext**; the configuration is written only after
  the secret succeeded. **Interim:** the recorder has to run under the setup account (run setup
  while logged in as the account that will use Sentinel). On Windows the file's content is
  DPAPI-protected (machine scope, integration); installing the service grants its account access.
* `setup --simulated-camera tcp://127.0.0.1:8554` (hidden, developer only) writes a
  `development_source = true` configuration; every status then shows Z-001.

## 5. Recorder process, single instance, stop (`src/sentinel/launcher/control.py`, `stopsignal.py`)

* The launcher runs `Sentinel.exe recorder run --config <file>` as a separate process:
  Windows `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB` (retried
  without breakaway when a job forbids it), all standard handles to NUL, working directory =
  data folder; Linux `start_new_session=True`. A hidden console (not `DETACHED_PROCESS`) is used
  on purpose: FFmpeg/FFprobe children inherit it and never flash console windows.
* With `[archive] enabled` (deployed default) and no Windows service installed, the launcher also
  starts `Sentinel.exe archive run --config <file>` the same way, unless the archive process's
  heartbeat (`archive_status.json`, A-007 threshold) shows it already runs; the archive lock is
  never probed. `Sentinel.exe archive swap|resume|status|designate …` forwards to
  `python -m sentinel.archive`. With the service installed, `install` registers `SentinelArchive`
  as well (delayed automatic start, own virtual account; grants: spool read, data/logs modify,
  configuration read) and `uninstall` removes it.
* **Single instance** is the recorder's existing instance lock (`data\recorder.lock`); a second
  recorder exits with code 3. The launcher's "is it running?" check never touches that lock (a
  probe that takes the lock, even briefly, could make a starting recorder exit as "already
  running"): on Windows it checks whether the recorder's stop event exists; on Linux whether the
  PID in `recorder.lock` is alive and its `/proc/<pid>/cmdline` is a recorder run (PID reuse
  ruled out; without `/proc` only liveness). A recorder started without the launcher host
  (`python -m sentinel.service run`) is not seen; starting another is still safe (it exits on the
  lock, reported as running). Concurrent launchers are serialised with `data\launcher.lock`. Start is confirmed by a status heartbeat newer than the
  spawn; an early exit maps to C-001 (configuration/tools) or C-003 (anything else).
* **Graceful stop** (technician: `Sentinel.exe stop`): Windows — a named event
  `Local\SentinelRecorderStop-<hash of data folder>` created by the recorder with its token's
  default security (same account, SYSTEM, Administrators); it exists only while a recorder
  listens, so a stop can never be left armed. Linux — SIGTERM to the PID in `recorder.lock`, sent
  only after the PID check above. Both end in the
  existing graceful path: the open segment is closed and sealed as FINALIZED.
* **Interim background mode is NOT suitable for unattended deployment.** The recorder is a
  process of the logged-on user's session: it **stops when that user logs off** (and at every
  restart), it **depends on that user being logged on**, it does not start by itself at boot or
  logon, and nobody restarts it if the process exits (the recorder already retries the camera
  forever internally). Unattended operation (U8) requires the Windows service (branch
  design/windows-service) or, on Linux, the systemd unit.

### Plug-in points for the other branches (no packaging change needed)
* **Windows service** (design/windows-service) — **done at integration** (docs/INTEGRATION.md):
  * `sentinel.winsvc.control.service_control_provider` is the first entry of
    `CONTROL_PROVIDERS`. It returns a Service-Control-Manager control whenever the service is
    **installed, in any state**: `is_running` = RUNNING/START_PENDING, `start` = StartService
    (access denied → C-003, never a fallback; a service that stops again with exit 2 → C-001),
    `stop` = ControlService. If the SCM cannot be asked, it fails closed (C-003, nothing started).
    While the service is installed the launcher only shows the status from `[storage] status_dir`;
    it does not check or write the service-only data/spool/log folders.
  * Setup writes the service's layout: `%ProgramData%\Sentinel\config\sentinel.toml` and
    `config\camera.secret` with **DPAPI (machine scope) content** on Windows (the same bytes as
    `set-camera-credentials`; the format is detected by content), plus `status_dir`.
  * The service host is a **second executable in the same one-folder build**,
    `SentinelService.exe` (entry `packaging/entry_service.py` → `sentinel.winsvc.__main__:main`,
    `host` assumed when no sub-command is given), as the service branch recommended; the SCM runs
    `"SentinelService.exe" host --config <cfg>`. Added to `packaging/windows/sentinel.spec` and
    checked by `build.py`. **NOT BUILT at integration** (PyInstaller is not installed in the
    project venv; installing it would need a download).
* **Operator GUI** (req/operator-gui): append a provider to `sentinel.launcher.view.VIEW_PROVIDERS`
  returning an object with `run(status_path, camera_name, started_after, once, start_problem)`.
  PyInstaller follows the import and its PySide6 hooks collect Qt automatically; expect the
  folder to grow by roughly the size of the Qt modules used. If the GUI must not show a console,
  build a second, windowed EXE in the same `COLLECT` (spec change only, same approach).

## 6. Building (Windows)

Since 2026-11-10 the build also bundles the operator screen (PySide6-Essentials 6.11.3, from
`requirements/build.txt`, hash-pinned): `Sentinel.exe` opens it after starting the recorder; the
console banner remains the fallback (`sentinel/launcher/view.py`). Size with it: 373 MB.
Qt and PySide6 are LGPL-3.0-only. The wheels carry only Qt's commercial licence file, so the build
writes `dist/Sentinel/licences/` itself (`packaging/licences_bundle.py`): LGPL-3.0 and GPL-3.0 texts
(verbatim from gnu.org, committed in `packaging/licences/`), Python's licence (which carries the
OpenSSL/libffi/SQLite notices), the bundled packages' own licence files, `THIRD-PARTY-NOTICES.txt`,
and `SOURCE-OFFER.txt` naming the exact source archives of FFmpeg (git commit or release tag; for a
BtbN build also the build scripts and the libraries linked in), PySide6 and the Qt modules actually
in the folder, plus a three-year written offer. `--source-offer-contact "<unit, phone>"` puts the
organisation's contact in the offer (default: generic wording). The Qt DLLs **and the
PySide6/shiboken6 Python files** stay replaceable (LGPL-3.0 §4(d)(1); the spec collects those
packages as `.py` files in `_internal\` instead of sealing them inside `Sentinel.exe`, review
2026-11-10); `about --verify` would then report the changed files, which is intended.
Keep the source archives with each release: `python packaging/fetch_sources.py` downloads exactly the
versions named in the build manifest into `third_party/sources/` (git-ignored) with SHA-256s, and
collects their licence files for the next build (§8.7).

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1 -FfmpegDir <folder with ffmpeg.exe and ffprobe.exe>
```

* Creates `.venv-build` and installs `requirements/build.txt` with `--require-hashes --no-deps`
  (PyInstaller 6.22.3, hooks-contrib 2026.10, altgraph, packaging, setuptools, pefile,
  pywin32-ctypes, tzdata 2025.2). Nothing is installed system-wide.
* Before replacing `dist/Sentinel`, the build stops any program running from that folder (a test
  run of the window leaves the recorder and archive copier running there, and Windows cannot
  replace a running program's files): first `Sentinel.exe stop` (the recorder saves its current
  file), then it ends what is left, listing each one. Copies installed elsewhere (for example
  `C:\Program Files\Sentinel`) are never touched.
* `packaging/build.py` refuses an uncommitted source tree, untracked files included, and a tree
  whose git commit cannot be read (unless `--allow-dirty`, which the manifest records), inspects the given FFmpeg (`-version`: version and configure flags →
  licence class; `--enable-nonfree` builds are refused), runs PyInstaller with
  `packaging/windows/sentinel.spec` (`PYTHONHASHSEED=0`, `SOURCE_DATE_EPOCH` = commit time), copies
  FFmpeg/FFprobe unchanged (copy verified by SHA-256) plus licence/readme files, and writes
  `BUILD-MANIFEST.json` and `SHA256SUMS.txt`.
* **FFmpeg is never downloaded** by the build. The test builds used the copy installed on the
  development host (gyan.dev 9.0.1 full build, WinGet, GPL — the latest one built with
  `-AllowGplInternalUse`). The release build must bundle an LGPL FFmpeg (§8).
* Outputs: `dist\Sentinel\` and `build\` (both git-ignored). Never commit them.
* **Offline build:** once, `pip download --no-deps -r requirements/build.txt -d wheels\`
  (Windows) and with `--platform manylinux2014_x86_64 --only-binary=:all:` for Linux; then install
  with `--no-index --find-links wheels\ --require-hashes`. The base Python (python.org installer)
  and FFmpeg must also be kept in the offline kit.
* `Sentinel.exe about --verify` re-hashes every installed file against the manifest (15.5 s on
  the dev host, dominated by the 444 MB of FFmpeg).
* Base interpreter: the shipped program contains the build machine's Python (3.14.3 here). For a
  release, pin it (e.g. a specific 3.12.x/3.14.x installer, recorded in the manifest's `python`).
  `pip` inside the build venv is whatever `venv` provides (25.3 here); it does not affect output.

### Code signing and antivirus (later)
Not implemented. Recommended: Authenticode-sign `Sentinel.exe` (and, for stricter environments,
all `.exe/.dll/.pyd` in `_internal\`) with `signtool sign /fd sha256 /tr <timestamp-url> /td sha256`
**inside** `build.py` after PyInstaller and before the manifest is written (otherwise the hashes
change). FFmpeg binaries from a third party should not be re-signed by us; keep their hashes in
the manifest. Unsigned builds copied from a USB stick do not carry Mark-of-the-Web, but a ZIP
downloaded from the internet does, and Windows SmartScreen will then warn on first start.
UPX is disabled on purpose (packed executables are a common false-positive trigger).

## 7. Measured results (development host, 2026-11-09)

| Measurement | Result |
|---|---|
| Build time (PyInstaller + copy + manifest) | 13 s; 27 s including a fresh hash-checked venv install |
| Output folder | 635 files, 465.9 MB (444.4 MiB): FFmpeg 444.3 MB (`ffmpeg.exe` 222.2 MB, `ffprobe.exe` 222.0 MB), Python runtime + code 18.2 MiB in `_internal` (605 tzdata files), `Sentinel.exe` 2.4 MiB |
| Reproducibility | Two builds on one machine (fresh hash-checked venv each, commit 2439529): all bundled files identical (635/635 hashes in `SHA256SUMS.txt`); only `BUILD-MANIFEST.json` differs, by its build timestamp. Not tested across machines. |
| Startup (`Sentinel.exe about`) | 0.32 s warm (5 runs 0.31–0.39 s); 1.29 s on the first run after a fresh build; one outlier of 7.4 s observed once (assumed antivirus scan; not investigated) |
| Launcher: double-click → recorder confirmed by heartbeat | 0.74–0.75 s (`launch --once` wall time); recorder process start → first status 0.5 s |
| Frozen recorder, 30 s, simulated camera, PATH without any FFmpeg | 15 segments FINALIZED, 14 content-hashed (the last one is hashed on next start, existing behaviour); every FFmpeg command line starts with the bundled `dist\Sentinel\ffmpeg\ffmpeg.exe`; graceful stop via `Sentinel.exe stop`; final segment FINALIZED; status `STOPPED`. Separate first-run-setup run (same build, PATH without FFmpeg): `stop` took 2.2 s |
| Re-test after the QA review fixes (commit d26c67e, rebuilt) | Frozen 30 s run again: 15 segments FINALIZED with the bundled FFmpeg, PATH without FFmpeg, graceful stop; `launch --once` 1.45 s. Setup with credentials under a stand-in `%ProgramData%`: folder, `spool` and `camera.secret` show only the setup account, SYSTEM and Administrators (`icacls`), no `(I)` entries. Hidden `ffprobe.exe` → `launch` C-001 (exit 2), `check-config` "FFprobe not found (<bundled path>)". Configuration in a folder granting Users Modify → C-001, "configuration file/folder … can be changed by Users". WSL rebuild: 7 segments in 12 s, stop via verified PID; Linux unit suite 112 passed, 2 skipped. |
| Bundled FFmpeg (test builds only; GPL, now accepted only with `--allow-gpl-internal-use`) | `9.0.1-full_build-www.gyan.dev`; `ffmpeg.exe` SHA-256 `57c56e369d5b4873b4d93fc1a1d833cb7cd8bc9325c14b05c34ce60b22842d8a`; `ffprobe.exe` SHA-256 `afe05347caaabe479b3c4eae71992b6ec1e11c57266a1d665deb0f9fe9847208`; licence class GPL-3.0-or-later |

## 8. FFmpeg licensing — owner decision: ship an LGPL FFmpeg (not legal advice)

**Decision (owner, 2026-11-10): Sentinel is distributed with an LGPL build of FFmpeg.** The build
script enforces it (§8.3). The LGPL build obtained with the owner's approval and its results are
in §8.6. **No build may be distributed until it has passed §8.5 with that build.**

### 8.1 Why the current test build is not acceptable
The FFmpeg used for all tests so far (gyan.dev 9.0.1 "full", WinGet) is configured with
`--enable-gpl --enable-version3` and statically links GPL-only libraries (libx264, libx265,
libxvid, libvidstab, librubberband, frei0r, libcdio, libdavs2, libxavs2); `ffmpeg -L` reports
GPL version 3, and its README states "License: GPL v3". Distributing it would require providing
the complete corresponding source of FFmpeg *and* of every library compiled in (the README only
points to the FFmpeg commit `bf1b838f2a`; 67 `--enable-lib*` flags). Linux distribution packages
are also GPL (Fedora's `ffmpeg-free` 7.1.4 observed with `--enable-gpl`; Debian/Ubuntu packages are, to our knowledge, likewise configured with `--enable-gpl` — not checked here) and are dynamically linked.

### 8.2 What Sentinel needs from FFmpeg — all of it is LGPL code
Sentinel never encodes video (stream copy only). Everything it uses is FFmpeg's own code under
the LGPL; none of it requires `--enable-gpl` or `--enable-nonfree`:

| Use | FFmpeg components | Licence |
|---|---|---|
| Camera input | `rtsp` demuxer (+ RTP depacketisers), `tcp`/`udp` protocols; `rtsps` additionally needs a TLS library (GnuTLS LGPL-2.1+, or OpenSSL 3 / Schannel on Windows) | LGPL |
| H.264 / H.265 stream handling | `h264`/`hevc` parsers, `h264_mp4toannexb`/`hevc_mp4toannexb` bitstream filters | LGPL |
| Recording | `segment` and `mpegts` muxers, `file`/`pipe` protocols | LGPL |
| Validation (ffprobe) and content hash | `mpegts` demuxer, native `h264`/`hevc` **decoders**, `null`, `hash`/`framehash` muxers, SHA-256 from libavutil, libswscale for pixel-format conversion | LGPL |
| MP4 review copies (Phase 3) | `mp4` (mov) muxer and `mov` demuxer | LGPL |

The native `h264`/`hevc` decoders matter: content hashes (`videohash.py`) were validated with
FFmpeg's own decoders; builds that replace them (e.g. with libopenh264) are refused by the
component check. Only the *simulated camera* (a development tool, never shipped) needs the GPL
encoder libx264; the test suite therefore keeps a GPL FFmpeg on the developer's PATH for the
simulator while the recorder under test uses the LGPL candidate (§8.5).

### 8.3 What the build script enforces (`packaging/build.py`, tests `tests/unit/test_build_licence.py`)
* The licence is read from two independent sources and must agree: `ffmpeg -L` and
  `ffprobe -L` (the licence string FFmpeg's `configure` compiles in: "GNU Lesser General Public
  License … version 2.1/3", "GNU General Public License … version 2/3", or "nonfree parts
  compiled in") and the `configuration:` line of `ffmpeg -version` (`--enable-nonfree` ⇒ nonfree;
  `--enable-gpl`, `--enable-postproc` or any GPL-only library such as `--enable-libx264` ⇒ GPL;
  `--enable-version3` selects v3). Disagreement or an unrecognised `-L` text ⇒ refused.
* **Nonfree: always refused. GPL: refused** with a message pointing here, unless the builder
  passes `--allow-gpl-internal-use` (`-AllowGplInternalUse` in `build.ps1`). Then
  `BUILD-MANIFEST.json` starts with `"ffmpeg_license_status": "GPL FFMPEG - INTERNAL USE ONLY …
  must NOT be distributed"`, `ffmpeg\FFMPEG-LICENCE-NOTE.txt` says so, and `Sentinel about` prints
  it inside a row of `!` characters with "This folder must not be given to anyone outside the
  organisation."
* The components in §8.2 must be present (`-demuxers`, `-muxers`, `-decoders`, `-protocols`,
  `-bsfs`), else refused.
* `build.py --ffmpeg-dir <dir> --inspect-only` (or `build.ps1 -InspectOnly`) checks a candidate
  without building and prints the verdict.

Test basis: captured `-version`, `-L` and component lists of the local GPL build
(`tests/fixtures/ffmpeg/`); the LGPL and nonfree `-L` texts in the tests are synthetic, written
from FFmpeg's wording, because no such build is installed here — they must be confirmed against
the first real LGPL build (§8.5 step 3).

### 8.4 Which LGPL build to obtain (for the owner's approval)
Use a static build (no separate DLLs) of an FFmpeg **release** branch (7.1 or newer; the code is
tested on 9.0.1 and requires ≥ 6.0), 64-bit, LGPL variant. Options, in order of preference:

1. **Build it ourselves from the official release tarball** — `https://ffmpeg.org/releases/ffmpeg-<version>.tar.xz`
   with its `.asc` signature, verified with `gpg --verify` against the FFmpeg release signing
   key published on ffmpeg.org. Configure **without** `--enable-gpl` and `--enable-nonfree`
   (optionally `--enable-version3`), e.g.
   `--disable-shared --enable-static --disable-doc --disable-ffplay --enable-gnutls` (TLS only if
   `rtsps` is needed) and no external codec libraries. Most auditable: we hold exactly the source
   we distribute. Costs a cross-compile toolchain (MSYS2/MinGW or a Linux cross build).
2. **BtbN "FFmpeg-Builds"** (GitHub, `github.com/BtbN/FFmpeg-Builds/releases`): automated builds
   published in GPL and LGPL variants for `win64` and `linux64`; choose an asset whose name
   contains `win64-lgpl` (Windows) / `linux64-lgpl` (Linux) for a **release** branch (`n<version>`),
   not `master`/`latest` nightlies, and not the `-shared` variant unless DLLs are wanted. The
   release page lists checksums; record the asset URL and SHA-256. (Asset naming as published
   at the time of writing — confirm on the page.)
3. Not acceptable: gyan.dev "full" (GPL, §8.1) and, as published at the time of writing, gyan.dev
   "essentials" (also includes libx264/libx265 ⇒ GPL — confirm with `--inspect-only`); Linux
   distribution packages (GPL, dynamically linked).

### 8.5 How to verify a candidate and what must be re-run
1. Record where it came from (URL, release tag), its SHA-256, and for option 1 the verified
   signature and the exact `configure` command.
2. `packaging\windows\build.ps1 -FfmpegDir <dir> -InspectOnly` → must print
   `"license_status": "OK: LGPL-…"`; any refusal ends the evaluation.
3. Look at `ffmpeg -L` yourself: it must say "GNU Lesser General Public License"; compare with the
   synthetic text in `tests/unit/test_build_licence.py` and, if FFmpeg's wording differs, update
   the detector and add the real output under `tests/fixtures/ffmpeg/`.
4. **Re-run the whole test suite with the candidate as the recorder's FFmpeg**:
   `SENTINEL_TEST_TOOLS_DIR=<dir>` makes every test configuration use it, while the simulated camera
   keeps using the FFmpeg on PATH: `python -m pytest tests -q -p no:cacheprovider`. Content hashes
   carry the FFmpeg version in their method string, so expect no comparison against hashes made
   with the old build.
5. Build with it (no override flag), then run the frozen smoke test
   (`SENTINEL_FROZEN_EXE=dist\Sentinel\Sentinel.exe SENTINEL_LAUNCHER_RUN_S=30 pytest tests/integration/test_launcher_process.py -s`),
   `Sentinel about --verify`, and record the results and new folder size in the branch notes.
6. Ship the FFmpeg licence text (copied automatically if present next to the binaries) and keep
   the matching source archive (option 1: our tarball; option 2: the tagged source the build used)
   with each release, so the LGPL source offer can be honoured.

### 8.6 The LGPL build in use (obtained 2026-11-10, owner approval)
* Source: BtbN FFmpeg-Builds, release `autobuild-2026-11-10-12-39`, asset
  `ffmpeg-n9.0.2-48-gd4070a14ce-win64-lgpl-9.0.zip` (release branch 9.0, static, win64, LGPL).
* SHA-256 `3c3faf2d691c1e3038b04fda8e38dbc790a1358a9b12b6e796072c5c5f97c821`, equal to the release's
  `checksums.sha256`. Unpacked to `third_party/` (git-ignored; not committed).
* `configuration:` has `--enable-version3`, no `--enable-gpl`/`--enable-nonfree`, no GPL-only
  library; `ffmpeg -L` and `ffprobe -L` say "GNU Lesser General Public License … version 3" ⇒
  LGPL-3.0-or-later. Real outputs captured in `tests/fixtures/ffmpeg/btbn-9.0.2-lgpl.*.txt` and
  checked by `tests/unit/test_build_licence.py` (licence and required components); the synthetic
  LGPL text used before matches FFmpeg's real wording.
* Source offer: `licences/SOURCE-OFFER.txt` in the build. Sources archived 2026-11-10 by
  `packaging/fetch_sources.py` into `third_party/sources/` (FFmpeg commit d4070a14ce, BtbN scripts at
  the release tag, PySide6 6.11.3, qtbase/qtsvg/qttranslations 6.11.3; the Qt archives matched Qt's
  published md5sums). Copy that folder to the organisation's release archive; it is not on GitHub.
  The sources and notices of the libraries that BtbN links statically into `ffmpeg.exe` were
  archived on 2026-11-10 as well (all 119 archives, none missing; LAME needed `svn`, installed as
  Slik Subversion 1.14.2), and builds from then on ship their notices in `licences/third-party/`.
* Suite and build results with this FFmpeg: see docs/INTEGRATION.md ("LGPL FFmpeg").

### 8.7 Libraries inside the static FFmpeg, Qt plugins and notices (review 2026-11-10)
A static BtbN build is not "just FFmpeg": its `configuration:` line enables dozens of external
libraries that are linked into `ffmpeg.exe`/`ffprobe.exe` (libxml2, dav1d, aom, mp3lame, opus,
libssh, srt, zmq, twolame, libbluray, gmp, opencore-amr, soxr, libass, fribidi, …; LGPL, MPL-2.0,
BSD, MIT, ISC, Apache-2.0), plus the GCC/mingw-w64 runtimes. Handing the folder to another agency
therefore needs (a) the source of each of those libraries at the pinned version, available for the
offer's three years, and (b) their copyright/licence notices in the folder.

What the tooling now does:
* `licences/THIRD-PARTY-NOTICES.txt` and `SOURCE-OFFER.txt` name the libraries (from the
  configure line), the FFmpeg licence actually detected (a `--allow-gpl-internal-use` build is
  labelled GPL, internal use only), the BtbN release only for a BtbN build, and the Qt modules
  whose files are really in the folder (`qtimageformats` when its plugins are present).
* `python packaging/fetch_sources.py` (needs network; **not run at review time**) reads every
  `scripts.d/*.sh` of the archived BtbN scripts, and downloads each library pinned for the LGPL
  variant at its commit (GitHub/GitLab/googlesource tarballs; `git`/`svn` for the rest; a
  superset, since scripts for other targets are included). It copies every archive's licence
  files (top level, `LICENSES/`, and Qt's `3rdparty/` + `qt_attribution.json`) into
  `third_party/sources/notices/`. Anything it cannot fetch is listed in `SOURCES-MISSING.txt` and
  it exits 1.
* `build.py --notices-dir` (default `third_party/sources/notices`) copies those notices into
  `licences/third-party/` when they were collected for the same FFmpeg and Qt. Otherwise the
  build still completes, but prints "not ready to hand out", records
  `third_party_licences.notices_complete = false` in the manifest, and `Sentinel about` prints
  "Licence notices incomplete - do not give this folder to anyone outside the organisation".
  The same happens if `opengl32sw.dll` or a sealed (non-replaceable) PySide6 is found.
* The spec leaves out Qt files Sentinel never uses (`spec_common.EXCLUDE_BINARIES`):
  `opengl32sw.dll` (Mesa llvmpipe, MIT + LLVM) and the `qtimageformats` plugins (TIFF, WebP, ICNS,
  TGA, WBMP with bundled libtiff/libwebp). **Not yet built** with these spec changes: check after
  the next build that `_internal\PySide6\__init__.py` exists, `opengl32sw.dll` and
  `plugins\imageformats\qtiff.dll` do not, and the operator screen still opens.

Release procedure: build → `fetch_sources.py` (all sources, exit 0) → build again (notices
included, `about` without the warning) → copy `third_party/sources/` to the release archive.

The simpler alternative remains §8.4 option 1: an FFmpeg we configure ourselves with no external
libraries (Sentinel needs none of them, §8.2) has only FFmpeg's own LGPL source and notice to
honour.

Separately from copyright: H.264/HEVC are patent-encumbered formats; whether decoding them in
this deployment needs a patent licence is outside engineering scope.
### 8.8 Government use review (2026-11-10, owner request; not legal advice)

Question: does anything in the program folder restrict use by a government organisation? Checked
against the licence files of every source archive fetched for this build (`third_party/sources/
notices/`, 119 archives), the shipped `ffmpeg.exe` itself, and the Python packages in the build.

**No use restrictions found.** No component restricts who may use it or for what: no
non-commercial, research-only, anti-military, anti-surveillance or "ethical use" licence, no
Commons Clause, SSPL, BUSL or Elastic licence. Every hit for "noncommercial" is the GPL/LGPL
source-offer option (about passing on source, not about use); every "shall not be used" is the
X11-style "do not use the author's name in advertising" clause.

**Licences in the program:** Sentinel itself Apache-2.0 (`LICENSE`, owner decision 2026-11-10);
Python PSF; PySide6/Qt LGPL-3.0 (Core, Gui, Network, Svg, Widgets only); tzdata Apache-2.0;
PyInstaller bootloader under its exception; FFmpeg LGPL-3.0 (verified on the shipped binary:
`ffmpeg -L` LGPL, no `--enable-gpl`/`--enable-nonfree`, no GPL encoders or filters). The ~60
libraries linked into FFmpeg are LGPL-2.1/3, MPL-2.0, Apache-2.0, BSD, MIT, ISC, zlib or FreeType.

**Items a government legal office may ask about, and the answer:**

| Item | Where | Assessment |
|---|---|---|
| GPL texts in some archives | FFTW, zstd, mbedtls, GMP, xz, libffi | FFTW is only used by Rubber Band, which this FFmpeg disables, and is not in `ffmpeg.exe`; the others are dual-licensed (BSD/Apache/LGPL option used) or GPL only for build tools that are not shipped. |
| Indemnity clauses | Apache-2.0 §9, MPL | Apply only to someone who sells their own warranty or support on top. Using or copying the program creates no indemnity (no Anti-Deficiency Act issue). |
| State governing law / venue | MPL-1.1 (cairo, GLib), AFL (GLib), IPL-1.0 and SPL-1.0 (Qt) | cairo and GLib are dual-licensed; the LGPL option applies. IPL/SPL cover only Qt's XML test files, which are not built into the program; AFL-2.1 covers one Qt D-Bus header, and Qt D-Bus is not shipped. |
| WTFPL (not OSI-approved) | zimg | Permissive, no conditions; may need a one-line acceptance by a reviewer who works from an approved-licence list. |
| No patent grant | BSD-3-Clause-Clear (SVT-AV1, vvenc, LCEVCdec); openh264 built from source | Copyright licences do not cover codec patents. H.264/H.265 patents are pooled (Via LA, Access Advance); Cisco's openh264 patent coverage applies only to Cisco's own binaries, not this build. For a US federal user, patent claims against the government go to the Court of Federal Claims (28 U.S.C. § 1498), not to the user. Sentinel records the camera's stream as it is (no re-encoding) and decodes it only for the live view and motion detection; it never encodes H.264/H.265. |
| Credit required in documentation | FreeType, BSD-4-style advertising clauses | Met by `licences/third-party/` in the program folder. |
| Encryption (export) | OpenSSL (Python), mbedtls, libssh, SRT | Publicly available open-source code. Domestic use needs nothing; ask the organisation's export-compliance office before the laptop leaves the country. |

**Obligations that remain (they are about handing copies out, not about use):** keep
`licences/` with every copy; keep `third_party/sources/` (with `SOURCES-SHA256.txt`) for at least
three years after the last copy of a build is handed out, and honour `SOURCE-OFFER.txt`; leave
the LGPL parts replaceable (they are: Qt DLLs and the FFmpeg programs are separate files).

**Not covered by a licence review:** permission to install software on government computers or
to connect it to a government network is the organisation's own approval process (for example an
authority to operate); this review is one input to it.

## 9. Linux

**Recipe (implemented):** PyInstaller one-folder with `packaging/linux/sentinel.spec`, built
with `packaging/linux/build.sh --ffmpeg-dir <dir>` on the oldest distribution to be supported
(the output needs that glibc or newer). Output `dist/Sentinel/` with `sentinel` (the program),
`sentinel.desktop` (template) and `install-desktop-entry.sh`, which writes a per-user menu
entry (`~/.local/share/applications/sentinel.desktop`, `Terminal=true`) and a desktop copy —
"double-click Sentinel". For unattended use the systemd unit's `ExecStart` becomes
`/opt/sentinel/sentinel recorder run --config /etc/sentinel/sentinel.toml`.

* Bundle a **statically linked** Linux FFmpeg. A distribution FFmpeg is dynamically linked
  (Fedora's has 314 shared-library dependencies) and only works where those libraries exist;
  this recipe does not collect them.
* tzdata is not bundled on Linux: Python uses the system time-zone database.
* **AppImage (option, not implemented):** wrap the same `dist/Sentinel/` as `AppDir/usr/lib/sentinel`
  with an `AppRun` that `exec`s `sentinel`, the `.desktop` file and an icon, then run
  `appimagetool`. Gives a single file, but: AppImages mount via FUSE (not always available), and
  `<app>` would be the read-only mount, so a portable `sentinel.toml` next to it is impossible and
  the bundled FFmpeg path changes per run (harmless: it is resolved at start). Prefer the folder
  until a target distribution is chosen.

**Not re-run since the licences bundle and the operator screen were added (review 2026-11-10).**
Until then every Linux build failed after PyInstaller: Python's licence was looked for only in
`sys.base_prefix`, while Linux Pythons install it with the standard library
(`/usr/lib64/python3.X/LICENSE.txt`). Fixed (`licences_bundle.python_licence_candidates`, unit
tested); a Linux build with the current tree has not been executed.

**Executed under WSL (Fedora 43, Python 3.14.5, glibc 2.42, no admin), before those additions:** build from a clean clone
in 9 s (66 files, 24.4 MB with Fedora's 0.6 MB dynamically linked FFmpeg 7.1.4, GPL-3.0 class);
`about` 0.09–0.10 s; `about --verify` passed; with `PATH=/nonexistent` the frozen recorder used
the bundled FFmpeg and sealed 15 segments in ~30 s from a local H.264 test source (Fedora's
FFmpeg lacks libx264, so the source was `ffmpeg … -c:v libopenh264 … tcp://127.0.0.1:18555?listen=1`
instead of `sentinel.sim.camera`); `sentinel stop` stopped it gracefully via SIGTERM (final
segment FINALIZED, status STOPPED). Unit suite on Linux: 102 passed, 1 skipped (Windows-only).
**Not executed on Linux:** systemd, a desktop session / `.desktop` double-click,
`install-desktop-entry.sh`, a static FFmpeg build, the integration suite, Python 3.12.

## 10. Version updates from a single file (owner request 2026-11-10)

Installing a whole program folder (about 355 MB, of which FFmpeg is 252 MB) for every change is not
needed. From version **0.3.0** on, a release comes with one **update file**,
`Sentinel-update-<version>.sntu`, that moves any earlier release (from its `min_version` up) to the
new version. A code-only change is a few MB: Python code lives inside `Sentinel.exe` and
`SentinelService.exe`, and FFmpeg and Qt are carried only when they change. **0.3.0 itself must be
installed as a full folder** (older builds cannot apply updates).

**Applying (administrator):** System › Updates › *Apply update file…*, or drop the file onto
`Sentinel.exe`, or `Sentinel.exe update apply FILE`. `Sentinel.exe update info FILE` shows what a file
contains without changing anything; `update status` shows the installed and previous version and
the last result.

| Step | What happens | If it fails |
|---|---|---|
| Where | Only SYSTEM, Administrators and TrustedInstaller may change the folder that holds the program folder, the program folder and every file in it, and `<app>.previous` (hardening 2026-12-11) | Refused; nothing changed |
| Check | Signature (Ed25519, release key in `src/sentinel/update/keys.py`), product, platform, newer than installed, installed ≥ `min_version`, file list and payload consistent, paths safe | Refused; nothing changed |
| Stage | Complete new folder `<app>.update-<version>` built next to the program folder from unchanged installed files + carried files; every file hash-checked against the signed list; files someone added to the program folder (e.g. a portable `sentinel.toml`) carried over; added files that could run as program code stop the update. The folder is created private to administrators. Recording continues | Refused; staging removed |
| Stop | Recorder and archive copier stopped gracefully (services or background processes; current segment closed) | Cancelled; recording restarted |
| Swap | A PowerShell window outside the program folder waits until nothing runs from it, copies the folder's permissions, renames `<app>` → `<app>.previous` and the new folder → `<app>` | Folders put back; old version restarts recording |
| Check | The **new** version: every file matches its build manifest, no file that could run as program code is missing from it, the version matches, the settings load, FFmpeg runs, the recorder starts again | Folders swapped back; old version restarts recording and records why |
| Watch | The reopened window checks the recorder for 3 minutes (as after a settings change) | Recorder not running or settings unreadable → goes back to the previous version by itself; camera or drive problems → reported, going back offered |

Every update, rollback and failure is an `audit` event (category `software`) in the recording log,
with the versions and the update file's SHA-256, so the log shows which version recorded what.
`<app>.previous` keeps the version before; *Go back to the previous version…* (or
`Sentinel.exe update rollback`) swaps back the same way, and the newer version becomes the previous
one. Work files (state, swap script, log, last result) are in `<app>.updates`, next to the program folder.
A version that failed its check is left as `<app>.failed-<version>` for technical support (delete it
when done); the version kept from before an update is set aside and restored if the update fails.

Review 2026-11-12 (follow-up): the check waits until each restarted service reports RUNNING and is still running
5 s later (a service that stops while starting fails the check), and stops the services again before the folders
are swapped back. Every way out of the swap window removes the state file (`pending.json`) and its process-id note
(`finisher.pid`); the window shows "Updating…" only while that PowerShell window still runs. Any failure after
recording was stopped (not only a refusal) starts recording again and is written to `last_update.json`, which
PowerShell now writes without a byte-order mark.

**Who may change the update folders (hardening 2026-12-11).** Review 2026-12-10: the work and staging folders took
the permissions of the folder above the program folder. Under `C:\Program Files` only administrators may change
them. Installed as `C:\Sentinel`, any signed-in user could have replaced the staged `Sentinel.exe`, edited
`pending.json` or the swap script, or added a `version.dll`, and the swap then ran them as administrator. Now:

* `<app>.updates` and `<app>.update-<version>` are created with their own permissions (SYSTEM and Administrators
  full control, Users read and execute, nothing inherited). A `<app>.updates` left by an earlier version with other
  permissions is removed and made again (its last result and `update.log` go with it).
* `update apply`, `update rollback` and `update install` are refused, before anything is stopped, when anyone other
  than SYSTEM, Administrators and TrustedInstaller may change the folder that holds the program folder (they could
  create the folders the swap renames into), the program folder or a file in it, or `<app>.previous`; the owner
  counts too. This is the rule the service applies to its own program files at every start. The fix is to install
  under `C:\Program Files`, or to let only administrators change that folder, for example for `C:\Sentinel` placed
  in `C:\SentinelProgram`: `icacls C:\SentinelProgram /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F
  *S-1-5-32-544:(OI)(CI)F *S-1-5-32-545:(OI)(CI)RX` and `icacls C:\SentinelProgram /setowner *S-1-5-32-544 /T`.
  `--unprotected-folder-ok` lets an administrator go on anyway, with a warning, on a test bench (a scratch folder
  under a user profile is such a folder); the window and `INSTALL-FULL-FOLDER.cmd` never pass it.
* Files in the program folder that are not in its build manifest and could run as program code (`.exe`, `.dll`,
  `.pyd`, `.py`, `.pyc`, `.pth`, `.zip`, scripts, `.manifest`, `.local`, `qt.conf` and similar; `apply.CODE_SUFFIXES`)
  stop the update before staging, and fail the new version's check after the swap. A planted `version.dll` next to
  `Sentinel.exe` and a `.pth` file in `_internal` used to pass. Other added files (a portable `sentinel.toml`,
  `camera.secret`) are carried over as before.

**A power loss in the middle of the swap (hardening 2026-12-11).** The swap is two renames: `<app>` → `<app>.previous`,
then `<app>.swap-hold` → `<app>`. Each rename is atomic on NTFS, but between the two there is no program folder; a
power loss at that moment (a fraction of a second) leaves the services failing at boot and no window to start. Nothing
recovers it at start-up. The administrator runs, from an elevated Command Prompt,
`"<app>.previous\Sentinel.exe" update recover` (for example `"C:\Program Files\Sentinel.previous\Sentinel.exe"
update recover`) and types `RECOVER`. In a PowerShell window, after that Sentinel.exe has ended, it renames
`<app>.previous` back to `<app>` and `<app>.previous-old` back to `<app>.previous`, then the version put back runs
`update restart`: recording starts again and the recording log says the update was cancelled because the swap was
cut off. The new version, never checked, stays in `<app>.swap-hold`; the next update removes it. By hand, the same
is: `ren "<app>.previous" <name>`, then `ren "<app>.previous-old" <name>.previous` if it exists, then
`sc start SentinelRecorder` and `sc start SentinelArchive`, and delete `<app>.updates\pending.json`. A power loss at
any other moment leaves a program folder: before the renames the installed version, after them the new one, which
has not passed its check (its services start at boot); `update status` then says an update "is in progress or was
interrupted", and `update rollback` goes back.

**An update file changes program files only, never permissions or the service registration.** When a release
changes the install plan, the administrator runs System › Service › *Install / repair service…* once after the
update. On an installed computer this repairs in place (`sc config`, every folder and file permission again, the
archive copy paused and started again); the recorder keeps recording.

**End-to-end test (2026-11-10, real builds, scratch folder, no recorder):** a real 0.3.0 build was
updated to a 0.3.1 test build with a 6.8 MB update file (4 of 1,170 files carried): swapped and
checked, `about --verify` clean. Going back restored 0.3.0 (0.3.1 kept as previous). An update whose
staged `python314.dll` was damaged (the new version cannot even start) was undone by itself: 0.3.0
in use and verified, the kept 0.3.1 preserved, the broken copy left as `Sentinel.failed-0.3.1`. Not
yet run: with the Windows services installed and recording, and from the window on the laptop.

**Making releases (build computer):**

1. Once: `python packaging/release.py keygen` writes the private key to
   `%USERPROFILE%\.sentinel-release\update-signing.key` (this account only) and adds its public key
   to `keys.py`. Key `ff5f219ae91aa82a` was created 2026-11-10. **Back the private key file up
   offline**: without it no further update file can be made, and every computer would need the full
   folder again. Anyone holding it can make update files these computers accept.
2. Per release: set `__version__` (X.Y.Z), commit, build (`build.ps1`), then
   `python packaging/release.py make --notes "what changed"`. It records the build in `releases/<version>/`
   (git-ignored; keep it with `third_party/sources/`) and writes the update file there. The first
   release has nothing to update (full install). `--min-version` raises the oldest version an update
   file serves (smaller files); `release.py list` shows what is recorded.
3. Give people the `.sntu` file (and its SHA-256, printed by `make`, for the custody record).
4. Built where the key is not at hand: `python packaging/release.py record` instead of `make`, and install the
   full program folder (10.1).

Signing uses Ed25519 in pure Python (`src/sentinel/update/ed25519.py`, RFC 8032 section 6; checked
against the RFC test vectors and the `cryptography` package in the unit tests), so the program
folder needs no extra library. Not done yet: updates on Linux (Windows only so far).

### 10.1 Installing a full program folder without an update file (2026-11-18)

For a version built where the release key is not at hand, and for a computer whose installed files an update
file refuses ("Install the full program folder instead"). First use: 0.3.18 was built on the second development
machine while the key was on the first, and the laptop (on 0.3.16) needed it.

**Build computer**

1. Build as usual and check it: `dist\Sentinel\Sentinel.exe about --verify`.
2. `python packaging/release.py record` (no key needed) writes `releases/<version>/release.json`. **Keep that
   file with the other releases.** The next `make` then carries every file that differs from this build,
   including runtime files that differ only because another Python built it (0.3.18, built with Python 3.14.10
   instead of 3.14.3: 30 files differ from 0.3.16). Without the record the next update file treats those files
   as unchanged, and a computer running this build refuses it (`needs_files`). Do not build the same version
   number again on another machine: raise the version.
3. Copy `dist\Sentinel` and `packaging\windows\INSTALL-FULL-FOLDER.cmd` side by side onto a USB stick.

**Computer that runs Sentinel (administrator; recording stops for about a minute)**

Right-click `INSTALL-FULL-FOLDER.cmd` › *Run as administrator*. It looks for Sentinel in
`C:\Program Files\Sentinel` and asks for the folder if it is elsewhere (or takes it as its first argument).

| Step | What the script does | If it fails |
|---|---|---|
| 1 | Reads the version from the folder beside it and checks that folder against its build manifest (`about --verify`) | Stops; nothing changed |
| 2 | A version already kept as `<app>.previous` is renamed `<app>.previous-before-<version>` | Stops; nothing changed |
| 3 | Copies the new folder to `<app>.previous` (`robocopy /MIR`; it inherits the permissions of the folder it is in) and carries over a `sentinel.toml` / `camera.secret` kept inside the program folder | Stops; installed program unchanged |
| 4 | Checks the copy the same way, and that the installed version reports it as the version kept | Stops; installed program unchanged |
| 5 | Asks `Type YES and press Enter to install Sentinel <version> now` (not with `--yes` after the folder), then runs the installed version's `Sentinel.exe update install --yes --reason "Full program folder install of <version> (no update file: the release signing key was not available on site)"`, waits for the swap window and shows `update status` | As for an update: cancelled, or swapped back by itself; recording restarted |

Recording continues during steps 1 to 4. Step 5 is the swap of section 10 from *Stop* on: recording is stopped
gracefully, the folders are swapped, the **new** version checks itself and starts recording again, and the
folders are swapped back if that check fails. The version that was installed becomes `<app>.previous`. What is
different from an update file:

* **No signature is checked.** `update install` uses whatever an administrator has placed in `<app>.previous`,
  exactly as `update rollback` uses the version an update left there. `about --verify` shows that the folder is
  complete and unchanged since it was built, not who built it: carry the stick yourself, from the build computer.
* **No 3-minute watch** by the reopened window. Check Status, System › Updates and Drives by hand, and Status
  again five minutes later.
* **The recording log says "installed"**: `software_install_started` ("Installing Sentinel 0.3.25 over 0.3.24
  from a full program folder"), then `software_installed` with "Sentinel 0.3.25 was installed over 0.3.24 from a
  full program folder. 0.3.24 is kept as the previous version. Reason: Full program folder install of 0.3.25 (no
  update file: the release signing key was not available on site)." System › Updates shows the first two
  sentences as the last update.

**An install is not "going back" (owner, 2026-11-19; 0.3.24).** Until 0.3.23 the script used
`update rollback` for step 5, because that command already did the swap. Everything then spoke of going back:
the question ("Go back from Sentinel 0.3.19 to 0.3.23? … Type BACK"), the swap window, the message in the reopened
window and the log ("Sentinel went back from 0.3.19 to 0.3.23"). To the people at the recorder that reads as a
failure. `update install` is the same swap under its own name (`cli._switch`, `Pending.action = "install"`,
`apply.is_install`); going back from System › Updates is unchanged and still says so.

The words on the way *to* a version come from the version that is installed, so two cases remain:

| Installed version | The script uses | What still says "going back" |
|---|---|---|
| 0.3.24 or later | `update install` | Nothing |
| 0.3.23 or earlier (no `update install`; the script finds out with `update install --help`) | `update rollback --yes`, with what that command prints sent to a file and shown only if it fails | The first line of that version's swap window ("Going back from Sentinel 0.3.23 to 0.3.24."), `update.log`, and the log entry `software_rollback_started`. The script says so once, before it asks. Everything after the swap is said by the new version: the message in the reopened window, *Last update*, and the log entry `software_installed`, which recognises the install by the script's reason (`FOLDER_INSTALL_REASON`) |
* Only `sentinel.toml` and `camera.secret` in the program folder itself are carried over, not other files
  someone added there.
* As with an update file, permissions and the service registration are not changed.

By hand, when the script cannot be used (administrator Command Prompt; `X:` is the stick):

```
cd /d C:\Windows
"X:\Sentinel\Sentinel.exe" about --verify
"C:\Program Files\Sentinel\Sentinel.exe" update status
ren "C:\Program Files\Sentinel.previous" "Sentinel.previous-before-0.3.18"
robocopy "X:\Sentinel" "C:\Program Files\Sentinel.previous" /MIR
"C:\Program Files\Sentinel.previous\Sentinel.exe" about --verify
"C:\Program Files\Sentinel\Sentinel.exe" update status
"C:\Program Files\Sentinel\Sentinel.exe" update install --reason "Full program folder install of 0.3.18 (no update file: the release signing key was not available on site)"
```

(`ren` only if a previous version is kept; the second `update status` must say `Previous version kept: 0.3.18`.
`update install` asks for `INSTALL`. An installed version before 0.3.24 does not have it: use `update rollback`
with the same reason there; it asks for `BACK` and words the step as going back.)
Never drag the new `Sentinel` folder into `C:\Program Files` with Explorer: Windows would merge it into the
installed program folder while Sentinel runs from it.

**Tried (2026-11-18, second development machine, scratch folder, real builds, administrator):** the home-built
0.3.16 with an older version kept beside it and a `sentinel.toml` inside the program folder. The script set the
older version aside, copied and checked the 0.3.18 build and carried the settings file; the swap took 16 s;
0.3.18 passed its check; `about --verify` was clean and `update status` gave "Installed: Sentinel 0.3.18 /
Previous version kept: 0.3.16". That run used the script with the version written into it; reading the version
from the folder was added afterwards and checked as far as the administrator check (0.3.16 and 0.3.18 folders).
**Not yet run:** on the laptop or under Program Files, with a recording in progress at the moment of the swap,
with the Windows services installed. (Since then the laptop was brought to 0.3.18, 0.3.19 and 0.3.23 this way.)

**The script as changed on 2026-11-19 (0.3.24)** is run by `tests/unit/test_full_folder_install_script.py`
with a stand-in for each `Sentinel.exe` and without the administrator check: an installed version that knows
`update install`, one that does not, no `YES`, and a refusal.

**Tried (2026-11-19, second development machine, scratch folder with a space in its path, real builds,
administrator):** the 0.3.23 build as the installed program with 0.3.19 kept beside it, as on the laptop; the
0.3.24 laptop folder with its script; settings of its own (`%ProgramData%` pointed into the scratch folder for
the trial, so this computer's Sentinel was not involved); no recorder running. Started with `--yes`, the script
set 0.3.19 aside, copied and checked 0.3.24, found that 0.3.23 has no `update install`, said so in its two lines,
and used `update rollback --yes`. What that command printed ("Going back continues in a new window; this one
closes now.") stayed in the file. The swap window began with "Going back from Sentinel 0.3.23 to 0.3.24.", which
is 0.3.23's wording and expected; the swap took 24 s and 0.3.24 passed its check. `update status` then gave
"Installed: Sentinel 0.3.24 / Previous version kept: 0.3.23 / Last update: installed at …: Sentinel 0.3.24 was
installed over 0.3.23 from a full program folder. 0.3.23 is kept as the previous version." The reopened window
showed that message (`shown` was set) and started the recorder and the archive copy. The recording log holds
`software_rollback_started` ("Going back from Sentinel 0.3.23 to 0.3.24", written by 0.3.23) and
`software_installed` (written by 0.3.24, with the script's reason). `about --verify` was clean.

One thing in that trial is not explained. On the first attempt the answer was fed from a file
(`call script < yes.txt`). The script printed its question, read nothing, said "Not confirmed" and changed
nothing more (the older version stayed set aside and the copy stayed in place, as its message says). The same
script, cut off after the question, then read the file's line in 18 runs and missed it in 1; no step that takes
the line was found. Answering at the keyboard was not part of the trial. If the script ever says "Not confirmed"
after `YES` was typed, nothing has been stopped or swapped: run it again.

**Tried (2026-11-20, same machine and method): an installed version that has `update install`, with a recording
in progress.** The 0.3.24 build as the installed program with 0.3.23 kept beside it; the 0.3.25 laptop folder
(its script is the 0.3.24 one with the version number changed); settings as setup writes them for a deployed
recorder (archive copy and retention on), with the simulated camera and 10-second recording files. 0.3.24 was
recording and the archive copy was running when the script was started with `--yes`. The script set 0.3.23
aside, copied and checked 0.3.25 and ran `update install --yes`; its window shows that command's own two lines
("Stopping the recorder (the current recording file is closed and saved first)..." and "The install continues
in a new window; this one closes now.") and nothing about going back. The swap window's lines: "Installing
Sentinel 0.3.25 over 0.3.24.", "Recording has been stopped for the update; it restarts by itself. ...",
"Closing 2 other Sentinel program(s): ...", "Checking Sentinel 0.3.25...", "Done." (10 s). The script took 46 s
and ended with exit code 0. The recording log: 8 files recorded by 0.3.24, all sealed, the last ending
12:11:06 UTC; one gap of 13.3 s (`graceful_stop`); 4 files by 0.3.25 from 12:11:19 UTC, all sealed; events
`software_install_started` ("Installing Sentinel 0.3.25 over 0.3.24 from a full program folder") and
`software_installed`. `update status`: "Installed: Sentinel 0.3.25 / Previous version kept: 0.3.24 / Last
update: installed ...". The reopened window, read through UI Automation, showed "Sentinel 0.3.25 was installed
over 0.3.24 from a full program folder. 0.3.24 is kept as the previous version." and "Recording normally".
`about --verify` was clean, and the archive copy was running again. Nowhere did anything say "going back".

**Not run:** the question answered at the keyboard in a real console; with the Windows services installed
(both trials ran the recorder as the background process); with the real camera; on the laptop.

A caution from that trial: the window the swap reopens is an ordinary Sentinel window. If the computer has
Sentinel settings (`C:\ProgramData\Sentinel\config\sentinel.toml`), it starts the recorder and the archive copy
with them, also when the program folder is a scratch copy. On an installed computer that is what is wanted. On a
development machine, stop them afterwards: `Sentinel.exe stop`, and end the `archive run` process as
administrator (the detached archive copy has no stop command).
