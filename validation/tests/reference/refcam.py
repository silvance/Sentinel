"""The reference camera: a known source that speaks RTSP the way the deployed SentinelCam does.

    python refcam.py DATASET --log sent.jsonl [--host 127.0.0.1] [--port 8554] [--stream stream0]
           [--user NAME] [--script FILE] [--no-counter] [--server-name NAME] [--boot-seconds 60]

A live camera has no ground truth for what it sent. This program does: every picture and every sound byte it
sends is known beforehand (``make_reference.py``, ``refsignal.py``), and it writes down what it sent to each
connection. A recording made from it can then be compared with what was sent (``refcheck.py``).

Python standard library only. It runs on any computer on the test network; it needs the data set folder and
the four ``ref*.py`` files beside it, nothing else.

The wire format follows the camera's firmware source (SentinelCam, ``components/camcore/src/rtsp_server.c``,
``rtp.c``, ``publish.c``, ``media_bus.c``; read 2026-12-14):

* RTSP 1.0 over TCP: OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN, GET_PARAMETER, SET_PARAMETER; the
  same replies, headers and status codes (461 for a transport that is not RTP/AVP/TCP, 454, 455, 404, 501
  with Allow); session id of 16 hex digits with ``timeout=60``; optional Digest login (MD5, no qop).
* The same SDP: H.264 as payload type 96 with ``packetization-mode=1``, ``profile-level-id`` and
  ``sprop-parameter-sets``; ``a=framerate``; sound as ``a=rtpmap:97 L16/16000/1``; ``trackID=0`` and ``1``.
* RTP and RTCP interleaved on the RTSP connection. H.264 per RFC 6184: a NAL unit of up to 1400 bytes as one
  packet, a larger one as FU-A fragments of 1398 bytes; no access unit delimiters; the marker bit on the last
  packet of a picture. Sound: 320 samples (20 ms, 640 bytes) per packet, 16-bit big-endian.
* Time stamps: the picture's RTP time is the camera's uptime in 90 kHz units (it starts near the uptime, not
  at a random number); the sound's RTP time starts at a random number and counts samples. A sender report
  with a CNAME (``cam@<address>``) goes out before the first packet of each stream and every 5 seconds; its
  wall-clock time is the uptime plus an offset fixed at PLAY.
* A new viewer first gets the pictures since the last key picture, at once, then the live pictures; sound
  starts with the first live packet after that. A viewer whose backlog passes 3 MB, or to whom nothing can be
  sent for 5 seconds, is cut off.

Two things differ from the camera on purpose, and both can be switched off:

* every picture carries a counter (``refvideo.counter_nal``), about 40 bytes, so that each coded picture can
  be recognised in a recording (``--no-counter`` sends the data set's pictures unchanged; the loop then repeats
  identical pictures);
* the server calls itself ``SentinelRefCam``, so that it cannot be mistaken for the camera
  (``--server-name SentinelCam`` for a byte-identical SDP).

Timing: picture ``n`` is due ``n / rate`` seconds after the start; sound packet ``m`` when its last sample is
due. The reference keeps running whatever happens to a connection, as a camera does.

Faults, as commands on standard input or as lines ``SECONDS COMMAND [ARGUMENT]`` in ``--script``:

    freeze S       no pictures for S seconds (sound goes on); pictures resume at the next key picture
    audio-drop S   S seconds of sound are never sent (the sound's time stamps jump by as much)
    pause S        nothing is sent for S seconds, connections stay open (a stalled network)
    drop           every connection is closed
    offline S      every connection is closed and new ones are refused for S seconds
    reboot S       as offline; afterwards the camera's uptime and time stamps start again, as after a restart
    quit

The log (``--log``, JSON lines) records the start, every connection, PLAY, what was sent (ranges of picture
numbers and of sound packets per connection, every 10 seconds and at the end), every fault with the picture
and sound position at which it took effect, and pairs of (seconds since start, this computer's clock).
It listens on 127.0.0.1 unless ``--host`` says otherwise. No passwords are written to the log.
"""

from __future__ import annotations

import argparse
import base64
import collections
import hashlib
import json
import os
import select
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refsignal  # noqa: E402
import refvideo  # noqa: E402

PUBLIC = "OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN, GET_PARAMETER, SET_PARAMETER"
SESSION_TIMEOUT_S = 60
SR_INTERVAL_US = 5_000_000
RTP_MAX_PAYLOAD = 1400
SEND_TIMEOUT_S = 5.0
IDLE_TIMEOUT_S = 30.0
QUEUE_BYTES = 3 * 1024 * 1024
MAX_CLIENTS = 6
MAX_AUTH_FAILURES = 6
PT_H264, PT_L16 = 96, 97
VIDEO, AUDIO = 0, 1
CHECKPOINT_S = 10.0


def us_to_90k(us: int) -> int:
    return ((us // 100) * 9 + ((us % 100) * 9) // 100) & 0xFFFFFFFF


def ntp(unix_us: int) -> int:
    unix_us = max(0, unix_us)
    return ((unix_us // 1_000_000 + 2208988800) << 32) | (((unix_us % 1_000_000) << 32) // 1_000_000)


def md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()  # noqa: S324 - RTSP Digest authentication is defined with MD5


class Frame:
    __slots__ = ("kind", "n", "capture_us", "rtp_ts", "nals", "payload", "key", "size")

    def __init__(self, kind: int, n: int, capture_us: int, rtp_ts: int, nals: list[bytes] | None,
                 payload: bytes | None, key: bool) -> None:
        self.kind, self.n, self.capture_us, self.rtp_ts = kind, n, capture_us, rtp_ts
        self.nals, self.payload, self.key = nals, payload, key
        self.size = sum(len(x) for x in nals) if nals is not None else len(payload or b"")


class Track:
    def __init__(self) -> None:
        self.setup = False
        self.sr_sent = self.sent_any = self.skip_sent = False
        self.last_capture_us = self.last_sr_us = 0
        self.ssrc = self.seq = self.pt = 0
        self.rtp_ch, self.rtcp_ch = 0, 1
        self.packets = self.octets = 0
        self.ranges: list[list[int]] = []         # what was sent: [first, last] runs of picture / packet numbers
        self.count = 0

    def note(self, n: int) -> None:
        self.count += 1
        if self.ranges and self.ranges[-1][1] + 1 == n:
            self.ranges[-1][1] = n
        else:
            self.ranges.append([n, n])


class Client:
    def __init__(self, cid: int, sock: socket.socket, peer: str, local_ip: str) -> None:
        self.cid, self.sock, self.peer, self.local_ip = cid, sock, peer, local_ip
        self.cname = f"cam@{local_ip}"
        self.nonce = os.urandom(16).hex()
        self.session = ""
        self.playing = self.closing = self.authed = False
        self.auth_failures = 0
        self.track = {VIDEO: Track(), AUDIO: Track()}
        self.queue: collections.deque[Frame] = collections.deque()
        self.queue_bytes = 0
        self.cond = threading.Condition()
        self.subscribed = self.started = self.overflow = False
        self.want = {VIDEO: False, AUDIO: False}
        self.epoch_offset_us = 0
        self.last_activity = time.monotonic()
        self.rx = b""
        self.rx_skip = 0
        self.why = "closed by peer"


class RefCam:
    def __init__(self, ref: refvideo.Reference, log_path: Path, host: str = "127.0.0.1", port: int = 8554,
                 stream: str = "stream0", user: str = "", password: str = "", counter: bool = True,
                 server_name: str = "SentinelRefCam", realm: str = "SentinelCam", boot_seconds: float = 60.0,
                 log_pictures: bool = False) -> None:
        self.ref, self.host, self.port, self.stream = ref, host, port, stream
        self.counter, self.server_name, self.realm = counter, server_name, realm
        self.user = user
        self.ha1 = md5(f"{user}:{realm}:{password}") if password else ""
        self.fps = ref.fps
        self.signal = refsignal.Signal()
        self.log_pictures = log_pictures
        self._log = log_path.open("a", encoding="utf-8", newline="\n")
        self._log_lock = threading.Lock()
        self.lock = threading.Lock()                # the media bus: subscribers and the cached group of pictures
        self.clients: list[Client] = []
        self.gop: list[Frame] = []
        self.next_cid = 0
        self.stop_event = threading.Event()
        self._stopped = False
        self.listener: socket.socket | None = None
        self.t0 = 0.0                               # monotonic clock at the start of the reference
        self.wall0 = 0.0
        # The camera's own clock: its uptime at reference time boot_ref was boot_us.
        self.boot_ref, self.boot_us = 0.0, int(boot_seconds * 1_000_000)
        self.audio_ts0 = struct.unpack(">I", os.urandom(4))[0]
        self.next_n = self.next_m = 0
        self.freeze_until = self.audio_drop_until = self.pause_until = self.offline_until = -1.0
        self.wait_key = False                       # after a freeze: no pictures until a key picture
        self.reboot_pending = False
        self.script: list[tuple[float, str]] = []
        self.threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ log
    def log(self, event: str, **data: object) -> None:
        rec = {"e": event, "t": round(time.time(), 6), "ref_s": round(self.now(), 6) if self.t0 else 0.0}
        rec.update(data)
        with self._log_lock:
            if self._log.closed:
                return
            self._log.write(json.dumps(rec, separators=(",", ":")) + "\n")
            self._log.flush()

    def now(self) -> float:
        return time.monotonic() - self.t0

    def cam_us(self, ref_s: float) -> int:
        return self.boot_us + int(round((ref_s - self.boot_ref) * 1_000_000))

    # ------------------------------------------------------------------ start / stop
    def start(self) -> RefCam:
        self.t0 = time.monotonic()
        self.wall0 = time.time()
        self._listen()
        t = self.ref.truth
        self.log("start", wall0=self.wall0, host=self.host, port=self.port, stream=self.stream,
                 login=bool(self.ha1), counter=self.counter, server_name=self.server_name,
                 dataset_sha256=t["video_sha256"], loop_pictures=self.ref.loop, pictures_per_second=self.fps,
                 width=t["width"], height=t["height"], boot_us=self.boot_us,
                 sound={"rate": refsignal.RATE, "packet_samples": refsignal.PACKET_SAMPLES},
                 python=sys.version.split()[0], platform=sys.platform)
        for target, name in ((self._accept_loop, "accept"), (self._produce_loop, "camera")):
            th = threading.Thread(target=target, name=name, daemon=True)
            th.start()
            self.threads.append(th)
        return self

    def _listen(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform != "win32":
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(8)
        srv.settimeout(0.2)
        self.port = srv.getsockname()[1]
        self.listener = srv

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self.stop_event.set()
        self._drop_all("the reference camera stopped")
        if self.listener is not None:
            self.listener.close()
        for th in self.threads:
            th.join(5)
        end = time.monotonic() + 5
        while self.clients and time.monotonic() < end:      # let every connection write its last line
            time.sleep(0.02)
        self.log("stop", next_picture=self.next_n, next_sound_packet=self.next_m)
        self._log.close()

    @property
    def url(self) -> str:
        return f"rtsp://{self.host}:{self.port}/{self.stream}"

    # ------------------------------------------------------------------ faults
    def command(self, line: str) -> None:
        parts = line.split()
        if not parts:
            return
        cmd, arg = parts[0].lower(), float(parts[1]) if len(parts) > 1 else 0.0
        now = self.now()
        at = {"picture": self.next_n, "sound_packet": self.next_m}
        if cmd == "freeze":
            self.freeze_until = now + arg
        elif cmd == "audio-drop":
            self.audio_drop_until = now + arg
        elif cmd == "pause":
            self.pause_until = now + arg
        elif cmd == "drop":
            self._drop_all("fault: drop")
        elif cmd in ("offline", "reboot"):
            self.offline_until = now + arg
            self.reboot_pending = cmd == "reboot"
            if self.listener is not None:
                self.listener.close()
                self.listener = None
            self._drop_all(f"fault: {cmd}")
        elif cmd == "quit":
            self.stop_event.set()
            return
        else:
            self.log("unknown_command", line=line)
            return
        self.log("fault", kind=cmd, seconds=arg, **at)

    def _drop_all(self, why: str) -> None:
        with self.lock:
            clients = list(self.clients)
        for c in clients:
            c.why = why
            c.closing = True
            try:
                c.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # ------------------------------------------------------------------ the camera
    def _produce_loop(self) -> None:
        frame_s = 1.0 / self.fps
        packet_s = refsignal.PACKET_SAMPLES / refsignal.RATE
        last_clock = 0.0
        was_frozen = was_paused = was_dropping = False
        while not self.stop_event.is_set():
            now = self.now()
            while self.script and self.script[0][0] <= now:
                self.command(self.script.pop(0)[1])
            if self.offline_until >= 0 and now >= self.offline_until:
                self.offline_until = -1.0
                if self.reboot_pending:
                    self.reboot_pending = False
                    self.boot_ref, self.boot_us = now, 8_000_000
                    self.audio_ts0 = struct.unpack(">I", os.urandom(4))[0]
                    with self.lock:
                        self.gop = []
                try:
                    self._listen()
                    self.log("online", picture=self.next_n, sound_packet=self.next_m, boot_us=self.boot_us)
                except OSError as e:
                    self.log("listen_failed", error=str(e))
                    self.offline_until = now + 1.0
            offline = self.offline_until >= 0
            paused = now < self.pause_until
            if was_paused and not paused:
                with self.lock:
                    for c in self.clients:
                        c.started = False            # as a new viewer: wait for a key picture
                    self.gop = []
                self.log("fault_end", kind="pause", picture=self.next_n, sound_packet=self.next_m)
            was_paused = paused
            # What is due, in the order of its due time.
            while True:
                due_v = self.next_n * frame_s
                due_a = (self.next_m + 1) * packet_s
                if due_v <= now and due_v <= due_a:
                    frozen = due_v < self.freeze_until
                    if was_frozen and not frozen:
                        self.wait_key = True
                    was_frozen = frozen
                    k = self.next_n % self.ref.loop
                    key = self.ref.truth["pictures"][k]["key"]
                    if self.wait_key and key:
                        self.wait_key = False
                        self.log("fault_end", kind="freeze", picture=self.next_n)
                    if not frozen and not self.wait_key and not offline:
                        nals = self.ref.pictures[k]
                        if self.counter:
                            nals = refvideo.with_counter(nals, self.next_n)
                        ts = (us_to_90k(self.boot_us) + int(round((due_v - self.boot_ref) * 90000))) & 0xFFFFFFFF
                        f = Frame(VIDEO, self.next_n, self.cam_us(due_v), ts, nals, None, key)
                        self._publish(f, paused)
                    self.next_n += 1
                elif due_a <= now:
                    start_s = self.next_m * packet_s
                    dropping = start_s < self.audio_drop_until
                    if was_dropping and not dropping:
                        self.log("fault_end", kind="audio-drop", sound_packet=self.next_m)
                    was_dropping = dropping
                    if not dropping and not offline:
                        ts = (self.audio_ts0 + int(round((start_s - self.boot_ref) * refsignal.RATE))) & 0xFFFFFFFF
                        f = Frame(AUDIO, self.next_m, self.cam_us(start_s), ts, None,
                                  self.signal.packet(self.next_m), False)
                        self._publish(f, paused)
                    self.next_m += 1
                else:
                    break
            if now - last_clock >= CHECKPOINT_S:
                last_clock = now
                self.log("clock", next_picture=self.next_n, next_sound_packet=self.next_m)
                with self.lock:
                    clients = [c for c in self.clients if c.playing]
                for c in clients:
                    self._log_sent(c, "sent")
            nxt = min(self.next_n * frame_s, (self.next_m + 1) * packet_s)
            time.sleep(min(0.005, max(0.0, nxt - self.now())))

    def _publish(self, f: Frame, paused: bool) -> None:
        with self.lock:
            if f.kind == VIDEO:
                if f.key:
                    self.gop = [f]
                elif self.gop:
                    self.gop.append(f)
            if paused:
                return
            for c in self.clients:
                if not c.subscribed or c.overflow:
                    continue
                if f.kind == VIDEO:
                    if not c.want[VIDEO]:
                        continue
                    if not c.started:
                        if not f.key:
                            continue
                        c.started = True
                else:
                    if not c.want[AUDIO] or (c.want[VIDEO] and not c.started):
                        continue
                self._push(c, f)

    @staticmethod
    def _push(c: Client, f: Frame) -> None:
        with c.cond:
            if c.queue_bytes + f.size > QUEUE_BYTES:
                c.overflow = True
            else:
                c.queue.append(f)
                c.queue_bytes += f.size
            c.cond.notify()

    def _subscribe(self, c: Client) -> None:
        with self.lock:
            c.want = {VIDEO: c.track[VIDEO].setup, AUDIO: c.track[AUDIO].setup}
            c.started = c.overflow = False
            with c.cond:
                c.queue.clear()
                c.queue_bytes = 0
            if c.want[VIDEO] and self.gop and self.now() >= self.pause_until:
                for f in self.gop:
                    self._push(c, f)
                c.started = not c.overflow
            c.subscribed = True

    def _unsubscribe(self, c: Client) -> None:
        with self.lock:
            c.subscribed = False

    # ------------------------------------------------------------------ connections
    def _accept_loop(self) -> None:
        while not self.stop_event.is_set():
            srv = self.listener
            if srv is None:
                time.sleep(0.05)
                continue
            try:
                s, addr = srv.accept()
            except OSError:
                continue
            with self.lock:
                room = len(self.clients) < MAX_CLIENTS
            if not room:
                self.log("refused", peer=f"{addr[0]}:{addr[1]}", why="too many clients")
                s.close()
                continue
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.settimeout(SEND_TIMEOUT_S)
            try:
                local_ip = s.getsockname()[0]
            except OSError:
                local_ip = "0.0.0.0"
            with self.lock:
                c = Client(self.next_cid, s, f"{addr[0]}:{addr[1]}", local_ip)
                self.next_cid += 1
                self.clients.append(c)
            self.log("connect", c=c.cid, peer=c.peer)
            threading.Thread(target=self._client, args=(c,), name=f"client-{c.cid}", daemon=True).start()

    def _client(self, c: Client) -> None:
        try:
            while not self.stop_event.is_set() and not c.closing:
                if c.playing:
                    if c.overflow:
                        c.why = "cut off: too slow, backlog overflowed"
                        break
                    f = None
                    with c.cond:
                        if not c.queue:
                            c.cond.wait(0.05)
                        if c.queue:
                            f = c.queue.popleft()
                            c.queue_bytes -= f.size
                    if f is not None:
                        try:
                            self._send_frame(c, f)
                        except socket.timeout:
                            c.why = "cut off: send stalled"
                            break
                        except OSError:
                            break
                else:
                    select.select([c.sock], [], [], 0.5)
                if not self._rx_pump(c):
                    break
                if not c.playing:
                    limit = SESSION_TIMEOUT_S + 10 if c.session else IDLE_TIMEOUT_S
                    if time.monotonic() - c.last_activity > limit:
                        c.why = "idle timeout"
                        break
        except (OSError, ValueError):
            pass
        finally:
            self._unsubscribe(c)
            try:
                c.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.sock.close()
            with self.lock:
                if c in self.clients:
                    self.clients.remove(c)
            self._log_sent(c, "close", why=c.why)

    def _log_sent(self, c: Client, event: str, **more: object) -> None:
        v, a = c.track[VIDEO], c.track[AUDIO]
        self.log(event, c=c.cid, pictures=v.count, picture_ranges=[list(r) for r in v.ranges],
                 sound_packets=a.count, sound_ranges=[list(r) for r in a.ranges], **more)

    # ------------------------------------------------------------------ sending
    def _send_frame(self, c: Client, f: Frame) -> None:
        t = c.track[VIDEO if f.kind == VIDEO else AUDIO]
        if not t.setup:
            return
        if t.skip_sent:
            if f.capture_us <= t.last_capture_us:
                return
            t.skip_sent = False
        out = bytearray()
        if not t.sr_sent or f.capture_us - t.last_sr_us >= SR_INTERVAL_US:
            out += self._sender_report(c, t, f.capture_us + c.epoch_offset_us, f.rtp_ts)
            t.sr_sent = True
            t.last_sr_us = f.capture_us
        if f.kind == VIDEO:
            nals = [x for x in (f.nals or []) if refvideo.nal_type(x) != refvideo.NAL_AUD]
            if f.key and not any(refvideo.nal_type(x) == refvideo.NAL_SPS for x in nals):
                nals = [self.ref.sps, self.ref.pps] + nals
            for i, nal in enumerate(nals):
                self._nal(t, out, f.rtp_ts, nal, i == len(nals) - 1)
        else:
            self._packet(t, out, f.rtp_ts, False, b"", f.payload or b"")
        c.sock.sendall(out)
        t.sent_any = True
        t.last_capture_us = f.capture_us
        t.note(f.n)
        if self.log_pictures and f.kind == VIDEO:
            self.log("p", c=c.cid, n=f.n)

    @staticmethod
    def _packet(t: Track, out: bytearray, ts: int, marker: bool, prefix: bytes, payload: bytes) -> None:
        n = 12 + len(prefix) + len(payload)
        out += struct.pack(">cBHBBHII", b"$", t.rtp_ch, n, 0x80, (0x80 if marker else 0) | t.pt, t.seq, ts, t.ssrc)
        out += prefix
        out += payload
        t.seq = (t.seq + 1) & 0xFFFF
        t.packets += 1
        t.octets = (t.octets + len(prefix) + len(payload)) & 0xFFFFFFFF

    def _nal(self, t: Track, out: bytearray, ts: int, nal: bytes, last: bool) -> None:
        if len(nal) <= RTP_MAX_PAYLOAD:
            self._packet(t, out, ts, last, b"", nal)
            return
        indicator, kind = (nal[0] & 0xE0) | 28, nal[0] & 0x1F
        chunk_max, pos = RTP_MAX_PAYLOAD - 2, 1
        while pos < len(nal):
            chunk = min(chunk_max, len(nal) - pos)
            start, end = pos == 1, pos + chunk == len(nal)
            fu = bytes([indicator, kind | (0x80 if start else 0) | (0x40 if end else 0)])
            self._packet(t, out, ts, last and end, fu, nal[pos:pos + chunk])
            pos += chunk

    @staticmethod
    def _sender_report(c: Client, t: Track, unix_us: int, rtp_ts: int) -> bytes:
        stamp = ntp(unix_us)
        sr = struct.pack(">BBHIIIIII", 0x80, 200, 6, t.ssrc, stamp >> 32, stamp & 0xFFFFFFFF, rtp_ts,
                         t.packets & 0xFFFFFFFF, t.octets)
        cname = c.cname.encode()[:63]
        items = 2 + len(cname)
        padded = (items + 1 + 3) & ~3
        sdes = struct.pack(">BBHI", 0x81, 202, (8 + padded) // 4 - 1, t.ssrc) + bytes([1, len(cname)]) + cname
        sdes += b"\x00" * (padded - items)
        body = sr + sdes
        return struct.pack(">cBH", b"$", t.rtcp_ch, len(body)) + body

    # ------------------------------------------------------------------ RTSP
    def _rx_pump(self, c: Client) -> bool:
        while True:
            r, _, _ = select.select([c.sock], [], [], 0)
            if not r:
                return True
            try:
                data = c.sock.recv(4096)
            except OSError:
                return False
            if not data:
                return False
            c.rx += data
            if not self._process_rx(c):
                return False

    def _process_rx(self, c: Client) -> bool:
        while c.rx:
            if c.rx_skip:
                k = min(c.rx_skip, len(c.rx))
                c.rx, c.rx_skip = c.rx[k:], c.rx_skip - k
                continue
            if c.rx[:1] == b"$":                      # RTCP receiver reports from the client: skipped
                if len(c.rx) < 4:
                    return True
                c.rx_skip = struct.unpack(">H", c.rx[2:4])[0]
                c.rx = c.rx[4:]
                continue
            if c.rx[:1] in (b"\r", b"\n"):
                c.rx = c.rx[1:]
                continue
            end = c.rx.find(b"\r\n\r\n")
            if end < 0:
                return len(c.rx) < 4096
            head, c.rx = c.rx[:end].decode("utf-8", "replace"), c.rx[end + 4:]
            lines = head.split("\r\n")
            first = lines[0].split(" ")
            hdr = {}
            for ln in lines[1:]:
                k, _, v = ln.partition(":")
                hdr[k.strip().lower()] = v.strip()
            if len(first) != 3 or not first[2].startswith("RTSP/"):
                self._reply(c, None, 400, "Bad Request")
                return False
            try:
                c.rx_skip = int(hdr.get("content-length", "0"))
            except ValueError:
                c.rx_skip = -1
            if not 0 <= c.rx_skip <= 65536:
                self._reply(c, hdr.get("cseq"), 413, "Request Entity Too Large")
                return False
            if not self._request(c, first[0], first[1], hdr):
                return False
            if not self.ha1 or c.authed:
                c.last_activity = time.monotonic()
        return True

    def _reply(self, c: Client, cseq: str | None, code: int, reason: str, extra: str = "", body: str = "",
               session: bool = False) -> None:
        msg = f"RTSP/1.0 {code} {reason}\r\n"
        if cseq is not None:
            msg += f"CSeq: {cseq}\r\n"
        msg += f"Server: {self.server_name}\r\n"
        if session and c.session and code == 200:
            msg += f"Session: {c.session};timeout={SESSION_TIMEOUT_S}\r\n"
        msg += extra
        if body:
            msg += f"Content-Length: {len(body.encode())}\r\n"
        c.sock.sendall((msg + "\r\n" + body).encode())

    def _auth_ok(self, c: Client, method: str, hdr: dict[str, str]) -> tuple[bool, bool]:
        """(accepted, a login was presented)."""
        if not self.ha1:
            return True, False
        h = hdr.get("authorization", "")
        if not h:
            return False, False
        if not h.lower().startswith("digest "):
            return False, True
        p = {}
        for part in h[7:].split(","):
            k, _, v = part.strip().partition("=")
            p[k.strip().lower()] = v.strip().strip('"')
        if not all(k in p for k in ("username", "realm", "nonce", "uri", "response")):
            return False, True
        ha2 = md5(method + ":" + p["uri"])
        expect = md5(f"{self.ha1}:{c.nonce}:{ha2}")
        ok = p["username"] == self.user and p["realm"] == self.realm and p["nonce"] == c.nonce
        return ok and p["response"].lower() == expect, True

    def _split_url(self, url: str) -> tuple[bool, str, int]:
        """(valid, stream name, track or -1), as the firmware's rtsp_url_split."""
        p = url
        low = p.lower()
        if low.startswith("rtsp://") or low.startswith("rtsps://"):
            p = p[p.index("//") + 2:]
            p = p[p.index("/"):] if "/" in p else ""
        elif p == "*":
            return True, "", -1
        p = p.lstrip("/").split("?", 1)[0].rstrip("/")
        track = -1
        segs = p.split("/") if p else []
        if segs and segs[-1].lower().startswith("trackid=") and len(segs[-1]) > 8:
            digits = segs[-1][8:]
            if not digits.isdigit():
                return False, "", -1
            track = int(digits)
            segs = segs[:-1]
        return True, "/".join(segs), track

    def _request(self, c: Client, method: str, url: str, hdr: dict[str, str]) -> bool:
        cseq = hdr.get("cseq")
        if cseq is None or not cseq.isdigit():
            self._reply(c, None, 400, "Bad Request")
            return False
        if method == "OPTIONS":
            self._reply(c, cseq, 200, "OK", f"Public: {PUBLIC}\r\n", session=True)
            return True
        if method not in ("DESCRIBE", "SETUP", "PLAY", "PAUSE", "TEARDOWN", "GET_PARAMETER", "SET_PARAMETER"):
            self._reply(c, cseq, 501, "Not Implemented", f"Allow: {PUBLIC}\r\n")
            return True
        ok, presented = self._auth_ok(c, method, hdr)
        if not ok:
            if presented or not c.authed:
                c.auth_failures += 1
            if presented:
                self.log("login_failed", c=c.cid)
                time.sleep(0.3)
            self._reply(c, cseq, 401, "Unauthorized",
                        f'WWW-Authenticate: Digest realm="{self.realm}", nonce="{c.nonce}"\r\n')
            return c.auth_failures < MAX_AUTH_FAILURES
        c.authed, c.auth_failures = True, 0
        valid, name, track = self._split_url(url)
        if not valid or (name and name != self.stream):
            self._reply(c, cseq, 404, "Not Found")
            return True
        session = hdr.get("session", "").split(";")[0].strip()
        matches = bool(c.session) and session == c.session
        if method == "DESCRIBE":
            base = url.split("?", 1)[0].rstrip("/") + "/"
            self._reply(c, cseq, 200, "OK", f"Content-Base: {base}\r\nContent-Type: application/sdp\r\n",
                        self._sdp(c))
        elif method == "SETUP":
            self._setup(c, cseq, hdr, track, session, matches)
        elif method == "PLAY":
            self._play(c, cseq, matches)
        elif method == "PAUSE":
            if not matches:
                self._reply(c, cseq, 454, "Session Not Found")
            else:
                self._unsubscribe(c)
                c.playing = False
                self._reply(c, cseq, 200, "OK", session=True)
        elif method == "TEARDOWN":
            self._unsubscribe(c)
            c.playing = False
            self._reply(c, cseq, 200, "OK", session=True)
            c.why = "teardown"
            return False
        else:
            self._reply(c, cseq, 200, "OK", session=True)
        return True

    def _sdp(self, c: Client) -> str:
        sps, pps = self.ref.sps, self.ref.pps
        sess_id = struct.unpack(">I", os.urandom(4))[0]
        return (f"v=0\r\no=- {sess_id} 1 IN IP4 {c.local_ip}\r\ns={self.server_name}\r\nc=IN IP4 0.0.0.0\r\n"
                "t=0 0\r\na=control:*\r\n"
                f"m=video 0 RTP/AVP {PT_H264}\r\na=rtpmap:{PT_H264} H264/90000\r\n"
                f"a=fmtp:{PT_H264} packetization-mode=1;profile-level-id={sps[1]:02X}{sps[2]:02X}{sps[3]:02X};"
                f"sprop-parameter-sets={base64.b64encode(sps).decode()},{base64.b64encode(pps).decode()}\r\n"
                f"a=framerate:{self.fps}\r\na=control:trackID={VIDEO}\r\n"
                f"m=audio 0 RTP/AVP {PT_L16}\r\na=rtpmap:{PT_L16} L16/{refsignal.RATE}/1\r\n"
                f"a=control:trackID={AUDIO}\r\n")

    def _setup(self, c: Client, cseq: str, hdr: dict[str, str], track: int, session: str, matches: bool) -> None:
        if c.playing:
            self._reply(c, cseq, 455, "Method Not Valid In This State")
            return
        if track < 0:
            track = VIDEO
        if track not in (VIDEO, AUDIO):
            self._reply(c, cseq, 404, "Not Found")
            return
        if session and not matches:
            self._reply(c, cseq, 454, "Session Not Found")
            return
        channels = None
        for alt in hdr.get("transport", "").split(","):
            alt = alt.strip()
            if alt.split(";")[0].upper() != "RTP/AVP/TCP":
                continue
            channels = (track * 2, track * 2 + 1)
            if "interleaved=" in alt:
                spec = alt.split("interleaved=")[1].split(";")[0]
                a, _, b = spec.partition("-")
                channels = (int(a), int(b) if b else int(a) + 1) if a.isdigit() and (not b or b.isdigit()) else None
            break
        if channels is None or not 0 <= channels[0] <= 255 or not 0 <= channels[1] <= 255:
            self._reply(c, cseq, 461, "Unsupported Transport")
            return
        if not c.session:
            c.session = os.urandom(8).hex()
        old = c.track[track]
        t = c.track[track] = Track()
        t.ranges, t.count = old.ranges, old.count
        t.ssrc = struct.unpack(">I", os.urandom(4))[0]
        t.seq = struct.unpack(">H", os.urandom(2))[0]
        t.pt = PT_H264 if track == VIDEO else PT_L16
        t.rtp_ch, t.rtcp_ch = channels
        t.setup = True
        self._reply(c, cseq, 200, "OK",
                    f"Transport: RTP/AVP/TCP;unicast;interleaved={t.rtp_ch}-{t.rtcp_ch};ssrc={t.ssrc:08X}\r\n"
                    f"Session: {c.session};timeout={SESSION_TIMEOUT_S}\r\n")

    def _play(self, c: Client, cseq: str, matches: bool) -> None:
        if not matches:
            self._reply(c, cseq, 454, "Session Not Found")
            return
        v, a = c.track[VIDEO], c.track[AUDIO]
        if not v.setup and not a.setup:
            self._reply(c, cseq, 455, "Method Not Valid In This State")
            return
        if not c.playing:
            now = self.now()
            c.epoch_offset_us = int(time.time() * 1_000_000) - self.cam_us(now)
            for t in (v, a):
                t.sr_sent = False
                t.skip_sent = t.sent_any
            self._subscribe(c)
            c.playing = True
            self.log("play", c=c.cid, video=v.setup, sound=a.setup, next_picture=self.next_n,
                     next_sound_packet=self.next_m, video_ssrc=f"{v.ssrc:08X}", sound_ssrc=f"{a.ssrc:08X}")
        self._reply(c, cseq, 200, "OK", f"Session: {c.session};timeout={SESSION_TIMEOUT_S}\r\nRange: npt=0.000-\r\n")


def read_script(path: Path) -> list[tuple[float, str]]:
    out = []
    for line in path.read_text("utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            at, _, cmd = line.partition(" ")
            out.append((float(at), cmd.strip()))
    return sorted(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Reference camera: a known source in the SentinelCam's RTSP format")
    ap.add_argument("dataset", type=Path)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this computer only)")
    ap.add_argument("--port", type=int, default=8554)
    ap.add_argument("--stream", default="stream0")
    ap.add_argument("--user", default="sentinel")
    ap.add_argument("--password-env", default="REFCAM_PASSWORD",
                    help="name of the environment variable holding the login password (empty: no login)")
    ap.add_argument("--script", type=Path, default=None)
    ap.add_argument("--no-counter", action="store_true")
    ap.add_argument("--server-name", default="SentinelRefCam")
    ap.add_argument("--boot-seconds", type=float, default=60.0, help="the camera's uptime when the reference starts")
    ap.add_argument("--log-pictures", action="store_true", help="one log line per picture sent")
    ap.add_argument("--duration", type=float, default=0.0, help="stop after this many seconds (0: run until quit)")
    a = ap.parse_args(argv)
    print("loading and checking the data set ...", flush=True)
    ref = refvideo.load_reference(a.dataset)
    cam = RefCam(ref, a.log, a.host, a.port, a.stream, a.user, os.environ.get(a.password_env, ""),
                 counter=not a.no_counter, server_name=a.server_name, boot_seconds=a.boot_seconds,
                 log_pictures=a.log_pictures)
    if a.script:
        cam.script = read_script(a.script)
    cam.start()
    print(f"serving {cam.url}  ({ref.truth['width']}x{ref.truth['height']}, {ref.fps} pictures a second, "
          f"L16 16 kHz sound){'  login required' if cam.ha1 else ''}", flush=True)
    print("commands: freeze S | audio-drop S | pause S | drop | offline S | reboot S | quit", flush=True)

    def stdin_loop() -> None:
        for line in sys.stdin:
            if line.strip():
                cam.command(line.strip())
            if cam.stop_event.is_set():
                break

    threading.Thread(target=stdin_loop, name="stdin", daemon=True).start()
    try:
        while not cam.stop_event.is_set():
            time.sleep(0.2)
            if a.duration and cam.now() >= a.duration:
                break
    except KeyboardInterrupt:
        pass
    cam.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
