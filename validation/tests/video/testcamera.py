"""Paced test camera for TC-VID / TC-TIME: serves the reference MPEG-TS over TCP on loopback in real time and
logs, on its own clock, when every picture was handed to each connected client.

Runs as its own process (not a thread of the recorder's process), so the recorder's threads cannot delay its
timestamps through Python's interpreter lock.

Pacing: picture k of the reference is due at T0 + k/15 s (perf_counter schedule). At that moment its chunk of
the stream (the PAT/PMT before it plus its PES packets; tsparse.picture_chunks) is written to every connected
client with sendall(). Around each write the sender reads the wall clock with time.time() (on Windows:
GetSystemTimePreciseAsFileTime, 100 ns units, the same clock the recorder's SystemClock.wall() reads) before
(t_before) and after (t_after) sendall returns. The logged "send time" of a picture is t_after: the moment the
last byte of the picture was in the loopback socket's buffer, i.e. available to the receiving process. The
uncertainty of that figure is bounded by (t_after - t_before) for the write itself, plus the time between
sendall returning and time.time() being read (no other thread runs in this process; normally microseconds).

The reference keeps running whatever happens to the connection, as a camera does: a picture that is due while
the camera is "offline" (listener closed, clients dropped) or "frozen" (connection kept, nothing written) is
not sent to anyone and is logged as not sent, and the schedule continues. Stream timestamps therefore jump
forward by the outage, as with a real camera.

A client that connects is started at the next key picture (its chunk begins with PAT/PMT and the key picture
carries SPS/PPS): the pictures before it are not sent to that client.

Control: commands on stdin, one per line: offline | online | freeze | resume | quit. Every command is logged
with its wall-clock time. At quit (or when the reference ends) the log is written as JSON to --log.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path


class Client:
    def __init__(self, sock: socket.socket, cid: int, t: float) -> None:
        self.sock, self.cid, self.connected = sock, cid, t
        self.started = False
        self.closed: float | None = None
        self.close_reason = ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ref_dir", type=Path)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--start-frame", type=int, default=0)
    a = ap.parse_args()
    truth = json.loads((a.ref_dir / "truth.json").read_text("utf-8"))
    data = (a.ref_dir / "ref.ts").read_bytes()
    coded = truth["coded"]
    fps = truth["fps"]

    lock = threading.Lock()
    clients: list[Client] = []
    all_clients: list[Client] = []
    state = {"online": True, "frozen": False, "stop": False}
    events: list[dict] = []
    sends: list[list] = []          # [frame, client, t_before, t_after, bytes]
    due: list[list] = []            # [frame, t_due_wall_est, t_wall_at_attempt, status]

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", a.port))
    srv.listen(4)
    srv.settimeout(0.1)
    port = srv.getsockname()[1]
    listener = {"sock": srv}

    def ev(kind: str, **kw: object) -> None:
        events.append({"t": time.time(), "event": kind, **kw})

    def close_client(c: Client, why: str) -> None:
        if c.closed is None:
            c.closed, c.close_reason = time.time(), why
            try:
                c.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.sock.close()
            ev("client_closed", client=c.cid, reason=why)

    def accept_loop() -> None:
        nid = 0
        while not state["stop"]:
            s = listener["sock"]
            if s is None or not state["online"]:
                time.sleep(0.02)
                continue
            try:
                conn, _ = s.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                time.sleep(0.02)
                continue
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(5.0)
            c = Client(conn, nid, time.time())
            nid += 1
            with lock:
                clients.append(c)
                all_clients.append(c)
            ev("client_connected", client=c.cid)

    def control() -> None:
        for line in sys.stdin:
            cmd = line.strip()
            if not cmd:
                continue
            ev("command", cmd=cmd)
            if cmd == "offline":
                state["online"] = False
                s, listener["sock"] = listener["sock"], None
                if s is not None:
                    s.close()
                with lock:
                    cs = list(clients)
                    clients.clear()
                for c in cs:
                    close_client(c, "offline")
            elif cmd == "online":
                s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s2.bind(("127.0.0.1", port))
                s2.listen(4)
                s2.settimeout(0.1)
                listener["sock"] = s2
                state["online"] = True
            elif cmd == "freeze":
                state["frozen"] = True
            elif cmd == "resume":
                state["frozen"] = False
            elif cmd == "quit":
                state["stop"] = True
                return
        state["stop"] = True

    threading.Thread(target=accept_loop, daemon=True).start()
    threading.Thread(target=control, daemon=True).start()
    w0, p0 = time.time(), time.perf_counter()
    ev("start", port=port, wall0=w0, perf0=p0)
    print(f"PORT {port}", flush=True)
    t0 = time.perf_counter() + 0.2
    for k in range(a.start_frame, len(coded)):
        if state["stop"]:
            break
        target = t0 + (k - a.start_frame) / fps
        while True:
            d = target - time.perf_counter()
            if d <= 0:
                break
            time.sleep(d if d > 0.002 else 0)
        tw = time.time()
        if state["frozen"] or not state["online"]:
            due.append([k, tw, "frozen" if state["frozen"] else "offline"])
            continue
        s, e = coded[k]["chunk"]
        chunk = data[s:e]
        with lock:
            cs = list(clients)
        if not cs:
            due.append([k, tw, "no_client"])
            continue
        sent_any = False
        for c in cs:
            if not c.started:
                if not coded[k]["key"]:
                    continue
                c.started = True
                ev("client_stream_start", client=c.cid, frame=k)
            tb = time.time()
            try:
                c.sock.sendall(chunk)
            except OSError as exc:
                with lock:
                    if c in clients:
                        clients.remove(c)
                close_client(c, f"send_error: {exc}")
                continue
            ta = time.time()
            sends.append([k, c.cid, tb, ta, len(chunk)])
            sent_any = True
        due.append([k, tw, "sent" if sent_any else "waiting_for_key"])
    ev("end")
    state["stop"] = True
    with lock:
        cs = list(clients)
    for c in cs:
        close_client(c, "end")
    w1, p1 = time.time(), time.perf_counter()
    log = {"port": port, "fps": fps, "wall0": w0, "perf0": p0, "wall1": w1, "perf1": p1,
           "schedule_t0_perf": t0, "start_frame": a.start_frame, "events": events,
           "sends_columns": ["frame", "client", "t_before", "t_after", "bytes"], "sends": sends,
           "due_columns": ["frame", "t_wall", "status"], "due": due,
           "clients": [{"client": c.cid, "connected": c.connected, "closed": c.closed, "reason": c.close_reason}
                       for c in all_clients]}
    a.log.write_text(json.dumps(log), "utf-8")
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
