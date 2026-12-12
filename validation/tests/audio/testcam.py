"""TC-AUD test camera: H.264 video plus G.711 sound whose every byte is known, sent in real time on loopback.

Why NUT and not MPEG-TS: MPEG-TS has no registered stream type for G.711. FFmpeg (both the system 9.0.1 build
and Sentinel's bundled 9.0.2 LGPL build, measured 2026-12-11) writes pcm_mulaw/pcm_alaw into MPEG-TS as stream
type 0x06 with no descriptor, and reads it back as a *data* stream (``bin_data``), not as sound. A G.711 camera
simulated over MPEG-TS would therefore test "no sound". Sentinel's configuration accepts ``input_format =
"nut"`` for development sources (src/sentinel/config.py ALLOWED_INPUT_FORMATS); NUT carries pcm_mulaw/pcm_alaw
as sound, so the recorder's FFmpeg gets G.711 exactly as its RTSP/RTP reader would hand it over (decoded
codec pcm_mulaw, 8000 Hz, mono). Not exercised: RTSP, RTP depacketisation, RTCP sender reports (real cameras).
``fmt="mpegts"`` is kept to reproduce the MPEG-TS case (TC-AUD-10).

The camera's clock: the reference programme's sample s "happens" at t0 + s/8000 (t0 = camera start). A client
that connects at time t is served from the next whole second S = ceil(t - t0) of the programme (the camera waits
until t0 + S), by a new encoder of its own, so the sound it gets is "live": what was not sent while nobody was
connected (an outage) is lost, as with a real camera.

Per connection, everything sent is also written to ``sent_<k>.<fmt>`` (the ground truth of what went on the
wire), and ``connections`` notes: start second S, wall time of the encoder start and of the first byte sent,
bytes sent, end time.

Video: 192x64, 15 fps, H.264 (libx264), one key picture a second. Rows 0-31: white on the first picture of
every second (picture 15k), black otherwise - the visual marker that goes with the audio click at sample
8000*(S+k). Rows 32-63: 12 blocks of 16 pixels, block b white when bit b (least significant left) of the
programme second S + floor(n/15) is 1.
"""

from __future__ import annotations

import json
import math
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
FPS = 15


class TestCamera:
    def __init__(self, ref_codes: Path, outdir: Path, law: str = "mulaw", fmt: str = "nut",
                 ffmpeg: str = "ffmpeg", host: str = "127.0.0.1") -> None:
        if law not in ("mulaw", "alaw") or fmt not in ("nut", "mpegts"):
            raise ValueError("law: mulaw|alaw; fmt: nut|mpegts")
        self.codes = ref_codes.read_bytes()
        self.outdir, self.law, self.fmt, self.ffmpeg, self.host = outdir, law, fmt, ffmpeg, host
        self.port = 0
        self.t0 = 0.0
        self.offline = False
        self.connections: list[dict] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._live: list[tuple[socket.socket, subprocess.Popen]] = []
        self._srv: socket.socket | None = None
        self._threads: list[threading.Thread] = []

    @property
    def url(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    def start(self) -> "TestCamera":
        self.outdir.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind((self.host, 0))
        srv.listen(4)
        srv.settimeout(0.2)
        self.port = srv.getsockname()[1]
        self._srv = srv
        self.t0 = time.time()
        threading.Thread(target=self._accept, daemon=True, name="testcam-accept").start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.drop()
        if self._srv:
            self._srv.close()
        for t in self._threads:
            t.join(10)
        (self.outdir / "camera_log.json").write_text(json.dumps(
            {"t0_unix": self.t0, "law": self.law, "fmt": self.fmt, "connections": self.connections}, indent=1), "utf-8")

    # ------------------------------------------------------------------ faults
    def drop(self) -> None:
        """Close every connection and stop its encoder (camera reboot / network cut)."""
        with self._lock:
            live, self._live = self._live, []
        for conn, proc in live:
            try:
                conn.close()
            except OSError:
                pass
            if proc.poll() is None:
                proc.kill()

    def outage(self, seconds: float) -> dict:
        """Drop every connection and refuse new ones for ``seconds``."""
        self.offline = True
        t_a = time.time()
        self.drop()
        time.sleep(seconds)
        self.offline = False
        return {"outage_start_unix": t_a, "outage_end_unix": time.time()}

    # ------------------------------------------------------------------ serving
    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()  # type: ignore[union-attr]
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                return
            if self.offline:
                conn.close()
                continue
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            t = threading.Thread(target=self._serve, args=(conn,), daemon=True, name="testcam-client")
            t.start()
            self._threads.append(t)

    def encoder_argv(self, S: int) -> list[str]:
        lum = (f"if(lt(Y\\,32)\\,if(eq(mod(N\\,{FPS})\\,0)\\,235\\,16)\\,"
               f"if(eq(mod(floor(({S}+floor(N/{FPS}))/pow(2\\,floor(X/16)))\\,2)\\,1)\\,235\\,16))")
        mux = ["-f", "nut"] if self.fmt == "nut" else ["-f", "mpegts"]
        return [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-re", "-f", "lavfi", "-i", f"color=c=black:s=192x64:r={FPS},format=yuv420p,geq=lum='{lum}':cb=128:cr=128",
                "-re", "-f", self.law, "-ar", "8000", "-ac", "1", "-i", "pipe:0",
                "-map", "0:v", "-map", "1:a",
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", str(FPS),
                "-keyint_min", str(FPS), "-sc_threshold", "0", "-bf", "0", "-pix_fmt", "yuv420p",
                "-x264-params", "repeat-headers=1", "-b:v", "200k",
                "-c:a", "copy", *mux, "-flush_packets", "1", "pipe:1"]

    def _serve(self, conn: socket.socket) -> None:
        t_acc = time.time()
        S = int(math.ceil(t_acc - self.t0 + 0.05))
        rec: dict = {"k": len(self.connections), "accepted_unix": t_acc, "start_second": S,
                     "start_sample": S * 8000}
        with self._lock:
            self.connections.append(rec)
        wait = self.t0 + S - time.time()
        if wait > 0:
            time.sleep(wait)
        proc = subprocess.Popen(self.encoder_argv(S), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, **NO_WINDOW)
        rec["encoder_start_unix"] = time.time()
        with self._lock:
            self._live.append((conn, proc))

        def feed() -> None:
            try:
                proc.stdin.write(self.codes[S * 8000:])  # type: ignore[union-attr]
                proc.stdin.close()  # type: ignore[union-attr]
            except OSError:
                pass

        threading.Thread(target=feed, daemon=True).start()
        sent = 0
        tee = (self.outdir / f"sent_{rec['k']}.{'nut' if self.fmt == 'nut' else 'ts'}").open("wb")
        try:
            while not self._stop.is_set():
                data = proc.stdout.read1(65536)  # type: ignore[union-attr]
                if not data:
                    break
                if sent == 0:
                    rec["first_byte_sent_unix"] = time.time()
                tee.write(data)
                tee.flush()
                conn.sendall(data)
                sent += len(data)
        except OSError:
            pass
        finally:
            tee.close()
            rec["bytes_sent"] = sent
            rec["ended_unix"] = time.time()
            if proc.poll() is None:
                proc.kill()
            try:
                conn.close()
            except OSError:
                pass
