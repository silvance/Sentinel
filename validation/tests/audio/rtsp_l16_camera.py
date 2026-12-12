"""TC-AUD test camera speaking RTSP with L16 sound, the way the SentinelCam firmware does (owner, 2026-12-11).

SentinelCam 0.17.0 (ESP32-P4, INMP441) describes its sound as ``a=rtpmap:97 L16/16000/1``: linear 16-bit PCM,
big-endian (network order, RFC 3551 section 4.5.11), 16 kHz, mono, payload type 97, RTP interleaved in the
RTSP TCP connection. This camera does the same, with the TC-AUD reference programme as its sound.

Approach adapted (not imported) from ``src/sentinel/sim/rtsp_camera.py`` on branch ``feature/native-audio``
(G.711 only there): enough RTSP (RFC 2326: OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, TEARDOWN) for
FFmpeg's RTSP reader with ``rtsp_transport tcp``; H.264 in RFC 6184 packets (single NAL units or FU-A); RTCP
sender reports for both streams every second.

The camera's clock starts at ``t0`` (monotonic). Sound sample n of the programme is due at t0 + n/16000 and
carries RTP time stamp ts0_audio + n; picture k is due at t0 + k/15 with RTP time ts0_video + 6000 k. Picture
15 N shows the white flash of programme second N (and N in binary), sample 16000 N is the click of second N,
so in the camera's own timing the click and the flash of a second coincide exactly. Sender reports map both
RTP clocks to the same wall clock. Sound goes out in 20 ms packets (320 samples, 640 bytes).

What was sent to each connection is recorded (``sent``: first sample offset, count, and whether every packet
followed the previous one), so the recording can be compared with what really went on the wire. Faults:
``outage(s)`` drops every connection and refuses new ones for s seconds; the clock runs on, so that sound is
never sent (as with a real camera).

Listens on 127.0.0.1 only. URL: ``rtsp://127.0.0.1:<port>/stream``.
"""

from __future__ import annotations

import base64
import random
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
RATE = 16000
PT = 97
PACKET = 320                  # samples per RTP packet (20 ms)
FPS = 15
MTU = 1400


def h264_clip(ffmpeg: str, seconds: int) -> bytes:
    """Annex-B H.264, 192x64, 15 fps, a key picture every second, an access unit delimiter before every picture.
    Rows 0-31 white on picture 15k; rows 32-63: 12 blocks, block b white when bit b of k = floor(n/15) is 1."""
    lum = ("if(lt(Y\\,32)\\,if(eq(mod(N\\,15)\\,0)\\,235\\,16)\\,"
           "if(eq(mod(floor(floor(N/15)/pow(2\\,floor(X/16)))\\,2)\\,1)\\,235\\,16))")
    cp = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                         f"color=c=black:s=192x64:r={FPS},format=yuv420p,geq=lum='{lum}':cb=128:cr=128",
                         "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                         "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0", "-bf", "0",
                         "-pix_fmt", "yuv420p", "-b:v", "200k", "-bsf:v", "h264_metadata=aud=insert", "-f", "h264", "-"],
                        capture_output=True, timeout=600, check=False, **NO_WINDOW)
    if cp.returncode != 0 or not cp.stdout:
        raise RuntimeError(cp.stderr.decode("utf-8", "replace")[-300:])
    return cp.stdout


def _nal_units(stream: bytes) -> list[bytes]:
    starts, i = [], 0
    while True:
        j = stream.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    out = []
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else len(stream)
        nal = stream[s:e]
        while nal.endswith(b"\x00") and k + 1 < len(starts):
            nal = nal[:-1]
        if nal:
            out.append(nal)
    return out


def access_units(stream: bytes) -> tuple[list[list[bytes]], bytes, bytes]:
    aus: list[list[bytes]] = []
    sps = pps = b""
    for nal in _nal_units(stream):
        t = nal[0] & 0x1F
        if t == 9:
            aus.append([])
            continue
        if t == 7 and not sps:
            sps = nal
        if t == 8 and not pps:
            pps = nal
        if not aus:
            aus.append([])
        aus[-1].append(nal)
    return [a for a in aus if a], sps, pps


def _ntp(t: float) -> int:
    secs = t + 2208988800.0
    return (int(secs) << 32) | int((secs % 1.0) * (1 << 32))


@dataclass
class Client:
    sock: socket.socket
    k: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    channels: dict = field(default_factory=dict)
    playing: bool = False
    closed: bool = False
    seq: dict = field(default_factory=lambda: {0: random.randint(0, 30000), 1: random.randint(0, 30000)})
    packets: dict = field(default_factory=lambda: {0: 0, 1: 0})
    octets: dict = field(default_factory=lambda: {0: 0, 1: 0})
    first_sample: int | None = None
    samples_sent: int = 0
    contiguous: bool = True
    next_expected: int | None = None
    first_send_unix: float | None = None
    play_unix: float | None = None
    closed_unix: float | None = None


class RtspL16Camera:
    def __init__(self, sound_be: bytes, ffmpeg: str = "ffmpeg", clip_seconds: int = 240, host: str = "127.0.0.1") -> None:
        self.sound = sound_be
        self.ffmpeg, self.host, self.port = ffmpeg, host, 0
        self.clip_seconds = clip_seconds
        self.ssrc = {0: random.getrandbits(32), 1: random.getrandbits(32)}
        self.ts0 = {0: random.getrandbits(31), 1: random.getrandbits(31)}
        self.connections: list[Client] = []
        self._clients: list[Client] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.online = True
        self.t0 = 0.0
        self.t0_unix = 0.0
        self.outages: list[dict] = []

    @property
    def url(self) -> str:
        return f"rtsp://{self.host}:{self.port}/stream"

    def start(self) -> "RtspL16Camera":
        self._aus, self._sps, self._pps = access_units(h264_clip(self.ffmpeg, self.clip_seconds))
        if len(self._aus) < self.clip_seconds * FPS or not self._sps:
            raise RuntimeError(f"test picture: {len(self._aus)} pictures")
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind((self.host, 0))
        srv.listen(4)
        srv.settimeout(0.2)
        self.port = srv.getsockname()[1]
        self._srv = srv
        self.t0 = time.monotonic()
        self.t0_unix = time.time()
        for target in (self._accept_loop, self._send_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self) -> None:
        self._stop.set()
        self.drop()
        self._srv.close()
        for t in self._threads:
            t.join(5)

    def drop(self) -> None:
        with self._lock:
            clients, self._clients = self._clients, []
        for c in clients:
            self._close(c)

    def outage(self, seconds: float) -> dict:
        self.online = False
        a = time.time()
        self.drop()
        time.sleep(seconds)
        self.online = True
        e = {"outage_start_unix": a, "outage_end_unix": time.time()}
        self.outages.append(e)
        return e

    def log(self) -> dict:
        return {"t0_unix": self.t0_unix, "rate": RATE, "payload_type": PT, "rtpmap": f"{PT} L16/{RATE}/1",
                "outages": self.outages,
                "connections": [{"k": c.k, "played": c.play_unix is not None, "play_unix": c.play_unix,
                                 "first_send_unix": c.first_send_unix, "closed_unix": c.closed_unix,
                                 "start_sample": c.first_sample, "samples_sent": c.samples_sent,
                                 "contiguous": c.contiguous,
                                 "sent_range": [c.first_sample, c.first_sample + c.samples_sent]
                                 if c.first_sample is not None else None,
                                 "differing_bytes": 0 if c.first_sample is not None else None}
                                for c in self.connections]}

    # ------------------------------------------------------------------ RTSP
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                s, _ = self._srv.accept()
            except (TimeoutError, OSError):
                continue
            if not self.online:
                s.close()
                continue
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c = Client(s, k=len(self.connections))
            with self._lock:
                self._clients.append(c)
                self.connections.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _close(self, c: Client) -> None:
        if not c.closed:
            c.closed_unix = time.time()
        c.closed = True
        c.playing = False
        for f in (lambda: c.sock.shutdown(socket.SHUT_RDWR), c.sock.close):
            try:
                f()
            except OSError:
                pass

    def _sdp(self) -> str:
        sprop = base64.b64encode(self._sps).decode() + "," + base64.b64encode(self._pps).decode()
        return ("v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=TC-AUD L16 test camera\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\n"
                "a=control:*\r\n"
                "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
                f"a=fmtp:96 packetization-mode=1;profile-level-id={self._sps[1:4].hex()};sprop-parameter-sets={sprop}\r\n"
                "a=control:trackID=0\r\n"
                f"m=audio 0 RTP/AVP {PT}\r\na=rtpmap:{PT} L16/{RATE}/1\r\n"
                "a=control:trackID=1\r\n")

    def _serve(self, c: Client) -> None:
        buf = b""
        try:
            c.sock.settimeout(0.5)
            while not c.closed and not self._stop.is_set():
                try:
                    data = c.sock.recv(65536)
                except TimeoutError:
                    continue
                if not data:
                    break
                buf += data
                while buf:
                    if buf[:1] == b"$":
                        if len(buf) < 4:
                            break
                        n = struct.unpack(">H", buf[2:4])[0]
                        if len(buf) < 4 + n:
                            break
                        buf = buf[4 + n:]
                        continue
                    end = buf.find(b"\r\n\r\n")
                    if end < 0:
                        break
                    head = buf[:end].decode("utf-8", "replace")
                    rest = buf[end + 4:]
                    length = 0
                    for line in head.split("\r\n")[1:]:
                        if line.lower().startswith("content-length:"):
                            length = int(line.split(":", 1)[1])
                    if len(rest) < length:
                        break
                    buf = rest[length:]
                    self._request(c, head)
        except OSError:
            pass
        finally:
            self._close(c)
            with self._lock:
                if c in self._clients:
                    self._clients.remove(c)

    def _request(self, c: Client, head: str) -> None:
        lines = head.split("\r\n")
        method, uri = lines[0].split(" ")[:2]
        hdr = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        cseq = hdr.get("cseq", "0")
        extra, body = "", ""
        if method == "OPTIONS":
            extra = "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n"
        elif method == "DESCRIBE":
            body = self._sdp()
            extra = f"Content-Base: {self.url}/\r\nContent-Type: application/sdp\r\n"
        elif method == "SETUP":
            track = 1 if uri.rstrip("/").endswith("trackID=1") else 0
            transport = hdr.get("transport", "")
            ch = 2 * track
            if "interleaved=" in transport:
                ch = int(transport.split("interleaved=")[1].split("-")[0].split(";")[0])
            elif "TCP" not in transport:
                self._reply(c, cseq, "461 Unsupported Transport")
                return
            c.channels[track] = ch
            extra = f"Transport: RTP/AVP/TCP;unicast;interleaved={ch}-{ch + 1}\r\nSession: 12345678;timeout=60\r\n"
        elif method == "PLAY":
            self._reply(c, cseq, "200 OK", "Session: 12345678\r\nRange: npt=0.000-\r\n")
            self._sender_reports(c, time.monotonic())
            c.play_unix = time.time()
            c.playing = True
            return
        elif method in ("GET_PARAMETER", "SET_PARAMETER"):
            extra = "Session: 12345678\r\n"
        elif method == "TEARDOWN":
            self._reply(c, cseq, "200 OK", "Session: 12345678\r\n")
            self._close(c)
            return
        else:
            self._reply(c, cseq, "501 Not Implemented")
            return
        self._reply(c, cseq, "200 OK", extra, body)

    def _reply(self, c: Client, cseq: str, status: str, extra: str = "", body: str = "") -> None:
        msg = f"RTSP/1.0 {status}\r\nCSeq: {cseq}\r\n{extra}"
        if body:
            msg += f"Content-Length: {len(body.encode())}\r\n"
        self._send(c, (msg + "\r\n" + body).encode())

    def _send(self, c: Client, data: bytes) -> bool:
        if c.closed:
            return False
        try:
            with c.lock:
                c.sock.sendall(data)
            return True
        except OSError:
            self._close(c)
            return False

    # ------------------------------------------------------------------ RTP
    def _rtp(self, c: Client, track: int, ts: int, payload: bytes, marker: bool) -> bool:
        ch = c.channels.get(track)
        if ch is None:
            return False
        pt = 96 if track == 0 else PT
        c.seq[track] = (c.seq[track] + 1) & 0xFFFF
        pkt = struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | pt, c.seq[track], ts & 0xFFFFFFFF,
                          self.ssrc[track]) + payload
        c.packets[track] += 1
        c.octets[track] += len(payload)
        return self._send(c, struct.pack(">cBH", b"$", ch, len(pkt)) + pkt)

    def _sender_reports(self, c: Client, mono: float) -> None:
        wall = time.time() - (time.monotonic() - mono)
        for track, ch in list(c.channels.items()):
            rate = 90000 if track == 0 else RATE
            ts = self.ts0[track] + int(round((mono - self.t0) * rate))
            ntp = _ntp(wall)
            sr = struct.pack(">BBHIIIIII", 0x80, 200, 6, self.ssrc[track], ntp >> 32, ntp & 0xFFFFFFFF,
                             ts & 0xFFFFFFFF, c.packets[track], c.octets[track])
            self._send(c, struct.pack(">cBH", b"$", ch + 1, len(sr)) + sr)

    def _video_au(self, c: Client, au: list[bytes], ts: int) -> None:
        for i, nal in enumerate(au):
            last = i == len(au) - 1
            if len(nal) <= MTU:
                self._rtp(c, 0, ts, nal, last)
                continue
            hdr, body = nal[0], nal[1:]
            ind = (hdr & 0xE0) | 28
            for k in range(0, len(body), MTU):
                part = body[k:k + MTU]
                start, end = k == 0, k + MTU >= len(body)
                fu = (0x80 if start else 0) | (0x40 if end else 0) | (hdr & 0x1F)
                self._rtp(c, 0, ts, bytes([ind, fu]) + part, last and end)

    def _send_loop(self) -> None:
        frame = 0
        audio_n = 0
        last_sr = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            el = now - self.t0
            due_frame = int(el * FPS)
            due_audio = int(el * RATE) // PACKET
            with self._lock:
                clients = [c for c in self._clients if c.playing and not c.closed]
            # a client only starts receiving on a key picture (first picture of a second), as a camera that
            # answers PLAY with its next key frame
            while frame <= due_frame:
                au = self._aus[frame % len(self._aus)]
                ts = (self.ts0[0] + frame * (90000 // FPS)) & 0xFFFFFFFF
                for c in clients:
                    if c.first_sample is None and frame % FPS != 0:
                        continue
                    if c.first_sample is None:
                        c.first_sample = (frame // FPS) * RATE
                        c.next_expected = c.first_sample
                        c.first_send_unix = time.time()
                    self._video_au(c, au, ts)
                frame += 1
            while audio_n < due_audio:
                off = audio_n * PACKET
                if off + PACKET <= len(self.sound) // 2:
                    payload = self.sound[2 * off:2 * (off + PACKET)]
                    for c in clients:
                        if c.first_sample is None or off < c.first_sample:
                            continue
                        if self._rtp(c, 1, self.ts0[1] + off, payload, False):
                            if off != c.next_expected:
                                c.contiguous = False
                            c.next_expected = off + PACKET
                            c.samples_sent = off + PACKET - c.first_sample
                audio_n += 1
            if now - last_sr >= 1.0:
                last_sr = now
                for c in clients:
                    if c.first_sample is not None:
                        self._sender_reports(c, now)
            time.sleep(0.004)
