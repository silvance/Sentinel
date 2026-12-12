"""Pictures decoded without their reference pictures, against what FFmpeg really does (F-VID-2, 0.3.34).

For H.264 and H.265, key pictures 1 s and 4 s apart, with and without B pictures and open groups: a stream is
encoded, 30 packets are taken out of the middle of a group (a camera freeze that ends mid-group, as in the
validation's freeze case), and the result is checked by the recorder's own FFprobe (``probe_segment``) and
decoded by the recorder's FFmpeg. Ground truth, per picture the original stream decodes: the cut stream decodes it
to different content (concealed: its per-picture fingerprint would seal that), or not at all. Every concealed
picture must be named, and every picture named must be concealed or not decoded. A picture left out of the decoder's
output is not in the per-picture list; where one is not named (H.264 with open groups also leaves out the last
picture before the break), the fingerprint pass reports it (fewer pictures decoded than packets). A file cut by the
segment muxer (it starts at a key picture) must have none named, open groups included.

The encoder (libx264/libx265) and the ``noise`` bitstream filter come from the FFmpeg on PATH, as for the
simulated camera; the recorder's tools are the ones under test (SENTINEL_TEST_TOOLS_DIR)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import requires_ffmpeg, tools_for_tests
from sentinel.media.probe import probe_segment

pytestmark = [pytest.mark.integration, requires_ffmpeg]

FPS = 15


def _encoders() -> str:
    try:
        return subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True,
                              timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


ENCODERS = _encoders()
TOOLS = tools_for_tests()
FFMPEG = TOOLS.get("ffmpeg") or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = TOOLS.get("ffprobe") or shutil.which("ffprobe") or "ffprobe"


def _run(argv: list[str]) -> bytes:
    cp = subprocess.run(argv, capture_output=True, timeout=300)
    assert cp.returncode == 0, cp.stderr.decode("utf-8", "replace")[-2000:]
    return cp.stdout


def _encode(out: Path, codec: str, gop: int, bframes: int, open_gop: bool) -> None:
    src = ["-f", "lavfi", "-i", f"testsrc2=size=320x240:rate={FPS},noise=alls=20:allf=t", "-t", "12"]
    if codec == "h264":
        v = ["-c:v", "libx264", "-preset", "veryfast", "-g", str(gop), "-keyint_min", str(gop), "-bf", str(bframes),
             "-sc_threshold", "0"] + (["-x264-params", "open-gop=1"] if open_gop else [])
    else:
        v = ["-c:v", "libx265", "-preset", "veryfast", "-x265-params",
             f"keyint={gop}:min-keyint={gop}:bframes={bframes}:open-gop={int(open_gop)}:scenecut=0:log-level=error"]
    _run(["ffmpeg", "-y", "-hide_banner", "-v", "error", *src, *v, "-pix_fmt", "yuv420p", "-f", "mpegts", str(out)])


def _packets(path: Path) -> list[tuple[int, bool]]:
    data = json.loads(_run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts,flags",
                            "-of", "json", str(path)]))
    return [(int(p["pts"]), "K" in p["flags"]) for p in data["packets"]]


def _decoded(path: Path) -> dict[int, str]:
    """{pts (90 kHz): SHA-256 of the decoded picture}, by the recorder's FFmpeg."""
    text = _run([FFMPEG, "-v", "error", "-copyts", "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough",
                 "-enc_time_base:v", "demux", "-f", "framehash", "-hash", "sha256", "-"]).decode("ascii")
    out = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            f = [x.strip() for x in line.split(",")]
            out[int(f[2])] = f[5]
    return out


def _named_pts(path: Path) -> set[int]:
    res = probe_segment(path, FFPROBE, FFMPEG)
    order = sorted(round(p[0] * 90000) for p in res.packets if p[0] is not None)
    return {order[k] for r in res.without_reference for k in r["positions"]}


CASES = [("h264", 15, 0, False), ("h264", 60, 0, False), ("h264", 15, 2, False), ("h264", 15, 2, True),
         ("h264", 60, 2, True), ("hevc", 15, 0, False), ("hevc", 60, 0, False), ("hevc", 15, 2, True)]


@pytest.mark.parametrize(("codec", "gop", "bframes", "open_gop"), CASES,
                         ids=[f"{c}-key{g // FPS}s-b{b}{'-open' if o else ''}" for c, g, b, o in CASES])
def test_the_pictures_named_are_exactly_those_decoded_wrong_or_not_at_all(
        tmp_path: Path, codec: str, gop: int, bframes: int, open_gop: bool) -> None:
    lib = "libx264" if codec == "h264" else "libx265"
    if lib not in ENCODERS:
        pytest.skip(f"the FFmpeg on PATH has no {lib}")
    ref = tmp_path / "ref.ts"
    _encode(ref, codec, gop, bframes, open_gop)
    pk = _packets(ref)
    first = 100 + (3 if pk[100][1] else 0)                       # in the middle of a group, never at its key
    cut = tmp_path / "cut.ts"
    _run(["ffmpeg", "-y", "-hide_banner", "-v", "error", "-i", str(ref), "-map", "0:v", "-c", "copy",
          "-bsf:v", f"noise=drop=gte(n\\,{first})*lt(n\\,{first + 30})", "-f", "mpegts", str(cut)])
    good, got = _decoded(ref), _decoded(cut)
    kept = [p for p, _k in _packets(cut) if p in good]
    concealed = {p for p in kept if p in got and got[p] != good[p]}
    dropped = {p for p in kept if p not in got}
    assert concealed or dropped, "the cut should damage something"
    named = _named_pts(cut)
    assert concealed <= named, sorted(concealed - named)          # every concealed picture is named
    assert named <= concealed | dropped, sorted(named - concealed - dropped)   # and nothing named is right
    if dropped - named:
        assert len(got) < len(_packets(cut))                      # reported by the fingerprint pass instead
    res = probe_segment(cut, FFPROBE, FFMPEG)
    assert "pictures_without_reference" in res.warnings and res.detail()["pictures_without_reference"] == len(named)

    # No false flag: the healthy stream, and a file cut by the segment muxer (it starts at a key picture).
    assert _named_pts(ref) == set() and "pictures_without_reference" not in probe_segment(ref, FFPROBE, FFMPEG).warnings
    segdir = tmp_path / "seg"
    segdir.mkdir()
    _run([FFMPEG, "-y", "-hide_banner", "-v", "error", "-i", str(ref), "-map", "0:v", "-c", "copy", "-f", "segment",
          "-segment_time", "2", "-reset_timestamps", "0", "-segment_format", "mpegts", str(segdir / "s%03d.ts")])
    files = sorted(segdir.glob("s*.ts"))
    assert len(files) >= 2
    for f in files:
        assert _named_pts(f) == set(), f.name
