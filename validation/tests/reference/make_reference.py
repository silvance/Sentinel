"""Make the reference data set: pictures whose identity and bytes are known before any recorder sees them.

    python validation/tests/reference/make_reference.py OUTDIR [--size 1920x1080] [--fps 30] [--gop 30]
           [--kbps 6000] [--seconds 60] [--ffmpeg PATH] [--from-h264 FILE]

What it does:

1. Generates every picture in Python, deterministically, as raw yuv420p: the picture's index in its top two
   rows of blocks as a 32-bit barcode (20-bit index + 12-bit check), a scrolling ramp, and a field of noise
   that is new in every picture (so the coder has to spend its bitrate, as on a real scene).
2. Encodes them once with FFmpeg's libx264 in the deployed camera's format: H.264 Baseline, one slice per
   picture, no B pictures, a key picture every ``gop`` pictures with SPS and PPS before it, no access unit
   delimiters, at the camera's picture size, rate and bitrate (SentinelCam defaults: 1920x1080, 30 a second,
   key picture every 30, 6000 kbit/s). The coding is lossy, like the camera's own.
3. Splits the result into coded pictures and records, for each, the SHA-256 of its coded bytes. These are the
   bytes the reference camera sends, so a recorder that copies the stream must store exactly them.
4. Decodes the result once with FFmpeg and records, for each picture, the SHA-256 of the decoded picture, and
   checks that its barcode reads back as its index. This is the framehash list "before Sentinel sees it".

With ``--from-h264 FILE`` steps 1 and 2 are replaced by an existing Annex-B H.264 file, for example one
captured from the real camera (``ffmpeg -rtsp_transport tcp -i rtsp://... -an -c copy -t 60 cam.h264``): the
reference camera then replays the camera's own coder's bytes. Such pictures carry no barcode; step 4 records
their decoded hashes only. The file should start with a key picture and hold whole groups of pictures.

Writes OUTDIR/reference.h264 and OUTDIR/truth.json. FFmpeg is needed here only; the reference camera needs
none.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refsignal  # noqa: E402
import refvideo  # noqa: E402

INDEX_BITS, CHECK_BITS = 20, 12
HI, LO = 235, 16
SEED = 20261214


def check_of(index: int) -> int:
    return ((index * 0x9E37) ^ (index >> 7) ^ 0xA5C) & 0xFFF


class Pictures:
    """Raw yuv420p reference pictures of one size."""

    def __init__(self, width: int, height: int) -> None:
        if width % 32 or height % 2 or width < 128 or height < 96:
            raise ValueError("the width must be a multiple of 32 and at least 128, the height even and at least 96")
        self.w, self.h = width, height
        self.cw, self.ch = width // 2, height // 2
        self.bw, self.bh = width // 16, max(8, (height // 16) & ~1)
        self.nw, self.nh = (width // 4) & ~1, (height // 4) & ~1
        self.nx, self.ny = (width - self.nw) // 2, 2 * self.bh + 16
        self.frame_bytes = width * height + 2 * self.cw * self.ch
        self._ramp = bytes(range(256)) * (width // 256 + 2)

    def make(self, index: int) -> bytes:
        word = ((index % (1 << INDEX_BITS)) << CHECK_BITS) | check_of(index % (1 << INDEX_BITS))
        bits = [(word >> (31 - b)) & 1 for b in range(32)]
        code = [b"".join(bytes([HI if bits[r * 16 + c] else LO]) * self.bw for c in range(16)) for r in range(2)]
        rows = []
        for y in range(self.h):
            if y < 2 * self.bh:
                rows.append(code[y // self.bh])
            else:
                s = (y + 3 * index) % 256
                rows.append(self._ramp[s:s + self.w])
        yp = bytearray(b"".join(rows))
        noise = random.Random(SEED * 100003 + index).randbytes(self.nw * self.nh)
        for r in range(self.nh):
            o = (self.ny + r) * self.w + self.nx
            yp[o:o + self.nw] = noise[r * self.nw:(r + 1) * self.nw]
        su = (2 * index) % 256
        u_row, flat = self._ramp[su:su + self.cw], bytes([128]) * self.cw
        up = b"".join(u_row if y >= self.bh else flat for y in range(self.ch))
        vp = b"".join(bytes([(y + index) % 256]) * self.cw for y in range(self.ch))
        return bytes(yp) + up + vp

    def read_barcode(self, frame: bytes) -> tuple[int, bool]:
        """(index, check ok) from a decoded picture; the middle of each block is averaged."""
        word = 0
        for b in range(32):
            r, c = divmod(b, 16)
            y0, x0 = r * self.bh + self.bh // 4, c * self.bw + self.bw // 4
            tot = cnt = 0
            for yy in range(y0, y0 + self.bh // 2, 2):
                row = frame[yy * self.w + x0: yy * self.w + x0 + self.bw // 2]
                tot += sum(row)
                cnt += len(row)
            word = (word << 1) | (1 if tot / cnt > (HI + LO) / 2 else 0)
        index, chk = word >> CHECK_BITS, word & 0xFFF
        return index, chk == check_of(index)


def tool_version(tool: str) -> str:
    cp = subprocess.run([tool, "-hide_banner", "-version"], capture_output=True, text=True, check=False)
    return cp.stdout.splitlines()[0] if cp.stdout else "unknown"


def encode(pics: Pictures, n: int, fps: int, gop: int, kbps: int, ffmpeg: str, out: Path) -> list[str]:
    argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{pics.w}x{pics.h}", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-profile:v", "baseline", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps}k",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-bf", "0", "-refs", "1",
            "-x264-params", "repeat-headers=1:slices=1:aud=0:sliced-threads=0",
            "-f", "h264", str(out)]
    p = subprocess.Popen(argv, stdin=subprocess.PIPE)
    assert p.stdin is not None
    for i in range(n):
        p.stdin.write(pics.make(i))
        if i and i % 300 == 0:
            print(f"  {i} of {n} pictures generated", flush=True)
    p.stdin.close()
    if p.wait() != 0:
        raise SystemExit("the encoder failed")
    return ["ffmpeg", *argv[1:-1], out.name]        # as recorded in truth.json: no folders of this computer


def decode(path: Path, frame_bytes: int, ffmpeg: str):  # noqa: ANN201
    """Decoded pictures one at a time (raw yuv420p as the decoder gives them)."""
    p = subprocess.Popen([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path), "-map", "0:v:0",
                          "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE)
    assert p.stdout is not None
    while True:
        frame = p.stdout.read(frame_bytes)
        if not frame:
            break
        if len(frame) != frame_bytes:
            raise SystemExit("the decoder gave part of a picture")
        yield frame
    if p.wait() != 0:
        raise SystemExit("the decoder failed")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--gop", type=int, default=30)
    ap.add_argument("--kbps", type=int, default=6000)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    ap.add_argument("--from-h264", type=Path, default=None)
    a = ap.parse_args()
    a.outdir.mkdir(parents=True, exist_ok=True)
    out = a.outdir / "reference.h264"
    made = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    command: list[str] | None = None
    pics: Pictures | None = None
    if a.from_h264 is not None:
        shutil.copyfile(a.from_h264, out)
        source = f"copied from {a.from_h264.name}"
    else:
        w, h = (int(x) for x in a.size.lower().split("x"))
        pics = Pictures(w, h)
        n = a.seconds * a.fps
        if n % a.gop:
            raise SystemExit("the number of pictures must be a whole number of groups of pictures")
        print(f"generating and encoding {n} pictures of {w}x{h} ...", flush=True)
        command = encode(pics, n, a.fps, a.gop, a.kbps, a.ffmpeg, out)
        source = "generated by make_reference.py"

    data = out.read_bytes()
    pictures = refvideo.access_units(refvideo.nal_units(data))
    if not pictures or not refvideo.is_key(pictures[0]):
        raise SystemExit("the video does not start with a key picture")
    sps = next((x for au in pictures for x in au if refvideo.nal_type(x) == refvideo.NAL_SPS), None)
    if sps is None:
        raise SystemExit("the video holds no sequence parameter set")
    info = refvideo.sps_info(sps)
    if pics is None:
        pics_size = (info["width"], info["height"])
    else:
        pics_size = (pics.w, pics.h)
        if (info["width"], info["height"]) != pics_size or len(pictures) != a.seconds * a.fps:
            raise SystemExit(f"the encoder gave {len(pictures)} pictures of {info['width']}x{info['height']}")
    frame_bytes = pics_size[0] * pics_size[1] * 3 // 2

    print("decoding once for the per-picture hashes ...", flush=True)
    decoded, barcode_bad = [], []
    for k, frame in enumerate(decode(out, frame_bytes, a.ffmpeg)):
        decoded.append(hashlib.sha256(frame).hexdigest())
        if pics is not None:
            idx, ok = pics.read_barcode(frame)
            if not ok or idx != k:
                barcode_bad.append(k)
    if len(decoded) != len(pictures):
        raise SystemExit(f"{len(pictures)} coded pictures but {len(decoded)} decoded")
    if barcode_bad:
        raise SystemExit(f"the barcode of {len(barcode_bad)} pictures does not read back (first: {barcode_bad[0]})")

    rows, keys = [], 0
    for k, au in enumerate(pictures):
        key = refvideo.is_key(au)
        keys += key
        rows.append({"k": k, "key": key, "nal_types": [refvideo.nal_type(x) for x in au],
                     "bytes": sum(len(x) for x in au), "sha256": refvideo.au_sha256(au),
                     "decoded_sha256": decoded[k]})
    if len(set(r["sha256"] for r in rows)) != len(rows):
        raise SystemExit("two coded pictures are identical; they could not be told apart in a recording")
    seconds = len(pictures) / a.fps
    truth = {
        "what": "Sentinel reference data set (validation/tests/reference)",
        "made_utc": made, "source": source, "video_file": out.name,
        "video_sha256": hashlib.sha256(data).hexdigest(), "video_bytes": len(data),
        "pictures_per_second": a.fps, "key_picture_every": a.gop if pics is not None else None,
        "width": pics_size[0], "height": pics_size[1], "sps": info,
        "loop_pictures": len(pictures), "loop_seconds": seconds, "key_pictures": keys,
        "mean_kbit_per_second": round(sum(r["bytes"] for r in rows) * 8 / seconds / 1000, 1),
        "largest_picture_bytes": max(r["bytes"] for r in rows),
        "barcode": pics is not None,
        "encoder": tool_version(a.ffmpeg) if command else None, "encoder_command": command,
        "decoder": tool_version(a.ffmpeg), "decoded_pix_fmt": "yuv420p",
        "picture_hash": "SHA-256 over each NAL unit of the picture in order, each preceded by its length as 4 "
                        "bytes big-endian (no start codes, no access unit delimiter)",
        "counter": {"uuid_ascii": refvideo.COUNTER_UUID.decode(), "nal_bytes": refvideo.COUNTER_NAL_LEN,
                    "form": "SEI user data unregistered: the UUID, then n=<16 hex digits>"},
        "sound": {"encoding": "L16", "rate": refsignal.RATE, "channels": 1, "packet_samples": refsignal.PACKET_SAMPLES,
                  "signal": "300-3000 Hz sweep of 10 s, repeated; 8-byte marker at the start of every second "
                            "(refsignal.py)"},
        "pictures": rows,
    }
    (a.outdir / "truth.json").write_text(json.dumps(truth, indent=1), "utf-8")
    print(f"{len(pictures)} pictures, {seconds:.0f} s, {truth['mean_kbit_per_second']} kbit/s, "
          f"{keys} key pictures, profile_idc {info['profile_idc']}, level_idc {info['level_idc']}")
    print(f"reference.h264 SHA-256 {truth['video_sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
