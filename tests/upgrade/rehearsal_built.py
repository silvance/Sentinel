"""Rehearsal of a version change on site, with the BUILT programs (2026-12-12, before the 0.3.36 go-live).

    python tests/upgrade/rehearsal_built.py <old program folder> <new program folder> <empty site folder>

What it plays through, with nothing but the two built ``Sentinel.exe`` and test cameras on this computer:

1. The OLD program records a camera without sound in use (as the field laptop did) and copies to an archive
   drive (a folder standing in for it).
2. The NEW program takes over the same settings file, recordings and recording log, as after an update:
   it checks the old log and drive, then records a NEW camera that sends H.264 pictures and 16 kHz L16 sound over
   RTSP (as the SentinelCam is described), with sound switched on and the camera's own sound kept (the default),
   through a camera outage, and copies to the same drive.
3. Everything is checked with the new program, with the independent verifier shipped in it, and against what the
   test camera really sent; a review drive is made and checked.

NOT covered: the update step itself (``update apply`` / ``install`` swap the program folder and need an
administrator), the Windows services, the real camera, real drives. It does not run under pytest.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
for p in ("src", "tests", "tests/unit", "tests/integration"):
    sys.path.insert(0, str(REPO / p))

from archive_helpers import make_drive  # noqa: E402

from sentinel.media import mka  # noqa: E402
from sentinel.media import testsignal_pcm as pcm  # noqa: E402
from sentinel.sim.rtsp_camera import RtspG711Camera  # noqa: E402

old_dir, new_dir, site = (Path(a).resolve() for a in sys.argv[1:4])
OLD, NEW = old_dir / "Sentinel.exe", new_dir / "Sentinel.exe"
FFMPEG, FFPROBE = new_dir / "ffmpeg" / "ffmpeg.exe", new_dir / "ffmpeg" / "ffprobe.exe"
VERIFIER = new_dir / "tools" / "sentinel_verify.py"
SEG_S = 10
cfg_path = site / "config" / "sentinel.toml"
db = site / "data" / "sentinel.db"
spool = site / "spool"
status_file = site / "status" / "status.json"
logs = site / "rehearsal-logs"
results: list[tuple[str, bool, str]] = []
procs: list[subprocess.Popen] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}"[:400], flush=True)
    return bool(ok)


def info(text: str) -> None:
    print(f"      {text}"[:400], flush=True)


def toml_str(p: Path | str) -> str:
    return json.dumps(str(p))


def write_config(url: str, sound: bool) -> None:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        f'[camera]\nid = "CAM01"\nname = "Rehearsal"\nurl = {toml_str(url)}\ntransport = "tcp"\n'
        f'include_audio = {"true" if sound else "false"}\n\n'
        f'[recording]\ndisplay_timezone = "America/New_York"\nsegment_seconds = {SEG_S}\n\n'
        f'[storage]\nspool_dir = {toml_str(spool)}\ndata_dir = {toml_str(site / "data")}\n'
        f'log_dir = {toml_str(site / "logs")}\nstatus_dir = {toml_str(site / "status")}\n\n'
        f'[archive]\nenabled = true\ndrive_path = {toml_str(site / "drive" / "archive_A")}\n'
        'require_drive_marker = false\nscan_volumes = false\n', "utf-8")


def run(exe: Path, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                          errors="replace")


def start(exe: Path, name: str, *args: str) -> subprocess.Popen:
    logs.mkdir(parents=True, exist_ok=True)
    out = open(logs / f"{name}.log", "ab")                                       # noqa: SIM115
    p = subprocess.Popen([str(exe), *args], stdout=out, stderr=subprocess.STDOUT)
    procs.append(p)
    return p


def q(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    for _ in range(40):
        try:
            c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
            c.row_factory = sqlite3.Row
            try:
                return c.execute(sql, args).fetchall()
            finally:
                c.close()
        except sqlite3.OperationalError:
            time.sleep(0.25)
    raise RuntimeError(f"could not read the recording log: {sql}")


def wait(pred, seconds: float, what: str) -> bool:  # noqa: ANN001
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if pred():
                return True
        except Exception:  # noqa: BLE001 - not there yet
            pass
        time.sleep(0.5)
    print(f"      timed out after {seconds:.0f} s waiting for {what}", flush=True)
    return False


def sealed() -> int:
    return len(q("SELECT 1 FROM segments WHERE state IN ('FINALIZED','INTERRUPTED','CORRUPT')"))


def uncopied() -> int:
    return len(q("SELECT 1 FROM segments s WHERE s.state IN ('FINALIZED','INTERRUPTED','CORRUPT') AND NOT EXISTS "
                 "(SELECT 1 FROM archive_copies a WHERE a.segment_id=s.segment_id AND a.state='VERIFIED' "
                 "AND a.kind IN ('media','original','segment','quarantine'))")) if has_table("archive_copies") else -1


def has_table(name: str) -> bool:
    return bool(q("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def status() -> dict:
    try:
        return json.loads(status_file.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def stop_all(exe: Path) -> None:
    r = run(exe, "stop", "--config", str(cfg_path), "--timeout", "90", timeout=150)
    info(f"stop: {(r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else r.returncode}")
    for p in procs:
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            p.terminate()                       # the copier has no stop command; it is built to be ended
            p.wait(30)
    procs.clear()


def sentinel_verify_log(exe: Path, expect: int, label: str, *extra: str) -> None:
    r = run(exe, "ledger", "verify", "--config", str(cfg_path), "--check-files", *extra)
    text = (r.stdout or "").strip().splitlines()
    head = next((ln for ln in text if ln.strip()), "")
    check(f"{label}: exit {r.returncode} (expected {expect})", r.returncode == expect, head)
    if r.returncode != expect:
        for ln in text[:12]:
            info(ln)


def independent(expect: int, label: str, *args: str) -> None:
    r = subprocess.run([sys.executable, "-I", str(VERIFIER), *args], capture_output=True, text=True, timeout=900,
                       encoding="utf-8", errors="replace")
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    verdict = next((ln for ln in lines if "RESULT" in ln.upper() or "CONSISTENT" in ln or "ALTERED" in ln), "")
    check(f"{label}: exit {r.returncode} (expected {expect})", r.returncode == expect, verdict)
    if r.returncode != expect:
        for ln in lines[:15]:
            info(ln)


def main() -> int:
    if site.exists() and any(site.iterdir()):
        print(f"{site} is not empty")
        return 2
    (site / "drive").mkdir(parents=True, exist_ok=True)
    drive = Path(make_drive(site / "drive", "A", marker=True).root)     # the folder standing in for the drive
    old_v = run(OLD, "about").stdout.splitlines()[0].strip()
    new_v = run(NEW, "about").stdout.splitlines()[0].strip()
    print(f"OLD: {old_v}   ({old_dir})\nNEW: {new_v}   ({new_dir})\nsite: {site}\n", flush=True)

    # ------------------------------------------------------------------ 1. the old program, no sound
    print("== 1. The old program records (sound not in use) and copies to the archive drive", flush=True)
    with RtspG711Camera(law="mulaw", ffmpeg=str(FFMPEG), seconds_of_sound=600) as cam_old:
        write_config(cam_old.url, sound=False)
        r = run(OLD, "check-config", "--config", str(cfg_path))
        check("old program accepts the settings file", r.returncode == 0, (r.stdout or r.stderr).strip()[-200:])
        start(OLD, "old-recorder", "recorder", "run", "--config", str(cfg_path))
        start(OLD, "old-archive", "archive", "run", "--config", str(cfg_path), "--allow-same-volume")
        ok = wait(lambda: db.exists() and sealed() >= 4, 120, "four sealed recordings by the old program")
        check("old program recorded and sealed 4 files", ok, f"{sealed() if db.exists() else 0} sealed")
        wait(lambda: uncopied() == 0, 90, "the old program's copies")
        stop_all(OLD)
    n_old = sealed()
    old_copied = len(q("SELECT 1 FROM archive_copies WHERE state='VERIFIED'")) if has_table("archive_copies") else 0
    check("old program copied to the archive drive", old_copied >= 4, f"{old_copied} verified copies, {n_old} sealed")
    old_tables = {r[0] for r in q("SELECT name FROM sqlite_master WHERE type='table'")}
    info(f"old log: audio_files table present: {'audio_files' in old_tables}")
    sentinel_verify_log(OLD, 0, "old program: its own log against the drive", "--anchors-from", str(drive))

    # ------------------------------------------------------------------ 2. the new program on the same folders
    print("\n== 2. The new program on the same settings, recordings and log (as after the update)", flush=True)
    r = run(NEW, "check-config", "--config", str(cfg_path))
    check("new program accepts the old settings file", r.returncode == 0, (r.stdout or r.stderr).strip()[-200:])
    sentinel_verify_log(NEW, 0, "new program: the OLD log and files, before it has written anything",
                        "--anchors-from", str(drive))
    independent(0, "independent verifier: the old log", "ledger", str(db), "--anchors-from", str(drive),
                "--camera", "CAM01")
    independent(0, "independent verifier: the old archive drive", "drive", str(drive))

    print("\n== 3. New camera (H.264 + L16 16 kHz over RTSP), sound switched on, the camera's own sound kept",
          flush=True)
    with RtspG711Camera(law="l16", ffmpeg=str(FFMPEG), seconds_of_sound=900) as cam:
        write_config(cam.url, sound=True)
        r = run(NEW, "check-config", "--config", str(cfg_path))
        check("new program: settings with sound on", r.returncode == 0 and "own sound kept unchanged" in r.stdout,
              next((ln for ln in r.stdout.splitlines() if "audio" in ln), r.stdout.strip()[-200:]))
        start(NEW, "new-recorder", "recorder", "run", "--config", str(cfg_path))
        start(NEW, "new-archive", "archive", "run", "--config", str(cfg_path), "--allow-same-volume")
        ok = wait(lambda: len(q("SELECT 1 FROM audio_files")) >= 3, 150, "three sealed native sound files")
        check("new program sealed 3 native sound files", ok)
        st = status()
        snd = (st.get("recording") or {}).get("audio") or {}
        check("Status says the camera's own sound is kept", str(snd.get("text", "")).endswith(
            "The camera's own sound is kept unchanged as well"), str(snd.get("text")))
        codes = [a.get("code") for a in st.get("alerts") or []]
        check("no sound alert (N-001, N-002, N-003) while recording", not [c for c in codes if str(c).startswith("N-")],
              f"alerts: {codes}")
        info("camera off for 6 s")
        cam.go_offline()
        time.sleep(6)
        cam.go_online()
        runs_before = len({r["run_id"] for r in q("SELECT run_id FROM audio_files")})
        ok = wait(lambda: len({r["run_id"] for r in q("SELECT run_id FROM audio_files")}) > runs_before
                  and len(q("SELECT 1 FROM audio_files")) >= 6, 180, "sound files of a recording run after the outage")
        check("recording with sound resumed after the camera outage", ok)
        wait(lambda: uncopied() == 0, 60, "the copies")
        stop_all(NEW)
        sound_sent = cam.sound

    # the copier may still have had the last files to copy: one more pass
    start(NEW, "new-archive", "archive", "run", "--config", str(cfg_path), "--allow-same-volume")
    wait(lambda: uncopied() == 0 and not q(
        "SELECT 1 FROM audio_files au WHERE NOT EXISTS (SELECT 1 FROM archive_copies a WHERE a.segment_id=au.segment_id "
        "AND a.kind='audio' AND a.sha256=au.sha256 AND a.state='VERIFIED')"), 120, "every file copied to the drive")
    for p in procs:
        p.terminate()
        p.wait(30)
    procs.clear()

    # ------------------------------------------------------------------ 4. what was recorded
    print("\n== 4. What the new program recorded", flush=True)
    rows = [dict(r) for r in q("SELECT * FROM audio_files ORDER BY run_id, seq")]
    check("sound files are the camera's L16: pcm_s16be, 16000 Hz, 1 channel",
          bool(rows) and all((r["codec"], r["sample_rate"], r["channels"]) == ("pcm_s16be", 16000, 1) for r in rows),
          f"{len(rows)} files; {sorted({(r['codec'], r['sample_rate'], r['channels']) for r in rows})}")
    check("every sound file is sealed and goes with a video file",
          all(r["state"] in ("FINALIZED", "INTERRUPTED") and r["segment_id"] and r["sha256"] for r in rows),
          str(sorted({r["state"] for r in rows})))
    by_run: dict[str, list[dict]] = {}
    for r in rows:
        by_run.setdefault(r["run_id"], []).append(r)
    exact = True
    for rid, rr in by_run.items():
        payload = b"".join(mka.read_file(spool / r["rel_path"]).payload for r in rr)
        at = pcm.locate(payload[: pcm.BYTES_PER_SECOND * 3])
        same = at is not None and sound_sent[at: at + len(payload)] == payload
        exact = exact and same
        info(f"run {rid}: {len(rr)} sound files, {len(payload)} bytes ({len(payload) / pcm.BYTES_PER_SECOND:.1f} s), "
             f"{'exactly the bytes the camera sent from byte ' + str(at) if same else 'NOT what the camera sent'}; "
             f"warnings {sorted({w for r in rr for w in json.loads(r['warnings'] or '[]')})}")
    check("stored sound is byte for byte what the test camera sent, in every recording run", exact and len(by_run) >= 2,
          f"{len(by_run)} recording runs with sound")
    src = [json.loads(r["detail"]) for r in q("SELECT detail FROM events WHERE code='audio_source' ORDER BY event_id")]
    check("the log says what the camera sent and that its own sound is kept",
          len(src) >= 2 and all(d["camera_sound"]["codec"] == "pcm_s16be" and d["camera_sound_kept"] is True
                                and d["converted_by_recorder"] is True for d in src),
          src[0]["statement"][:230] if src else "no audio_source event")
    bad = q("SELECT code, message FROM events WHERE severity IN ('error','critical') AND event_id > "
            "(SELECT MAX(event_id) FROM events WHERE code='audio_enabled')")
    check("no error entries in the log since sound was switched on", not bad,
          "; ".join(f"{b['code']}: {b['message'][:80]}" for b in bad[:4]))
    corrupt = q("SELECT rel_path FROM segments WHERE state='CORRUPT'")
    check("no recording was sealed as damaged", not corrupt, ", ".join(r["rel_path"] for r in corrupt[:4]))
    copies = q("SELECT kind, COUNT(*) n FROM archive_copies WHERE state='VERIFIED' GROUP BY kind")
    info("archive copies: " + ", ".join(f"{r['kind']} {r['n']}" for r in copies))
    check("every sound file has a verified copy on the archive drive",
          {r["kind"]: r["n"] for r in copies}.get("audio", 0) == len(rows), f"{len(rows)} sound files")

    # ------------------------------------------------------------------ 5. checks of the whole
    print("\n== 5. The whole log, the drive and a review drive", flush=True)
    sentinel_verify_log(NEW, 0, "new program: the log (old and new entries) and every file, against the drive",
                        "--anchors-from", str(drive))
    independent(0, "independent verifier: the log", "ledger", str(db), "--anchors-from", str(drive), "--camera", "CAM01")
    independent(0, "independent verifier: the archive drive", "drive", str(drive))
    review = site / "review"
    review.mkdir()
    r = run(NEW, "export", "run", "--config", str(cfg_path), "--target", str(review), "--operator-id", "rehearsal",
            "--allow-same-volume", timeout=900)
    made = list(review.glob("Manifests/*/Export_Manifest.json"))
    check("new program made a review drive", r.returncode == 0 and bool(made),
          (r.stdout or r.stderr).strip().splitlines()[-1][:200] if (r.stdout or r.stderr).strip() else "")
    if made:
        man = json.loads(made[0].read_text("utf-8"))
        native = [f for d in man["derivatives"] for f in d["audio"].get("native_sound_files", [])]
        check("review drive: the videos name the camera's own sound files", bool(native) and all(
            (review / f["path"]).exists() for f in native), f"{len(native)} references to sound files")
        state = (man.get("sound") or {}).get("statement", "")
        check("review drive says the sound in the videos is the recorder's copy and where the camera's own is",
              "lossy AAC listening copy" in state and "kept unchanged" in state, state[:260])
        one = next(iter(review.rglob("*.mka")), None)
        if one is not None:
            pr = subprocess.run([str(FFPROBE), "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels",
                                 "-of", "csv=p=0", str(one)], capture_output=True, text=True, timeout=60)
            check("a sound file on the review drive plays as 16 kHz PCM", pr.stdout.strip() == "pcm_s16be,16000,1",
                  f"{one.name}: {pr.stdout.strip()}")
        independent(0, "independent verifier: the review drive", "drive", str(review))

    # ------------------------------------------------------------------ 6. going back is not possible
    print("\n== 6. For information: the old program on the log now (why there is no going back)", flush=True)
    r = run(OLD, "ledger", "verify", "--config", str(cfg_path))
    head = next((ln for ln in (r.stdout or "").splitlines() if ln.strip()), "")
    info(f"old program's check of the log after native sound was recorded: exit {r.returncode}: {head}")

    failed = [n for n, ok, _ in results if not ok]
    print(f"\nREHEARSAL {old_v} -> {new_v}: {'PASS' if not failed else 'FAIL'} "
          f"({len(results) - len(failed)} of {len(results)})", flush=True)
    for n in failed:
        print(f"  failed: {n}")
    return 0 if not failed else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
    sys.exit(code)
