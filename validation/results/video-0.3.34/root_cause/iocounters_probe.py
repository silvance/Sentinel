"""Does Windows count FFmpeg's socket reads in its process I/O counters, during stream analysis?"""
import ctypes, subprocess, sys, threading, time, shutil
from ctypes import wintypes
from pathlib import Path
class IO(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOp", "WriteOp", "OtherOp", "ReadBytes", "WriteBytes", "OtherBytes")]
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.POINTER(IO)]
repo = Path(sys.argv[1]); ref = Path(sys.argv[2]); out = Path(sys.argv[3]); ffmpeg = sys.argv[4]
shutil.rmtree(out, ignore_errors=True); out.mkdir(parents=True)
cam = subprocess.Popen([sys.executable, str(repo / "validation/tests/video/testcamera.py"), str(ref), "--log",
                        str(out / "camera.json")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
port = int(cam.stdout.readline().split()[1]); t0 = time.time()
def cmd(c): cam.stdin.write(c + "\n"); cam.stdin.flush(); print(f"{time.time()-t0:6.2f} camera {c}", flush=True)
time.sleep(2); cmd("freeze"); time.sleep(0.5)
run = out / "run"; run.mkdir()
argv = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "warning", "-rw_timeout", "30000000", "-f", "mpegts",
        "-i", f"tcp://127.0.0.1:{port}", "-map", "0:v:0", "-c", "copy", "-f", "segment", "-segment_format", "mpegts",
        "-segment_time", "4", "-reset_timestamps", "0", "-progress", "pipe:1", "-stats_period", "1", str(run / "seg_%06d.ts")]
p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
print(f"{time.time()-t0:6.2f} launched", flush=True)
def rd():
    for raw in p.stdout:
        if raw.startswith(b"out_time_us"): print(f"{time.time()-t0:6.2f} {raw.decode().strip()}", flush=True)
threading.Thread(target=rd, daemon=True).start()
h = int(p._handle)
end = time.time() + 22
resumed = False
while time.time() < end:
    io = IO(); k32.GetProcessIoCounters(h, ctypes.byref(io))
    print(f"{time.time()-t0:6.2f} read={io.ReadOp}/{io.ReadBytes} write={io.WriteOp}/{io.WriteBytes} other={io.OtherOp}/{io.OtherBytes}", flush=True)
    if not resumed and time.time() - t0 > 8: cmd("resume"); resumed = True
    time.sleep(0.5)
p.stdin.write(b"q"); p.stdin.flush(); p.wait(10); cmd("quit"); cam.wait(10)
