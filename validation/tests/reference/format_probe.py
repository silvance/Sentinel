"""Write down how an RTSP camera talks, and compare two such descriptions.

    python format_probe.py rtsp://HOST[:PORT]/stream0 --out camera.json [--seconds 12] [--user NAME]
    python format_probe.py --compare camera.json refcam.json

The reference camera (``refcam.py``) claims to send in the deployed camera's format. This program is how that
claim is checked: it speaks RTSP itself (no FFmpeg, Python standard library only), plays a few seconds, looks
at every RTP and RTCP packet, and writes a description that leaves out what changes from one connection to the
next (session ids, random starts, addresses). Run against the real camera and against the reference camera,
the two descriptions should be the same except for the differences the reference camera states (its name and
its picture counter).

It only reads: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, and two requests a camera must refuse (a UDP
transport; an unknown method). A login password is read from the environment variable PROBE_PASSWORD, never
from the command line, and is not written anywhere.
"""

from __future__ import annotations

import argparse
import base64
import collections
import hashlib
import json
import os
import re
import socket
import struct
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refvideo  # noqa: E402

HEX = re.compile(r"\b[0-9a-fA-F]{8,}\b")
IP = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b")


def md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()  # noqa: S324 - RTSP Digest authentication is defined with MD5


def mask(value: str) -> str:
    return re.sub(r"<address>:\d+", "<address>:<port>", IP.sub("<address>", HEX.sub(lambda m: f"<{len(m.group(0))} hex>", value)))


class Rtsp:
    def __init__(self, url: str, user: str, password: str) -> None:
        u = urlsplit(url)
        self.url = f"rtsp://{u.hostname}:{u.port or 554}{u.path}"
        self.sock = socket.create_connection((u.hostname, u.port or 554), 10)
        self.sock.settimeout(10)
        self.user, self.password = user, password
        self.cseq = 0
        self.buf = b""
        self.auth: dict[str, str] = {}
        self.session = ""

    def _fill(self) -> None:
        d = self.sock.recv(65536)
        if not d:
            raise ConnectionError("the camera closed the connection")
        self.buf += d

    def request(self, method: str, url: str, headers: dict[str, str] | None = None, retry: bool = True) -> dict:
        self.cseq += 1
        h = {"CSeq": str(self.cseq), "User-Agent": "sentinel-format-probe"}
        if self.session and method != "OPTIONS":
            h["Session"] = self.session
        if self.auth:
            ha1 = md5(f"{self.user}:{self.auth['realm']}:{self.password}")
            resp = md5(f"{ha1}:{self.auth['nonce']}:{md5(method + ':' + url)}")
            h["Authorization"] = (f'Digest username="{self.user}", realm="{self.auth["realm"]}", '
                                  f'nonce="{self.auth["nonce"]}", uri="{url}", response="{resp}"')
        h.update(headers or {})
        self.sock.sendall((f"{method} {url} RTSP/1.0\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items())
                           + "\r\n").encode())
        reply = self.read_reply()
        if reply["code"] == 401 and retry and self.password:
            m = re.search(r'realm="([^"]*)".*nonce="([^"]*)"', reply["headers"].get("www-authenticate", ""))
            if m:
                self.auth = {"realm": m.group(1), "nonce": m.group(2)}
                return self.request(method, url, headers, retry=False)
        return reply

    def read_reply(self) -> dict:
        while True:
            while self.buf[:1] == b"$":                 # interleaved data before the reply
                if len(self.buf) < 4 or len(self.buf) < 4 + struct.unpack(">H", self.buf[2:4])[0]:
                    self._fill()
                    continue
                self.buf = self.buf[4 + struct.unpack(">H", self.buf[2:4])[0]:]
            end = self.buf.find(b"\r\n\r\n")
            if end >= 0 and self.buf[:1] != b"$":
                break
            self._fill()
        head, self.buf = self.buf[:end].decode("utf-8", "replace"), self.buf[end + 4:]
        lines = head.split("\r\n")
        headers = collections.OrderedDict()
        for ln in lines[1:]:
            k, _, v = ln.partition(":")
            headers[k.strip().lower()] = v.strip()
        n = int(headers.get("content-length", "0"))
        while len(self.buf) < n:
            self._fill()
        body, self.buf = self.buf[:n].decode("utf-8", "replace"), self.buf[n:]
        if "session" in headers and not self.session:
            self.session = headers["session"].split(";")[0]
        parts = lines[0].split(" ", 2)
        return {"code": int(parts[1]), "status": lines[0], "headers": headers, "body": body}

    def packets(self, seconds: float):  # noqa: ANN201
        """(arrival time, channel, packet bytes) for ``seconds``."""
        end = time.monotonic() + seconds
        self.sock.settimeout(2)
        while time.monotonic() < end:
            while len(self.buf) < 4 or len(self.buf) < 4 + struct.unpack(">H", self.buf[2:4])[0]:
                try:
                    self._fill()
                except (TimeoutError, socket.timeout):
                    return
            if self.buf[:1] != b"$":
                cut = self.buf.find(b"\r\n\r\n")
                self.buf = self.buf[cut + 4:] if cut >= 0 else b""
                continue
            n = struct.unpack(">H", self.buf[2:4])[0]
            yield time.monotonic(), self.buf[1], self.buf[4:4 + n]
            self.buf = self.buf[4 + n:]


def describe_reply(r: dict) -> dict:
    return {"status": r["status"], "headers": [f"{k}: {mask(v)}" for k, v in r["headers"].items()
                                              if k not in ("cseq", "content-length", "date", "server")]}


def most(counter: collections.Counter):  # noqa: ANN201
    return counter.most_common(1)[0][0] if counter else None


def probe(url: str, seconds: float, user: str, password: str) -> dict:
    out: dict = {"what": "format description made by format_probe.py", "seconds": seconds}
    c = Rtsp(url, user, password)
    out["login_required"] = False
    r = c.request("OPTIONS", c.url)
    out["options"] = describe_reply(r)
    out["server_name"] = r["headers"].get("server")
    r = c.request("DESCRIBE", c.url, {"Accept": "application/sdp"})
    out["login_required"] = bool(c.auth)
    out["describe"] = describe_reply(r)
    if r["code"] != 200:
        raise SystemExit(f"DESCRIBE answered: {r['status']}")
    sdp = r["body"]
    out["sdp_session_name"] = next((ln[2:] for ln in sdp.split("\r\n") if ln.startswith("s=")), None)
    out["sdp"] = [mask(re.sub(r"^o=- \d+", "o=- <id>", re.sub(r"sprop-parameter-sets=\S+", "sprop-parameter-sets=<sets>", ln)))
                  for ln in sdp.split("\r\n") if ln and not ln.startswith("s=")]
    m = re.search(r"sprop-parameter-sets=([^,\s]+),([^;\s]+)", sdp)
    if m:
        out["sps"] = refvideo.sps_info(base64.b64decode(m.group(1)))
    base = r["headers"].get("content-base", c.url + "/")
    setups = []
    for track, ch in ((0, "0-1"), (1, "2-3")):
        r = c.request("SETUP", f"{base}trackID={track}", {"Transport": f"RTP/AVP/TCP;unicast;interleaved={ch}"})
        setups.append(describe_reply(r))
    out["setup"] = setups
    t_play = time.monotonic()
    r = c.request("PLAY", c.url, {"Range": "npt=0.000-"})
    out["play"] = describe_reply(r)

    video = {"packets": 0, "bytes": 0, "types": collections.Counter(), "sizes": collections.Counter(),
             "fu_sizes": collections.Counter(), "steps": collections.Counter(), "marker_not_last": 0, "seq_breaks": 0}
    audio = {"packets": 0, "sizes": collections.Counter(), "steps": collections.Counter(), "markers": 0, "seq_breaks": 0}
    pictures: list[dict] = []
    cur: dict | None = None
    rtcp: dict[int, dict] = {1: {"times": [], "kinds": collections.Counter(), "cnames": set(), "before_first_rtp": None,
                                 "ts_is_next_packets": []},
                             3: {"times": [], "kinds": collections.Counter(), "cnames": set(), "before_first_rtp": None,
                                 "ts_is_next_packets": []}}
    last = {0: None, 2: None}
    pending_sr: dict[int, int | None] = {0: None, 2: None}
    first_rtp: dict[int, float | None] = {0: None, 2: None}
    first_ts: dict[int, int] = {}
    sr_clock = []
    for t, ch, pkt in c.packets(seconds):
        if ch in (1, 3):
            rc = rtcp[ch]
            rc["times"].append(t)
            if rc["before_first_rtp"] is None:
                rc["before_first_rtp"] = first_rtp[ch - 1] is None
            kinds, p = [], 0
            while p + 4 <= len(pkt):
                kind, words = pkt[p + 1], struct.unpack(">H", pkt[p + 2:p + 4])[0]
                kinds.append(kind)
                if kind == 200 and p + 20 <= len(pkt):
                    hi, lo, ts = struct.unpack(">III", pkt[p + 8:p + 20])
                    pending_sr[ch - 1] = ts
                    sr_clock.append(round((hi - 2208988800 + lo / 2**32) - time.time(), 3))
                if kind == 202 and p + 10 <= len(pkt) and pkt[p + 8] == 1:
                    rc["cnames"].add(mask(pkt[p + 10:p + 10 + pkt[p + 9]].decode("ascii", "replace")))
                p += 4 * (words + 1)
            rc["kinds"][",".join(str(k) for k in kinds)] += 1
            continue
        if len(pkt) < 12 or ch not in (0, 2):
            continue
        marker, pt = bool(pkt[1] & 0x80), pkt[1] & 0x7F
        seq, ts = struct.unpack(">HI", pkt[2:8])
        payload = pkt[12:]
        if first_rtp[ch] is None:
            first_rtp[ch] = t
            first_ts[ch] = ts
        if pending_sr[ch] is not None:
            rtcp[ch + 1]["ts_is_next_packets"].append(pending_sr[ch] == ts)
            pending_sr[ch] = None
        if last[ch] is not None and (last[ch][0] + 1) & 0xFFFF != seq:
            (video if ch == 0 else audio)["seq_breaks"] += 1
        if ch == 2:
            audio["packets"] += 1
            audio["pt"] = pt
            audio["sizes"][len(payload)] += 1
            audio["markers"] += marker
            if last[2] is not None:
                audio["steps"][(ts - last[2][1]) & 0xFFFFFFFF] += 1
            last[2] = (seq, ts)
            continue
        video["packets"] += 1
        video["bytes"] += len(payload)
        video["pt"] = pt
        video["sizes"][len(payload)] += 1
        kind = payload[0] & 0x1F
        if cur is None or cur["ts"] != ts:
            if cur is not None:
                video["steps"][(ts - cur["ts"]) & 0xFFFFFFFF] += 1
                if not cur["marker_last"]:
                    video["marker_not_last"] += 1
            cur = {"ts": ts, "t": t, "nals": [], "marker_last": False, "counter": False}
            pictures.append(cur)
        elif cur["marker_last"]:
            video["marker_not_last"] += 1
        cur["marker_last"] = marker
        if kind == 28:
            video["fu_sizes"][len(payload) - 2] += 1
            if payload[1] & 0x80:
                cur["nals"].append(payload[1] & 0x1F)
        else:
            cur["nals"].append(kind)
            if kind == 6 and refvideo.read_counter(payload) is not None:
                cur["counter"] = True
        video["types"][kind] += 1
        last[0] = (seq, ts)
    try:
        r = c.request("TEARDOWN", c.url)
        out["teardown"] = describe_reply(r)
    except (OSError, ConnectionError):
        out["teardown"] = {"status": "no reply"}
    c.sock.close()

    whole = pictures[:-1]                               # the last picture may be cut off by the end of the probe
    span = (whole[-1]["t"] - whole[0]["t"]) if len(whole) > 1 else 0.0
    burst = sum(1 for p in whole if p["t"] - whole[0]["t"] < 0.15) if whole else 0
    live = whole[burst:]
    key_pat, other_pat = collections.Counter(), collections.Counter()
    for p in whole:
        nals = [n for n in p["nals"] if not (n == 6 and p["counter"])]
        (key_pat if 5 in nals else other_pat)[",".join(str(n) for n in nals)] += 1
    keys = [i for i, p in enumerate(whole) if 5 in p["nals"]]
    out["video"] = {
        "payload_type": video.get("pt"), "first_picture_is_a_key_picture": bool(whole and 5 in whole[0]["nals"]),
        "pictures_sent_at_once_at_the_start": burst,
        "pictures_per_second_live": round((len(live) - 1) / (live[-1]["t"] - live[0]["t"]), 2) if len(live) > 1 else None,
        "time_stamp_step_most_common": most(video["steps"]),
        "time_stamp_steps_seen": len(video["steps"]),
        "key_picture_every": most(collections.Counter(b - x for x, b in zip(keys, keys[1:]))),
        "nal_units_of_a_key_picture": most(key_pat), "nal_units_of_another_picture": most(other_pat),
        "picture_counter_present": any(p["counter"] for p in whole),
        "largest_rtp_payload": max(video["sizes"]) if video["sizes"] else None,
        "fragments_fu_a": video["types"].get(28, 0) > 0,
        "fragment_data_bytes_most_common": most(video["fu_sizes"]),
        "access_unit_delimiters": video["types"].get(9, 0), "aggregation_packets": video["types"].get(24, 0),
        "marker_only_on_the_last_packet_of_a_picture": video["marker_not_last"] == 0,
        "sequence_breaks": video["seq_breaks"],
        "kbit_per_second": round(video["bytes"] * 8 / span / 1000) if span else None,
        "first_time_stamp_as_uptime_s": round(first_ts.get(0, 0) / 90000, 1),
    }
    a_first, v_first = first_rtp[2], first_rtp[0]
    out["sound"] = {
        "payload_type": audio.get("pt"), "payload_bytes": sorted(audio["sizes"]),
        "time_stamp_step_most_common": most(audio["steps"]), "time_stamp_steps_seen": len(audio["steps"]),
        "packets_per_second": round(audio["packets"] / (seconds - ((a_first or t_play) - t_play)), 1) if audio["packets"] else 0,
        "marker_bits": audio["markers"], "sequence_breaks": audio["seq_breaks"],
        "first_packet_after_first_picture_s": round(a_first - v_first, 3) if a_first and v_first else None,
    }
    for ch, name in ((1, "video_rtcp"), (3, "sound_rtcp")):
        rc = rtcp[ch]
        gaps = [b - x for x, b in zip(rc["times"], rc["times"][1:])]
        out[name] = {"reports": len(rc["times"]), "packet_kinds": dict(rc["kinds"]), "cname": sorted(rc["cnames"]),
                     "first_report_before_the_first_packet": rc["before_first_rtp"],
                     "interval_s": round(sorted(gaps)[len(gaps) // 2], 2) if gaps else None,
                     "report_time_stamp_is_the_next_packets": all(rc["ts_is_next_packets"]) if rc["ts_is_next_packets"] else None}
    out["report_clock_minus_this_computer_s"] = sr_clock[:4]

    refusals = {}
    for name, method, hdr in (("udp_transport", "SETUP", {"Transport": "RTP/AVP;unicast;client_port=50000-50001"}),
                              ("unknown_method", "RECORD", {})):
        try:
            c2 = Rtsp(url, user, password)
            if method == "SETUP":
                c2.request("DESCRIBE", c2.url)
            r = c2.request(method, c2.url + ("/trackID=0" if method == "SETUP" else ""), hdr)
            refusals[name] = describe_reply(r)
            c2.sock.close()
        except (OSError, ConnectionError) as e:
            refusals[name] = {"status": f"no reply ({type(e).__name__})"}
    out["refusals"] = refusals
    return out


VOLATILE = ("seconds", "report_clock_minus_this_computer_s", "video.first_time_stamp_as_uptime_s",
            "video.kbit_per_second", "video_rtcp.reports", "sound_rtcp.reports", "video_rtcp.packet_kinds",
            "sound_rtcp.packet_kinds", "video.pictures_sent_at_once_at_the_start",
            "sound.first_packet_after_first_picture_s", "sps.stated_pictures_per_second")
NEAR = {"video.pictures_per_second_live": 0.05, "sound.packets_per_second": 0.05, "video_rtcp.interval_s": 0.1,
        "sound_rtcp.interval_s": 0.1}


def flat(d: object, prefix: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(flat(v, f"{prefix}.{k}" if prefix else str(k)))
    else:
        out[prefix] = d
    return out


def compare(a: dict, b: dict) -> tuple[list[str], list[str]]:
    fa, fb = flat(a), flat(b)
    same, diff = [], []
    for k in sorted(set(fa) | set(fb)):
        if k in VOLATILE or k == "what":
            continue
        x, y = fa.get(k), fb.get(k)
        tol = NEAR.get(k)
        if x == y or (tol and isinstance(x, (int, float)) and isinstance(y, (int, float))
                      and abs(x - y) <= tol * max(abs(x), abs(y), 1e-9)):
            same.append(k)
        else:
            diff.append(f"{k}:\n    A: {json.dumps(x)}\n    B: {json.dumps(y)}")
    return same, diff


def main() -> int:
    ap = argparse.ArgumentParser(description="Describe an RTSP camera's format, or compare two descriptions")
    ap.add_argument("url", nargs="?")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--user", default="sentinel")
    ap.add_argument("--compare", nargs=2, type=Path, metavar=("A", "B"))
    a = ap.parse_args()
    if a.compare:
        same, diff = compare(json.loads(a.compare[0].read_text("utf-8")), json.loads(a.compare[1].read_text("utf-8")))
        print(f"A: {a.compare[0].name}   B: {a.compare[1].name}")
        print(f"{len(same)} properties the same, {len(diff)} different")
        for d in diff:
            print("  " + d)
        return 0 if not diff else 1
    if not a.url or not a.out:
        ap.error("give a URL and --out, or --compare A B")
    desc = probe(a.url, a.seconds, a.user, os.environ.get("PROBE_PASSWORD", ""))
    a.out.write_text(json.dumps(desc, indent=1), "utf-8")
    print(json.dumps({k: desc[k] for k in ("sdp", "video", "sound", "video_rtcp", "sound_rtcp")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
