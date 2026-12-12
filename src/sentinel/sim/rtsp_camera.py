"""An RTSP camera that sends H.264 video and G.711 or L16 sound whose every byte is known (development and tests
only).

Native camera sound (2026-12-11) is kept exactly as the camera sends it. The other simulators send MPEG-TS or NUT
over TCP; real cameras send RTP inside RTSP, and FFmpeg's RTSP/RTP reader is part of the path the sound takes.
This camera speaks enough RTSP (RFC 2326: OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, TEARDOWN; RTP and RTCP
interleaved on the RTSP connection, as with ``rtsp_transport = "tcp"``) for FFmpeg to record it:

* video: an H.264 test picture made once by FFmpeg and sent again and again (RFC 6184 packets: single NAL units,
  or FU-A fragments for large ones), 90 kHz time stamps;
* sound: G.711 µ-law (payload type 0) or A-law (8), 8000 Hz, 160 bytes (20 ms) per RTP packet, generated in
  Python (``sentinel.sim.g711``). Byte ``n`` of the sound is sample ``n`` since the camera was started, and its
  RTP time stamp is ``n`` (plus a random start): a camera whose clock keeps running whether anyone listens;
* or (``law="l16"``, 2026-12-12) sound as the deployed SentinelCam sends it: ``a=rtpmap:97 L16/16000/1``, 16-bit
  big-endian samples (RFC 3551), 16000 Hz, mono, 320 samples = 640 bytes (20 ms) per RTP packet, generated in
  Python (``sentinel.sim.pcm``). Bytes ``2n`` and ``2n+1`` are sample ``n``; the RTP time stamp counts samples;
* RTCP sender reports for both streams every second (FFmpeg uses them to put sound and picture on one timeline).

Every sound packet sent is remembered (``sent``: per connection, the byte offsets in the order sent; a packet is
``packet_bytes`` long) so a test
can compare what was recorded with what was sent. Faults: ``pause(s)`` (the connection stays open, nothing is
sent for ``s`` seconds; the clock runs on, so the sound skips that time), ``drop()`` (close every connection: the
camera reboots), ``go_offline()`` / ``go_online()`` (refuse connections).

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

from . import g711, pcm

NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
AUDIO_PACKET = 160          # bytes = samples = 20 ms at 8000 Hz (G.711)
L16_PACKET = 640            # bytes = 320 samples = 20 ms at 16000 Hz (L16, as the SentinelCam sends it)
L16_PT = 97                 # the SentinelCam's dynamic payload type for L16
FPS = 15
MTU = 1400


def _h264_clip(ffmpeg: str, seconds: int, size: str, fps: int) -> bytes:
    """An Annex-B H.264 test picture with an access unit delimiter before every picture, one key picture a
    second (so the clip can be repeated: it starts and ends on a whole group of pictures)."""
    cp = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "lavfi",
                         "-i", f"testsrc2=size={size}:rate={fps}", "-t", str(seconds), *_encoder(ffmpeg, fps),
                         "-bsf:v", "h264_metadata=aud=insert", "-f", "h264", "-"],
                        capture_output=True, timeout=120, check=False, **NO_WINDOW)
    if cp.returncode != 0 or not cp.stdout:
        raise RuntimeError(f"could not make the test picture: {cp.stderr.decode('utf-8', 'replace')[-300:]}")
    return cp.stdout


def _encoder(ffmpeg: str, fps: int) -> list[str]:
    cp = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=60, check=False,
                        **NO_WINDOW)
    names = cp.stdout.decode("utf-8", "replace")
    if " libopenh264 " in names:
        return ["-c:v", "libopenh264", "-b:v", "400k", "-g", str(fps)]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-b:v", "400k", "-g", str(fps),
            "-pix_fmt", "yuv420p", "-bf", "0"]


def _nal_units(stream: bytes) -> list[bytes]:
    out, i, n = [], 0, len(stream)
    starts = []
    while True:
        j = stream.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        nal = stream[s:e]
        while nal.endswith(b"\x00") and k + 1 < len(starts):
            nal = nal[:-1]                  # the zero byte of a 4-byte start code
        if nal:
            out.append(nal)
    return out


def _access_units(stream: bytes) -> tuple[list[list[bytes]], bytes, bytes]:
    """Pictures (lists of NAL units, delimiters left out), and the first SPS and PPS."""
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
class _Client:
    sock: socket.socket
    lock: threading.Lock = field(default_factory=threading.Lock)
    channels: dict[int, int] = field(default_factory=dict)        # track -> interleaved RTP channel
    playing: bool = False
    closed: bool = False
    sent: list[int] = field(default_factory=list)                  # sound byte offsets, in the order sent
    seq: dict[int, int] = field(default_factory=lambda: {0: random.randint(0, 30000), 1: random.randint(0, 30000)})
    packets: dict[int, int] = field(default_factory=lambda: {0: 0, 1: 0})
    octets: dict[int, int] = field(default_factory=lambda: {0: 0, 1: 0})


class RtspG711Camera:
    def __init__(self, port: int = 0, law: str = "mulaw", ffmpeg: str = "ffmpeg", seconds_of_sound: int = 900,
                 size: str = "320x240", fps: int = FPS, host: str = "127.0.0.1") -> None:
        if law not in ("mulaw", "alaw", "l16"):
            raise ValueError("law must be 'mulaw', 'alaw' or 'l16'")
        self.law, self.ffmpeg, self.host, self.port = law, ffmpeg, host, port
        self.payload_type = {"mulaw": 0, "alaw": 8, "l16": L16_PT}[law]
        self.size, self.fps = size, fps
        if law == "l16":
            self.rate, self.sample_bytes, self.packet_bytes = pcm.RATE, pcm.SAMPLE_BYTES, L16_PACKET
            self.sound = pcm.generate(seconds_of_sound)
        else:
            self.rate, self.sample_bytes, self.packet_bytes = g711.RATE, 1, AUDIO_PACKET
            self.sound = g711.generate(seconds_of_sound, law)
        self._aus: list[list[bytes]] = []
        self._sps = self._pps = b""
        self._listener: socket.socket | None = None
        self._clients: list[_Client] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._paused_until = 0.0
        self.online = True
        self.connections: list[_Client] = []
        self.ssrc = {0: random.getrandbits(32), 1: random.getrandbits(32)}
        self.ts0 = {0: random.getrandbits(31), 1: random.getrandbits(31)}
        self.t0 = 0.0

    # ------------------------------------------------------------------ control
    @property
    def url(self) -> str:
        return f"rtsp://{self.host}:{self.port}/stream"

    def start(self) -> RtspG711Camera:
        clip = _h264_clip(self.ffmpeg, 4, self.size, self.fps)
        self._aus, self._sps, self._pps = _access_units(clip)
        if not self._aus or not self._sps or not self._pps:
            raise RuntimeError("the test picture has no pictures or parameter sets")
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform != "win32":
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(4)
        srv.settimeout(0.2)
        self.port = srv.getsockname()[1]
        self._listener = srv
        self.t0 = time.monotonic()
        for target, name in ((self._accept_loop, "rtsp-accept"), (self._send_loop, "rtsp-send")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self) -> None:
        self._stop.set()
        self.drop()
        if self._listener is not None:
            self._listener.close()
        for t in self._threads:
            t.join(5)

    def __enter__(self) -> RtspG711Camera:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def pause(self, seconds: float) -> None:
        """Send nothing for ``seconds`` on open connections (the camera's clock keeps running)."""
        self._paused_until = time.monotonic() + seconds

    def drop(self) -> None:
        with self._lock:
            clients, self._clients = self._clients, []
        for c in clients:
            self._close(c)

    def go_offline(self) -> None:
        self.online = False
        self.drop()

    def go_online(self) -> None:
        self.online = True

    def sample_now(self) -> int:
        """The camera's sound clock now, in samples since it started."""
        return int((time.monotonic() - self.t0) * self.rate)

    def byte_now(self) -> int:
        """The camera's sound clock now, as a byte offset into ``sound``."""
        return self.sample_now() * self.sample_bytes

    # ------------------------------------------------------------------ RTSP
    def _accept_loop(self) -> None:
        assert self._listener is not None
        while not self._stop.is_set():
            try:
                s, _ = self._listener.accept()
            except (TimeoutError, OSError):
                continue
            if not self.online:
                s.close()
                continue
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c = _Client(s)
            with self._lock:
                self._clients.append(c)
                self.connections.append(c)
            threading.Thread(target=self._serve, args=(c,), name="rtsp-client", daemon=True).start()

    def _close(self, c: _Client) -> None:
        c.closed = True
        c.playing = False
        try:
            c.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            c.sock.close()
        except OSError:
            pass

    def _sdp(self) -> str:
        sprop = base64.b64encode(self._sps).decode() + "," + base64.b64encode(self._pps).decode()
        rtpmap = {"mulaw": "PCMU/8000", "alaw": "PCMA/8000", "l16": f"L16/{pcm.RATE}/1"}[self.law]
        return ("v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Sentinel G.711 test camera\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\n"
                "a=control:*\r\n"
                "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
                f"a=fmtp:96 packetization-mode=1;profile-level-id={self._sps[1:4].hex()};sprop-parameter-sets={sprop}\r\n"
                "a=control:trackID=0\r\n"
                f"m=audio 0 RTP/AVP {self.payload_type}\r\na=rtpmap:{self.payload_type} {rtpmap}\r\n"
                "a=control:trackID=1\r\n")

    def _serve(self, c: _Client) -> None:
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
                    if buf[:1] == b"$":                       # RTCP receiver reports from the client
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

    def _request(self, c: _Client, head: str) -> None:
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
            extra = "Session: 12345678\r\nRange: npt=0.000-\r\n"
            self._reply(c, cseq, "200 OK", extra)
            self._sender_reports(c, time.monotonic())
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

    def _reply(self, c: _Client, cseq: str, status: str, extra: str = "", body: str = "") -> None:
        msg = f"RTSP/1.0 {status}\r\nCSeq: {cseq}\r\n{extra}"
        if body:
            msg += f"Content-Length: {len(body.encode())}\r\n"
        msg += "\r\n" + body
        self._send(c, msg.encode())

    def _send(self, c: _Client, data: bytes) -> bool:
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
    def _rtp(self, c: _Client, track: int, ts: int, payload: bytes, marker: bool) -> bool:
        ch = c.channels.get(track)
        if ch is None:
            return True
        pt = 96 if track == 0 else self.payload_type
        c.seq[track] = (c.seq[track] + 1) & 0xFFFF
        head = struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | pt, c.seq[track], ts & 0xFFFFFFFF,
                           self.ssrc[track])
        pkt = head + payload
        c.packets[track] += 1
        c.octets[track] += len(payload)
        return self._send(c, struct.pack(">cBH", b"$", ch, len(pkt)) + pkt)

    def _rtp_ts(self, track: int, mono: float) -> int:
        rate = 90000 if track == 0 else self.rate
        return (self.ts0[track] + int(round((mono - self.t0) * rate))) & 0xFFFFFFFF

    def _sender_reports(self, c: _Client, mono: float) -> None:
        wall = time.time() - (time.monotonic() - mono)
        for track, ch in list(c.channels.items()):
            ts = self._rtp_ts(track, mono) if track == 0 else (self.ts0[1] + int((mono - self.t0) * self.rate))
            ntp = _ntp(wall)
            sr = struct.pack(">BBHIIIIII", 0x80, 200, 6, self.ssrc[track], ntp >> 32, ntp & 0xFFFFFFFF,
                             ts & 0xFFFFFFFF, c.packets[track], c.octets[track])
            self._send(c, struct.pack(">cBH", b"$", ch + 1, len(sr)) + sr)

    def _video_au(self, c: _Client, au: list[bytes], ts: int) -> None:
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
        audio_n = 0               # next sound packet (whole 20 ms packets since the camera started)
        last_sr = time.monotonic()
        frame_dt = 1.0 / self.fps
        while not self._stop.is_set():
            now = time.monotonic()
            el = now - self.t0
            due_frame = int(el / frame_dt)
            due_audio = int(el * self.rate) // (self.packet_bytes // self.sample_bytes)
            paused = now < self._paused_until
            with self._lock:
                clients = [c for c in self._clients if c.playing and not c.closed]
            while frame <= due_frame:
                if not paused:
                    au = self._aus[frame % len(self._aus)]
                    ts = (self.ts0[0] + frame * 90000 // self.fps) & 0xFFFFFFFF
                    for c in clients:
                        self._video_au(c, au, ts)
                frame += 1
            while audio_n < due_audio:
                off = audio_n * self.packet_bytes
                if not paused and off + self.packet_bytes <= len(self.sound):
                    payload = self.sound[off:off + self.packet_bytes]
                    for c in clients:
                        # the RTP time stamp counts samples (G.711: one byte each; L16: two bytes each)
                        if self._rtp(c, 1, self.ts0[1] + off // self.sample_bytes, payload, False):
                            c.sent.append(off)
                audio_n += 1
            if not paused and now - last_sr >= 1.0:
                last_sr = now
                for c in clients:
                    self._sender_reports(c, now)
            time.sleep(0.005)


RtspCamera = RtspG711Camera          # the same camera; the name says G.711 for history (it also sends L16)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="RTSP test camera with G.711 or L16 sound (development only; 127.0.0.1)")
    ap.add_argument("--port", type=int, default=18554)
    ap.add_argument("--law", choices=("mulaw", "alaw", "l16"), default="mulaw")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args(argv)
    cam = RtspG711Camera(a.port, a.law, a.ffmpeg).start()
    print(f"serving {cam.url} (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        cam.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
