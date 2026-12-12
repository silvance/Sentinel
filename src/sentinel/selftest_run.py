"""``Sentinel.exe self-test``: the program records a test picture on this computer and checks its own work
(hardening 2026-12-11).

A tool validator (or the administrator, after an update) wants to see, on the deployment computer and with the
installed program, that recording, sealing, the recording log and tamper detection give the right answers.
This command does that without the camera, the settings or the real recordings:

1. the known-answer self-tests and the identity of the tools (``sentinel.selftest``); the program files against
   the build manifest;
2. its own FFmpeg makes a moving test picture (the "camera") and offers it on a loopback-only connection
   (127.0.0.1, only while this command runs). The real recorder code records it into a temporary folder with its
   own recording log. Half way, the test camera is switched off for a few seconds and on again;
3. independent checks of what was recorded:
   * every file is sealed and none damaged;
   * its SHA-256 and the per-picture list are recomputed and compared with the log;
   * sealed files are read-only;
   * recordings follow each other without holes or overlaps;
   * the time the camera was off is a gap with the right kind of reason, and no gap covers footage;
   * the times lie within the test;
   * the recording log verifies as INTACT;
4. tamper detection, on copies: a byte changed in a recording, a log entry changed, and the end of the log
   removed must each be reported.

The result is a report (text and JSON) with PASS or FAIL for each check and what was measured. It is the
program testing itself; it is evidence a validation can use, not a validation.
"""

from __future__ import annotations

import json
import os
import platform as pyplatform
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import __version__
from .clock import iso_utc, parse_iso_utc
from .hashing import sha256_file

OUTAGE_S = 8.0
SEGMENT_S = 10
NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}     # CREATE_NO_WINDOW
TERMINAL = ("FINALIZED", "INTERRUPTED", "CORRUPT")
CAMERA_REASONS_NOT = ("scheduled_pause", "motion_idle", "graceful_stop", "resuming")


@dataclass
class Result:
    name: str
    ok: bool
    detail: str
    measured: dict[str, Any] = field(default_factory=dict)


class SelfTestError(RuntimeError):
    pass


# ---------------------------------------------------------------------- the test camera
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _encoder(ffmpeg: str) -> list[str]:
    """An H.264 encoder this FFmpeg has: OpenH264 in the bundled (LGPL) build, x264 elsewhere."""
    cp = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=60, check=False,
                        **NO_WINDOW)
    names = cp.stdout.decode("utf-8", "replace")
    if " libopenh264 " in names:
        return ["-c:v", "libopenh264", "-b:v", "800k", "-g", "15"]
    if " libx264 " in names:
        return ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-b:v", "800k", "-g", "15",
                "-pix_fmt", "yuv420p"]
    raise SelfTestError("this FFmpeg has no H.264 encoder (OpenH264 or x264) to make the test picture")


class TestCamera:
    """FFmpeg making a moving test picture with a running clock (testsrc2), offered as MPEG-TS on
    127.0.0.1:<port> to one recorder at a time. Never listens on any other address."""

    def __init__(self, ffmpeg: str, port: int) -> None:
        self.ffmpeg, self.port = ffmpeg, port
        self.codec = _encoder(ffmpeg)
        self.proc: subprocess.Popen[bytes] | None = None

    def on(self) -> None:
        argv = [self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi",
                "-i", "testsrc2=size=640x480:rate=15", *self.codec, "-f", "mpegts",
                f"tcp://127.0.0.1:{self.port}?listen=1"]
        self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, **NO_WINDOW)

    def off(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
        self.proc = None


# ---------------------------------------------------------------------- helpers
def _config(work: Path, port: int, ffmpeg: str, ffprobe: str) -> Any:
    from .config import load_config_dict

    raw = {
        "camera": {"id": "SELFTEST", "url": f"tcp://127.0.0.1:{port}", "input_format": "mpegts",
                   "development_source": True},
        "recording": {"segment_seconds": SEGMENT_S, "align_to_clock": False, "connect_timeout_s": 10,
                      "stall_timeout_s": 6, "io_timeout_s": 4, "backoff_initial_s": 0.5, "backoff_max_s": 2,
                      "stop_grace_s": 5},
        "storage": {"spool_dir": str(work / "spool"), "data_dir": str(work / "data"), "log_dir": str(work / "logs"),
                    "warning_free_gb": 0.0, "critical_free_gb": 0.0},
        "service": {"status_interval_s": 0.5, "poll_interval_s": 0.2},
        "tools": {"ffmpeg": ffmpeg, "ffprobe": ffprobe},
    }
    return load_config_dict(raw, base_dir=work, source=None)


def _q(db: Path, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, params)]
    finally:
        con.close()


def _status(cfg: Any) -> dict[str, Any]:
    try:
        return json.loads(Path(cfg.status_path).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _wait(pred: Any, timeout: float, step: float = 0.25) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if pred():
                return True
        except (OSError, sqlite3.Error):
            pass
        time.sleep(step)
    return False


def _writable(p: Path) -> bool:
    if sys.platform == "win32":
        return not (os.stat(p).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)   # type: ignore[attr-defined]
    return bool(os.stat(p).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _make_writable_tree(root: Path) -> None:
    for base, _dirs, names in os.walk(root):
        for n in names:
            try:
                os.chmod(os.path.join(base, n), stat.S_IREAD | stat.S_IWRITE)
            except OSError:
                pass


# ---------------------------------------------------------------------- the run
def run_self_test(seconds: float = 60.0, ffmpeg: str | None = None, ffprobe: str | None = None,
                  out_dir: Path | None = None, keep: bool = False, say: Any = print) -> tuple[bool, Path, dict]:
    """Run everything; write the report. Returns (passed, report path, report document)."""
    from .ledgerchain import Anchor, current_chain_head, verify_ledger
    from .paths import default_tool
    from .selftest import known_answer_tests, tool_identity

    ffmpeg = ffmpeg or default_tool("ffmpeg")
    ffprobe = ffprobe or default_tool("ffprobe")
    started = time.time()
    results: list[Result] = []
    work = Path(tempfile.mkdtemp(prefix="sentinel-self-test-"))
    say(f"Sentinel {__version__} self-test. Working folder: {work}")

    def add(r: Result) -> None:
        results.append(r)
        say(f"  {'PASS' if r.ok else 'FAIL'}  {r.name}: {r.detail}")

    # 1. known answers, tools, program files
    say("1. Known-answer self-tests and tools")
    for c in known_answer_tests(ffmpeg):
        add(Result(f"known answer: {c.name}", c.ok, c.detail))
    tools = tool_identity({"ffmpeg": ffmpeg, "ffprobe": ffprobe})
    for name, t in tools.items():
        ok = "sha256" in t and t.get("manifest") != "DIFFERS"
        add(Result(f"tool: {name}", ok, f"{t.get('path')}  sha256 {t.get('sha256', '?')}  ({t.get('manifest', t.get('problem'))})",
                   t))
    folder = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None
    if folder is not None:
        from .launcher.cli import read_manifest, verify_manifest

        manifest = read_manifest(folder)
        if manifest is None:
            add(Result("program files", False, "no build manifest in the program folder"))
        else:
            bad = verify_manifest(folder, manifest)
            add(Result("program files", not bad, "every file matches the build manifest" if not bad else
                       f"{len(bad)} differ: {', '.join(bad[:5])}", {"commit": manifest.get("git_commit"),
                                                                       "built_utc": manifest.get("built_utc")}))
    else:
        add(Result("program files", True, "source checkout: no build manifest to check (not a built program)"))

    # 2. record the test camera
    say(f"2. Recording a test picture for about {seconds:.0f} s, with the camera off for {OUTAGE_S:.0f} s half way")
    from .platform import get_platform
    from .service import RecorderService

    cfg = _config(work, _free_port(), ffmpeg, ffprobe)
    db = cfg.data_path / "sentinel.db"
    port = int(cfg.camera.url.rsplit(":", 1)[1])
    cam = TestCamera(ffmpeg, port)
    svc = RecorderService(cfg, platform=get_platform())
    exit_code: dict[str, int | None] = {"rc": None}
    thread = threading.Thread(target=lambda: exit_code.__setitem__("rc", svc.run()), name="self-test-recorder",
                              daemon=True)
    outage: tuple[float, float] | None = None
    try:
        cam.on()
        t_rec0 = time.time()
        thread.start()
        if not _wait(lambda: _status(cfg).get("overall") == "RECORDING", 60):
            raise SelfTestError(f"the recorder did not start recording the test picture: {_status(cfg).get('headline')}")
        half = max(SEGMENT_S * 1.5, seconds / 2)
        time.sleep(half)
        o0 = time.time()
        cam.off()
        time.sleep(OUTAGE_S)
        o1 = time.time()
        cam.on()
        outage = (o0, o1)
        if not _wait(lambda: _status(cfg).get("overall") == "RECORDING" and
                     _q(db, "SELECT 1 FROM segments WHERE start_utc > ?", (iso_utc(o1 - 1),)), 60):
            raise SelfTestError("the recorder did not record again after the test camera came back")
        time.sleep(max(SEGMENT_S * 1.5, seconds / 2))
        cam_off_at = time.time()
        # Wait for the deferred per-picture hashes of the sealed files (they are what step 3 recomputes).
        _wait(lambda: not _q(db, "SELECT 1 FROM segments WHERE state='FINALIZED' AND content_sha256 IS NULL"), 90)
    except SelfTestError as exc:
        add(Result("recording", False, str(exc)))
        cam_off_at = time.time()
    finally:
        svc.request_stop()
        thread.join(180)
        cam.off()
    t_end = time.time()
    if thread.is_alive():
        add(Result("recorder stop", False, "the recorder did not stop within 180 s"))
    else:
        add(Result("recorder stop", exit_code["rc"] == 0, f"stopped the supported way (exit code {exit_code['rc']})"))

    # 3. independent checks of what was recorded
    say("3. Checking what was recorded")
    segs = _q(db, "SELECT * FROM segments ORDER BY start_utc")
    gaps = _q(db, "SELECT * FROM recording_gaps ORDER BY gap_id")
    sealed = [s for s in segs if s["state"] in TERMINAL]
    warned: dict[str, int] = {}
    for s in sealed:
        for w in json.loads(s.get("warnings") or "[]"):
            warned[w] = warned.get(w, 0) + 1
    add(Result("files sealed", len(sealed) == len(segs) and len(sealed) >= 3 and
               not any(s["state"] == "CORRUPT" for s in segs),
               f"{len(segs)} files, states {sorted({s['state'] for s in segs})}"
               + (f"; warnings on files (information): {warned}" if warned else "; no warnings on any file"),
               {"files": len(segs), "states": {s["state"]: sum(1 for x in segs if x["state"] == s["state"]) for s in segs}}))
    bad_hash, not_ro, bad_frames, frames_checked = [], [], [], 0
    from .media.videohash import compute_content_hash, parse_framehash

    for s in sealed:
        p = cfg.spool_path / s["rel_path"]
        try:
            h, size = sha256_file(p)
        except OSError as exc:
            bad_hash.append(f"{s['rel_path']}: {exc}")
            continue
        if h != s["sha256"] or size != s["size_bytes"]:
            bad_hash.append(s["rel_path"])
        if _writable(p):
            not_ro.append(s["rel_path"])
        if s.get("content_sha256"):
            ch = compute_content_hash(p, ffmpeg=ffmpeg, timeout=600, popen_kwargs=NO_WINDOW)
            frames_checked += 1
            listed = None
            if s.get("framehash_rel_path"):
                fp = cfg.spool_path / s["framehash_rel_path"]
                if sha256_file(fp)[0] != s.get("framehash_sha256"):
                    bad_frames.append(f"{s['framehash_rel_path']}: sidecar changed")
                listed = [f.sha256 for f in parse_framehash(fp.read_text("ascii"))]
            if ch.sha256 != s["content_sha256"] or (listed is not None and ch.frame_count != len(listed)):
                bad_frames.append(s["rel_path"])
    add(Result("file hashes recomputed", not bad_hash and bool(sealed),
               f"SHA-256 and size of {len(sealed)} files recomputed and equal to the log" if not bad_hash else
               f"differ: {bad_hash[:5]}"))
    add(Result("sealed files read-only", not not_ro, "every sealed file is read-only" if not not_ro else
               f"writable: {not_ro[:5]}"))
    add(Result("picture hashes recomputed", not bad_frames and frames_checked > 0,
               f"decoded-picture hashes of {frames_checked} files recomputed and equal to the log and their "
               "per-picture lists" if not bad_frames and frames_checked else
               (f"differ: {bad_frames[:5]}" if bad_frames else "no file had its picture hash yet")))

    # continuity: within a run, each file starts where the one before ended
    holes = []
    by_run: dict[str, list[dict]] = {}
    for s in sealed:
        by_run.setdefault(s["run_id"], []).append(s)
    for run, items in by_run.items():
        items.sort(key=lambda x: x["seq"])
        for a, b in zip(items, items[1:]):
            if a["end_utc"] and b["start_utc"]:
                d = parse_iso_utc(b["start_utc"]) - parse_iso_utc(a["end_utc"])
                if abs(d) > 0.25:
                    holes.append(f"{a['rel_path']} -> {b['rel_path']}: {d:+.3f} s")
    add(Result("files follow each other", not holes, f"{len(sealed)} files in {len(by_run)} recording run(s); "
               "each starts where the one before ended (within 0.25 s)" if not holes else f"{holes[:5]}"))

    # time: inside the test, and each file's length agrees with its times
    out_of_window, length_mismatch = [], []
    for s in sealed:
        if not s["start_utc"] or not s["end_utc"]:
            out_of_window.append(f"{s['rel_path']}: no time")
            continue
        a, b = parse_iso_utc(s["start_utc"]), parse_iso_utc(s["end_utc"])
        if a < t_rec0 - 3 or b > t_end + 3:
            out_of_window.append(f"{s['rel_path']}: {s['start_utc']} - {s['end_utc']}")
        if s["duration_s"] and abs((b - a) - s["duration_s"]) > max(0.25, 0.01 * s["duration_s"]):
            length_mismatch.append(f"{s['rel_path']}: times {b - a:.3f} s, length {s['duration_s']:.3f} s")
    add(Result("recording times", not out_of_window and not length_mismatch,
               "every file's times lie within the test, and its length agrees with its times" if not
               (out_of_window or length_mismatch) else f"{(out_of_window + length_mismatch)[:5]}",
               {"test_start_utc": iso_utc(t_rec0), "test_end_utc": iso_utc(t_end)}))

    # the outage is a gap with a camera reason, and no gap covers footage
    over_footage = []
    for g in gaps:
        if not g["start_utc"] or not g["end_utc"]:
            continue
        g0, g1 = parse_iso_utc(g["start_utc"]), parse_iso_utc(g["end_utc"])
        if g1 < g0 or g["clock_anomaly"]:
            over_footage.append(f"gap {g['gap_id']} {g['reason']}: {g['start_utc']} - {g['end_utc']} "
                                f"(clock flag {g['clock_anomaly']})")
        for s in sealed:
            a, b = parse_iso_utc(s["start_utc"]), parse_iso_utc(s["end_utc"])
            if min(g1, b) - max(g0, a) > 0.5:
                over_footage.append(f"gap {g['gap_id']} {g['reason']} covers {s['rel_path']}")
    if outage is not None:
        o0, o1 = outage
        covering = [g for g in gaps if g["start_utc"] and g["end_utc"] and g["reason"] not in CAMERA_REASONS_NOT
                    and parse_iso_utc(g["start_utc"]) <= o0 + 3 and parse_iso_utc(g["end_utc"]) >= o1 - 3]
        add(Result("camera-off time is a gap", bool(covering),
                   (f"the {OUTAGE_S:.0f} s with the camera off ({iso_utc(o0)} - {iso_utc(o1)}) is recorded as a gap: "
                    f"{covering[0]['reason']}, {covering[0]['start_utc']} - {covering[0]['end_utc']}") if covering else
                   f"no gap with a camera reason covers {iso_utc(o0)} - {iso_utc(o1)}; gaps: "
                   f"{[(g['reason'], g['start_utc'], g['end_utc']) for g in gaps]}"))
    add(Result("no gap over footage", not over_footage, "no gap overlaps a recording, none is negative or flagged"
               if not over_footage else f"{over_footage[:5]}"))

    # the recording log
    rep = verify_ledger(db, spool_path=cfg.spool_path, check_files=True, status_path=cfg.status_path)
    add(Result("recording log", rep.ok and not rep.unconfirmed,
               f"INTACT: {rep.entries} entries, {rep.files_checked} files checked" if rep.ok and not rep.unconfirmed
               else (rep.first.message if rep.first else "not confirmed")))

    # 4. tamper detection on copies
    say("4. Tamper detection, on copies")
    head = current_chain_head(db)

    def copy(name: str) -> tuple[Path, Path]:
        dst = work / "tamper" / name
        shutil.copytree(cfg.data_path, dst / "data", ignore=shutil.ignore_patterns("*.lock"))
        shutil.copytree(cfg.spool_path, dst / "spool")
        _make_writable_tree(dst)
        return dst / "data" / "sentinel.db", dst / "spool"

    if sealed and head is not None:
        cdb, cspool = copy("byte")
        victim = cspool / sealed[len(sealed) // 2]["rel_path"]
        data = bytearray(victim.read_bytes())
        data[len(data) // 2] ^= 0x01
        victim.write_bytes(bytes(data))
        r = verify_ledger(cdb, spool_path=cspool, check_files=True, use_local_anchors=False)
        add(Result("tamper: one bit of a recording", not r.ok,
                   "reported: " + (r.first.message if r.first else "?") if not r.ok else "NOT reported"))

        cdb, cspool = copy("row")
        con = sqlite3.connect(cdb)
        con.execute("UPDATE events SET message = message || ' (changed)' WHERE event_id = "
                    "(SELECT MIN(event_id) FROM events)")
        con.commit()
        con.close()
        r = verify_ledger(cdb, use_local_anchors=False)
        add(Result("tamper: a log entry changed", not r.ok,
                   "reported: " + (r.first.message if r.first else "?") if not r.ok else "NOT reported"))

        cdb, cspool = copy("truncate")
        con = sqlite3.connect(cdb)
        con.execute("DELETE FROM ledger_chain WHERE seq > ?", (max(0, head.seq - 3),))
        con.commit()
        con.close()
        r = verify_ledger(cdb, use_local_anchors=False,
                          anchors=[Anchor(head.seq, head.hash, "written down at the end of the self-test")])
        add(Result("tamper: end of the log removed", not r.ok,
                   "reported: " + (r.first.message if r.first else "?") if not r.ok else "NOT reported"))
    else:
        add(Result("tamper detection", False, "nothing was recorded to test with"))

    passed = all(r.ok for r in results)
    doc = {
        "title": "Sentinel tool self-test",
        "note": ("The program testing itself on this computer. It is evidence a validation can use; it is not a "
                 "validation."),
        "result": "PASS" if passed else "FAIL",
        "sentinel_version": __version__,
        "started_utc": iso_utc(started), "ended_utc": iso_utc(time.time()),
        "computer": {"os": pyplatform.platform(), "machine": pyplatform.machine(), "cpus": os.cpu_count(),
                     "python": sys.version.split()[0], "frozen": bool(getattr(sys, "frozen", False))},
        "test_picture": {"source": "FFmpeg testsrc2 640x480, 15 pictures a second, H.264, MPEG-TS over "
                                   "127.0.0.1", "segment_seconds": SEGMENT_S, "camera_off_s": OUTAGE_S,
                         "recording_seconds": seconds},
        "checks": [asdict(r) for r in results],
    }
    out = Path(out_dir) if out_dir else _default_out()
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(started))
    jpath = out / f"Sentinel self-test {stamp}.json"
    tpath = out / f"Sentinel self-test {stamp}.txt"
    jpath.write_text(json.dumps(doc, indent=1, sort_keys=True), "utf-8")
    tpath.write_text(_text(doc), "utf-8")
    if keep:
        say(f"Working folder kept: {work}")
    else:
        _make_writable_tree(work)
        shutil.rmtree(work, ignore_errors=True)
    say(f"RESULT: {doc['result']}  ({sum(r.ok for r in results)} of {len(results)} checks passed)")
    say(f"Report: {tpath}")
    return passed, tpath, doc


def _text(doc: dict[str, Any]) -> str:
    lines = [doc["title"].upper(), "=" * len(doc["title"]), doc["note"], "",
             f"RESULT: {doc['result']}", f"Sentinel {doc['sentinel_version']}", f"Started {doc['started_utc']}, "
             f"ended {doc['ended_utc']}", f"Computer: {doc['computer']['os']}, {doc['computer']['cpus']} processors",
             f"Test picture: {doc['test_picture']['source']}; files of {doc['test_picture']['segment_seconds']} s; "
             f"camera off for {doc['test_picture']['camera_off_s']:.0f} s half way", ""]
    for c in doc["checks"]:
        lines.append(f"{'PASS' if c['ok'] else 'FAIL'}  {c['name']}")
        lines.append(f"      {c['detail']}")
    return "\n".join(lines) + "\n"


def _default_out() -> Path:
    from .paths import default_layout

    for cand in (default_layout().log_dir, Path(tempfile.gettempdir())):
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".sentinel-write-test"
            probe.write_text("x")
            probe.unlink()
            return cand
        except OSError:
            continue
    return Path.cwd()


def main(seconds: float, out: str | None, keep: bool) -> int:
    try:
        passed, _path, _doc = run_self_test(seconds=seconds, out_dir=Path(out) if out else None, keep=keep)
    except SelfTestError as exc:
        print(f"The self-test could not run: {exc}")
        return 2
    return 0 if passed else 1
