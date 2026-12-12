"""Root-cause probe for F-VID-1: what does FFmpeg's -progress say on a connection made during a camera freeze?"""
import json, subprocess, sys, threading, time, shutil
from pathlib import Path

repo = Path(sys.argv[1]); ref = Path(sys.argv[2]); out = Path(sys.argv[3]); ffmpeg = sys.argv[4]
import os; LOGLEVEL = os.environ.get("LL", "warning"); EXTRA = os.environ.get("EXTRA", "").split()
freeze_before_connect = float(sys.argv[5]) if len(sys.argv) > 5 else 14.0
shutil.rmtree(out, ignore_errors=True); out.mkdir(parents=True)
cam = subprocess.Popen([sys.executable, str(repo / "validation/tests/video/testcamera.py"), str(ref), "--log",
                        str(out / "camera.json")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
port = int(cam.stdout.readline().split()[1])
t0 = time.time()
def cmd(c):
    cam.stdin.write(c + "\n"); cam.stdin.flush(); print(f"{time.time()-t0:7.2f} camera {c}", flush=True)
time.sleep(3)
if not os.environ.get("NOFREEZE"): cmd("freeze")
time.sleep(1)
run = out / "run"; run.mkdir()
argv = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", LOGLEVEL, "-rw_timeout", "10000000", *EXTRA, "-f", "mpegts",
        "-i", f"tcp://127.0.0.1:{port}", "-map", "0:v:0", "-an", "-dn", "-sn", "-c", "copy", "-f", "segment",
        "-segment_format", "mpegts", "-segment_format_options", "flush_packets=1", "-segment_time", "4",
        "-reset_timestamps", "0", "-segment_list", str(run / "segments.csv"), "-segment_list_type", "csv",
        "-progress", "pipe:1", "-stats_period", "1", str(run / "seg_%06d.ts")]
tl = time.time()
p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
print(f"{tl-t0:7.2f} ffmpeg launched", flush=True)
def rd(stream, tag):
    for raw in stream:
        line = raw.decode("utf-8", "replace").rstrip()
        if tag == "err" or line.startswith(("out_time_us", "frame=", "progress", "total_size")):
            print(f"{time.time()-t0:7.2f} {tag} {line}", flush=True)
threading.Thread(target=rd, args=(p.stdout, "out"), daemon=True).start()
threading.Thread(target=rd, args=(p.stderr, "err"), daemon=True).start()
def sizes():
    while p.poll() is None:
        fs = sorted((f.name, f.stat().st_size) for f in run.glob("seg_*.ts"))
        print(f"{time.time()-t0:7.2f} files {fs}", flush=True); time.sleep(1)
threading.Thread(target=sizes, daemon=True).start()
time.sleep(freeze_before_connect)
if not os.environ.get("NOFREEZE"): cmd("resume")
time.sleep(12)
p.stdin.write(b"q"); p.stdin.flush(); p.wait(10)
print(f"{time.time()-t0:7.2f} ffmpeg exit {p.returncode}")
print((run / "segments.csv").read_text() if (run / "segments.csv").exists() else "no list")
cmd("quit"); cam.wait(10)
