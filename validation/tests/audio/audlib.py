"""TC-AUD measurement library: decoding (FFmpeg/FFprobe, or VLC's FAAD2 for a cross-check), alignment of a
decoded sound against the reference programme, and the per-tone / SNR / A-V measurements.

Pure Python (no numpy). The reference is ``refgen``'s exact G.711 decoder output.
"""

from __future__ import annotations

import math
import operator
import subprocess
import sys
import wave
from array import array
from pathlib import Path

import refgen as R

NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
FS = 8000


def run(argv: list[str], timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL,
                          **NO_WINDOW)


# ============================================================================== decoding
def audio_frames(ffprobe: str, path: Path) -> list[tuple[float, int]]:
    """(pts seconds, samples) of every decoded sound frame, in output order."""
    cp = run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "frame=pts_time,nb_samples",
              "-of", "csv=p=0", str(path)])
    out = []
    for line in cp.stdout.decode().splitlines():
        p = line.strip().split(",")
        if len(p) >= 2 and p[0] not in ("", "N/A"):
            out.append((float(p[0]), int(p[1])))
    return out


def audio_packets(ffprobe: str, path: Path) -> list[tuple[float, float, int]]:
    """(pts seconds, duration seconds, size) of every sound packet."""
    cp = run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "packet=pts_time,duration_time,size",
              "-of", "csv=p=0", str(path)])
    out = []
    for line in cp.stdout.decode().splitlines():
        p = line.strip().split(",")
        if len(p) >= 3 and p[0] not in ("", "N/A"):
            out.append((float(p[0]), float(p[1]) if p[1] not in ("", "N/A") else float("nan"), int(p[2])))
    return out


def streams(ffprobe: str, path: Path) -> list[dict]:
    import json
    cp = run([ffprobe, "-v", "error", "-show_entries",
              "stream=index,codec_type,codec_name,sample_rate,channels,bit_rate,start_time", "-of", "json", str(path)])
    try:
        return json.loads(cp.stdout or b"{}").get("streams", [])
    except ValueError:
        return []


def decode_audio(ffmpeg: str, path: Path, fmt: list[str] | None = None) -> array:
    """The first sound stream decoded by FFmpeg, as floats on the 16-bit scale (x32768). No resampling, no
    filters: FFmpeg's raw f32le output of the decoder's own samples."""
    cp = run([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *(fmt or []), "-i", str(path), "-map", "0:a:0",
              "-c:a", "pcm_f32le", "-f", "f32le", "-"])
    a = array("f")
    a.frombytes(cp.stdout[: len(cp.stdout) // 4 * 4])
    return array("f", (v * 32768.0 for v in a))


def decode_audio_vlc_faad(vlc: Path, path: Path, wav: Path) -> tuple[array | None, bool]:
    """Independent AAC decoder: VLC's own MPEG-TS demuxer and its FAAD2 plugin (--codec=faad), written as 16-bit
    WAV by VLC. None when VLC fails. (VLC converts FAAD2's float output to s16 itself.)"""
    if wav.exists():
        wav.unlink()
    dst = str(wav).replace("\\", "/")
    cp = run([str(vlc), "-vv", "-I", "dummy", "--no-video", "--codec=faad", "--no-sout-video", str(path),
              f"--sout=#transcode{{acodec=s16l,channels=1,samplerate={FS}}}:std{{access=file,mux=wav,dst={dst}}}",
              "vlc://quit"], timeout=300)
    used_faad = 'using audio decoder module "faad"' in cp.stderr.decode("utf-8", "replace")
    if not wav.exists() or wav.stat().st_size < 1000:
        return None, used_faad
    with wave.open(str(wav), "rb") as w:
        data = w.readframes(w.getnframes())
        rate = w.getframerate()
    if rate != FS:
        return None, used_faad
    a = array("h")
    a.frombytes(data)
    return array("f", (float(v) for v in a)), used_faad


def video_marks(ffmpeg: str, ffprobe: str, path: Path) -> list[tuple[float, bool, int]]:
    """(pts seconds, flash, second counter) of every decoded picture."""
    cp = run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pts_time", "-of", "csv=p=0",
              str(path)])
    pts = [float(x.strip().split(",")[0]) for x in cp.stdout.decode().splitlines()
           if x.strip() and x.strip().split(",")[0] != "N/A"]
    cp = run([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-fps_mode",
              "passthrough", "-vf", "scale=24:8:flags=area,format=gray", "-f", "rawvideo", "-"])
    raw = cp.stdout
    n = len(raw) // 192
    out = []
    for k in range(min(n, len(pts))):
        f = raw[k * 192:(k + 1) * 192]
        flash = sum(f[0:4 * 24]) / (4 * 24) > 128
        bits = 0
        for b in range(12):
            v = sum(f[r * 24 + 2 * b + c] for r in range(4, 8) for c in (0, 1)) / 8
            if v > 128:
                bits |= 1 << b
        out.append((pts[k], flash, bits))
    return out


class Timeline:
    """Maps an index of the decoded sample sequence to its presentation time, from the decoder's frames."""

    def __init__(self, frames: list[tuple[float, int]]) -> None:
        self.starts: list[int] = []
        self.pts: list[float] = []
        n = 0
        for p, k in frames:
            self.starts.append(n)
            self.pts.append(p)
            n += k
        self.total = n

    def time(self, i: float) -> float:
        import bisect
        j = max(0, bisect.bisect_right(self.starts, int(i)) - 1)
        return self.pts[j] + (i - self.starts[j]) / FS


# ============================================================================== signal helpers
def dot(a, b) -> float:
    return math.fsum(map(operator.mul, a, b))


def energy(a) -> float:
    return math.fsum(v * v for v in a)


def sine_fit(x, f: float, fs: int | None = None) -> tuple[float, float, float]:
    """Least-squares fit of a*cos + b*sin + c at frequency f: (amplitude, phase, residual rms)."""
    fs = fs or FS
    n = len(x)
    w = 2 * math.pi * f / fs
    C = [math.cos(w * i) for i in range(n)]
    Sn = [math.sin(w * i) for i in range(n)]
    cc, ss, cs = energy(C), energy(Sn), dot(C, Sn)
    c1, s1 = math.fsum(C), math.fsum(Sn)
    xc, xs, x1 = dot(x, C), dot(x, Sn), math.fsum(x)
    # 3x3 normal equations [cc cs c1; cs ss s1; c1 s1 n] [a b c] = [xc xs x1]
    M = [[cc, cs, c1, xc], [cs, ss, s1, xs], [c1, s1, float(n), x1]]
    for i in range(3):
        piv = max(range(i, 3), key=lambda r: abs(M[r][i]))
        M[i], M[piv] = M[piv], M[i]
        for r in range(3):
            if r != i and M[i][i]:
                fct = M[r][i] / M[i][i]
                M[r] = [M[r][k] - fct * M[i][k] for k in range(4)]
    a, b, c = (M[i][3] / M[i][i] if M[i][i] else 0.0 for i in range(3))
    res = math.sqrt(math.fsum((x[i] - a * C[i] - b * Sn[i] - c) ** 2 for i in range(n)) / n)
    return math.hypot(a, b), math.atan2(-b, a), res


def goertzel(x, f: float, fs: int | None = None) -> float:
    fs = fs or FS
    w = 2 * math.pi * f / fs
    cw = 2 * math.cos(w)
    s1 = s2 = 0.0
    for v in x:
        s0 = v + cw * s1 - s2
        s2, s1 = s1, s0
    return s1 * s1 + s2 * s2 - cw * s1 * s2


def db(x: float) -> float:
    return 10 * math.log10(x) if x > 0 else float("-inf")


# ============================================================================== alignment
BLK = 16
_POS = set(range(R.COUNTER[0] // BLK, R.COUNTER[1] // BLK))
_NEG = set(range(R.CLICK[1] // BLK + 1, R.COUNTER[0] // BLK)) | set(range(R.COUNTER[1] // BLK + 1, R.CONTENT_SPAN[0] // BLK)) \
    | set(range(R.CONTENT_SPAN[1] // BLK + 1, FS // BLK))


def set_rate(fs: int) -> None:
    """Measure at 8000 or 16000 samples/s (also switches refgen's programme layout)."""
    global FS, _POS, _NEG, K
    R.set_rate(fs)
    FS = fs
    K = fs // 8000
    _POS = set(range(R.COUNTER[0] // BLK, R.COUNTER[1] // BLK))
    _NEG = set(range(R.CLICK[1] // BLK + 1, R.COUNTER[0] // BLK)) | set(range(R.COUNTER[1] // BLK + 1, R.CONTENT_SPAN[0] // BLK)) \
        | set(range(R.CONTENT_SPAN[1] // BLK + 1, FS // BLK))


K = 1


def _env(y, start: int, nblk: int) -> list[float]:
    return [math.fsum(abs(v) for v in y[start + j * BLK: start + (j + 1) * BLK]) for j in range(nblk)]


def second_phase(y, start: int, seconds: int = 3) -> int | None:
    """y index (>= start) at which a programme second begins, from the envelope (+-16 samples)."""
    per = FS // BLK
    nblk = min(per * (seconds + 1), (len(y) - start) // BLK)
    if nblk < per + 150 * K:
        return None
    env = _env(y, start, nblk)
    best, bp = -1e300, None
    for p in range(per):
        pos = neg = 0.0
        np_ = nn = 0
        for s in range(seconds):
            base = p + s * per
            if base + per > nblk:
                break
            pos += math.fsum(env[base + j] for j in _POS)
            neg += math.fsum(env[base + j] for j in _NEG)
            np_ += len(_POS)
            nn += len(_NEG)
        if not np_:
            continue
        score = pos / np_ - 4 * neg / nn
        if score > best:
            best, bp = score, p
    return None if bp is None else start + bp * BLK


def read_counter(y, p: int) -> int | None:
    """The 12-bit second counter of the programme second starting at y index p (None if not readable)."""
    if p < 0 or p + R.COUNTER[1] > len(y):
        return None
    n = 0
    for k in range(R.BITS):
        s = p + R.COUNTER[0] + k * R.BIT_LEN
        seg = y[s + 24 * K: s + R.BIT_LEN - 24 * K]
        e0, e1 = goertzel(seg, R.F_BIT[0]), goertzel(seg, R.F_BIT[1])
        if max(e0, e1) <= 0 or max(e0, e1) < 4 * min(e0, e1):
            return None
        n = (n << 1) | (1 if e1 > e0 else 0)
    return n


def best_lag(y, ref, i0: int, w: int, lo: int, hi: int) -> tuple[int, float, float]:
    """Lag L in [lo, hi] maximising the normalised correlation of y[i0:i0+w] with ref[i0+L : ...]:
    (L, correlation, fractional refinement)."""
    ya = y[i0:i0 + w]
    ey = energy(ya)
    res = []
    for L in range(lo, hi + 1):
        a = i0 + L
        if a < 0 or a + w > len(ref):
            res.append((L, -2.0))
            continue
        rb = ref[a:a + w]
        er = energy(rb)
        c = dot(ya, rb) / math.sqrt(ey * er) if ey > 0 and er > 0 else 0.0
        res.append((L, c))
    k = max(range(len(res)), key=lambda j: res[j][1])
    L, c = res[k]
    frac = 0.0
    if 0 < k < len(res) - 1:
        c0, c2 = res[k - 1][1], res[k + 1][1]
        den = c0 - 2 * c + c2
        if den < 0:
            frac = 0.5 * (c0 - c2) / den
    return L, c, frac


def acquire(y, ref, start: int) -> dict | None:
    """Absolute alignment near y index ``start``: second boundary, counter, lag."""
    p = second_phase(y, start)
    if p is None:
        return None
    for q in (p, p + FS, p + 2 * FS):
        n = read_counter(y, q)
        if n is None:
            continue
        L0 = n * FS - q
        i0 = q
        if i0 + FS > len(y):
            i0 = max(0, len(y) - FS)
        L, c, fr = best_lag(y, ref, i0, FS if i0 + FS <= len(y) else len(y) - i0, L0 - 48, L0 + 48)
        if c > 0.85:
            return {"y_second_start": q, "counter": n, "lag": L, "corr": c, "frac": fr}
    return None


def acquire_hint(y, ref, lag_hint: int, search: int = 48) -> dict | None:
    """Alignment near an expected lag (e.g. the previous file's last sample + 1), checked on the first marker
    after the decoder's first frame. None if the marker does not correlate (> 0.85) within +-search."""
    N = -(-(1024 + lag_hint) // FS)
    wi = N * FS - lag_hint
    W = R.CONTENT_SPAN[0]
    if wi < 0 or wi + W > len(y):
        return None
    L, c, fr = best_lag(y, ref, wi, W, lag_hint - search, lag_hint + search)
    if c > 0.85 and abs(L - lag_hint) < search:
        return {"y_second_start": N * FS - L, "counter": N, "lag": L, "corr": c, "frac": fr}
    return None


def track(y, ref, start: int = 0, search: int = 12, lag_hint: int | None = None) -> list[dict]:
    """Lag of y against ref, measured once per programme second on its marker (click + second counter,
    samples 0..2399 of the second, which no shift of a few samples can imitate; a pure tone could). Each
    entry: y index of the window, lag (ref index = y index + lag), normalised correlation, sub-sample
    refinement, how it was found."""
    out: list[dict] = []
    W = R.CONTENT_SPAN[0]
    i = start
    cur = None
    while True:
        if cur is None:
            a = acquire_hint(y, ref, lag_hint) if lag_hint is not None and not out else None
            how = "hinted" if a is not None else "acquired"
            a = a or acquire(y, ref, i)
            if a is None:
                i += FS // 2
                if i + 3 * FS > len(y):
                    break
                continue
            cur = a["lag"]
            i = a["y_second_start"]
            out.append({"i": i, "lag": cur, "corr": a["corr"], "frac": a["frac"], "how": how,
                        "counter": a["counter"]})
        # next marker window: the programme second whose start is at or after y index i
        N = -(-(i + cur) // FS)
        wi = N * FS - cur
        if wi < 0:
            wi += FS
            N += 1
        if wi + W > len(y) or N * FS + W > len(ref):
            break
        L, c, fr = best_lag(y, ref, wi, W, cur - search, cur + search)
        if c < 0.6 or abs(L - cur) == search:
            a = acquire(y, ref, max(0, wi - FS // 2))
            if a is not None and a["lag"] != cur:
                out.append({"i": a["y_second_start"], "lag": a["lag"], "corr": a["corr"], "frac": a["frac"],
                            "how": "reacquired", "counter": a["counter"]})
                cur = a["lag"]
                i = a["y_second_start"] + 1
            else:
                out.append({"i": wi, "lag": cur, "corr": c, "frac": fr, "how": "low", "second": N})
                i = wi + 1
            continue
        out.append({"i": wi, "lag": L, "corr": c, "frac": fr, "how": "track", "second": N})
        cur = L
        i = wi + 1
    return out


def lag_spans(tr: list[dict], n: int) -> list[dict]:
    """Constant-lag stretches of the decoded sequence (y index from, to, lag) from a track."""
    good = [t for t in tr if t["how"] in ("track", "acquired", "hinted", "reacquired") and t["corr"] >= 0.6]
    spans: list[dict] = []
    for t in good:
        if spans and spans[-1]["lag"] == t["lag"]:
            spans[-1]["last_i"] = t["i"]
            continue
        spans.append({"lag": t["lag"], "first_i": t["i"], "last_i": t["i"]})
    for k, s in enumerate(spans):
        s["from"] = 0 if k == 0 else s["first_i"]
        s["to"] = n if k == len(spans) - 1 else spans[k + 1]["first_i"]
    return spans


# ============================================================================== measurements
def snr(y, ref, spans: list[dict], skip: list[tuple[int, int]] = (), ref_range=None) -> dict:
    """SNR of y against ref over the given spans (each with its own lag), skipping y ranges in ``skip`` and
    reference positions outside ``ref_range`` (what the camera really sent): one (lo, hi) or a list of them."""
    ranges = [tuple(ref_range)] if ref_range and not isinstance(ref_range[0], (list, tuple)) else \
        [tuple(r) for r in (ref_range or [(0, len(ref))])]
    sig = err = 0.0
    sxy = syy = 0.0
    n = 0
    for s in spans:
        for i in range(max(0, s["from"]), min(len(y), s["to"])):
            if any(a <= i < b for a, b in skip):
                continue
            j = i + s["lag"]
            if not any(lo <= j < hi for lo, hi in ranges):
                continue
            r = ref[j]
            v = y[i]
            sig += r * r
            err += (v - r) ** 2
            sxy += v * r
            syy += v * v
            n += 1
    g = sxy / sig if sig else 0.0                      # least-squares gain of y on r
    err_g = syy - 2 * g * sxy + g * g * sig            # residual energy after that gain
    return {"samples": n, "exact": err == 0 and n > 0, "snr_db": round(db(sig / err), 2) if err else None,
            "gain_db": round(20 * math.log10(g), 3) if g > 0 else None,
            "snr_after_gain_db": round(db(g * g * sig / err_g), 2) if err_g > 0 else None}


def per_second(y, ref, spans: list[dict], tl: Timeline | None = None) -> list[dict]:
    """Per programme second fully inside y: content kind, level / frequency / SINAD of tones, silence floor."""
    out = []
    for s in spans:
        L = s["lag"]
        a, b = max(0, s["from"]), min(len(y), s["to"])
        n_first = math.ceil((a + L) / FS)
        n_last = (b + L) // FS - 1
        for N in range(n_first, n_last + 1):
            c = R.content_of(N)
            r0 = N * FS + R.CONTENT_SPAN[0] + 400 * K
            r1 = N * FS + R.CONTENT_SPAN[1] - 400 * K
            if r1 > len(ref):
                continue
            yw = y[r0 - L:r1 - L]
            rw = ref[r0:r1]
            if len(yw) != len(rw):
                continue
            e = {"second": N, "kind": c["kind"], "f": c.get("f"), "dbfs": c.get("dbfs")}
            if c["kind"] in ("tone",):
                ay, py, resy = sine_fit(yw, c["f"])
                ar, pr, resr = sine_fit(rw, c["f"])
                h = len(yw) // 2
                _, py1, _ = sine_fit(yw[:h], c["f"])
                _, py2, _ = sine_fit(yw[h:], c["f"])
                _, pr1, _ = sine_fit(rw[:h], c["f"])
                _, pr2, _ = sine_fit(rw[h:], c["f"])
                # phase advance over half a window, compared with the reference: frequency error
                dphi = ((py2 - py1) - (pr2 - pr1) + math.pi) % (2 * math.pi) - math.pi
                ferr = -dphi / (2 * math.pi * h / FS)
                e.update(level_ref_dbfs=round(20 * math.log10(ar / 32768), 3) if ar > 0 else None,
                         level_rec_dbfs=round(20 * math.log10(ay / 32768), 3) if ay > 0 else None,
                         level_error_db=round(20 * math.log10(ay / ar), 3) if ay > 0 and ar > 0 else None,
                         freq_error_hz=round(ferr, 4),
                         phase_diff_deg=round(math.degrees((py - pr + math.pi) % (2 * math.pi) - math.pi), 2),
                         sinad_rec_db=round(20 * math.log10((ay / math.sqrt(2)) / resy), 2) if resy > 0 else None,
                         sinad_ref_db=round(20 * math.log10((ar / math.sqrt(2)) / resr), 2) if resr > 0 else None)
            elif c["kind"] == "silence":
                rms = math.sqrt(energy(yw) / len(yw))
                e.update(rec_rms=round(rms, 4),
                         rec_rms_dbfs=round(20 * math.log10(rms / 32768 * math.sqrt(2)), 2) if rms > 0 else None,
                         rec_peak=round(max(abs(v) for v in yw), 2), ref_peak=max(abs(v) for v in rw))
            elif c["kind"] == "sweep":
                pts = []
                base = R.CONTENT_SPAN[0]
                st = 200 * K
                for j0 in range(400 * K, (R.CONTENT_SPAN[1] - R.CONTENT_SPAN[0]) - 400 * K, st):
                    ry = y[N * FS + base + j0 - L: N * FS + base + j0 + st - L]
                    rr = ref[N * FS + base + j0: N * FS + base + j0 + st]
                    er_, ey_ = energy(rr), energy(ry)
                    if er_ > 0 and ey_ > 0:
                        pts.append((round(R.sweep_freq(j0 + st // 2), 1), round(db(ey_ / er_), 3)))
                e["response"] = pts
            elif c["kind"] == "twotone":
                s_ = snr(y, ref, [{"lag": L, "from": r0 - L, "to": r1 - L}])
                e.update(snr_db=s_["snr_db"])
            # local SNR of the whole content span and of the click + counter
            e["content_snr_db"] = snr(y, ref, [{"lag": L, "from": r0 - L, "to": r1 - L}])["snr_db"]
            e["marker_snr_db"] = snr(y, ref, [{"lag": L, "from": N * FS - L, "to": N * FS + R.COUNTER[1] - L}])["snr_db"]
            if tl is not None:
                e["click_pts"] = tl.time(N * FS - L)
            out.append(e)
    return out


def av_offsets(marks: list[tuple[float, bool, int]], secs: list[dict]) -> list[dict]:
    """Audio click time minus video flash time, per programme second present in both."""
    flash = {}
    for p, f, n in marks:
        if f and n not in flash:
            flash[n] = p
    out = []
    for e in secs:
        if "click_pts" in e and e["second"] in flash:
            out.append({"second": e["second"], "audio_pts": round(e["click_pts"], 6),
                        "video_pts": round(flash[e["second"]], 6),
                        "offset_ms": round((e["click_pts"] - flash[e["second"]]) * 1000, 3)})
    return out


def drift_fit(tr: list[dict], tl: Timeline) -> dict | None:
    """Linear fit of (reference sample position / 8000) against presentation time over the tracked windows:
    slope - 1 in ppm = drift of the sound's content against its own time stamps."""
    pts = [(tl.time(t["i"]), (t["i"] + t["lag"] + t["frac"]) / FS) for t in tr
           if t["how"] == "track" and t["corr"] >= 0.8]
    if len(pts) < 10:
        return None
    n = len(pts)
    mx = math.fsum(p[0] for p in pts) / n
    my = math.fsum(p[1] for p in pts) / n
    sxx = math.fsum((p[0] - mx) ** 2 for p in pts)
    sxy = math.fsum((p[0] - mx) * (p[1] - my) for p in pts)
    k = sxy / sxx
    resid = [p[1] - (my + k * (p[0] - mx)) for p in pts]
    return {"windows": n, "span_s": round(pts[-1][0] - pts[0][0], 3), "slope_minus_1_ppm": round((k - 1) * 1e6, 3),
            "residual_max_samples": round(max(abs(r) for r in resid) * FS, 3)}


def pts_discontinuities(frames: list[tuple[float, int]], tol: float = 0.0005) -> list[dict]:
    """Where a decoded sound frame does not start where the previous one's samples ended (time stamps against
    sample counts, not against container durations, which can absorb a gap): gap > 0, overlap < 0."""
    out = []
    for (p0, n0), (p1, _) in zip(frames, frames[1:]):
        g = p1 - (p0 + n0 / FS)
        if abs(g) > tol:
            out.append({"at_pts": round(p1, 6), "gap_ms": round(g * 1000, 3)})
    return out


def video_pts(ffprobe: str, path) -> list[float]:
    cp = run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0",
              str(path)])
    v = sorted(float(x.split(",")[0]) for x in cp.stdout.decode().split() if x and x.split(",")[0] != "N/A")
    return v
