"""Export documents: README_FIRST.txt, Export_Summary.html, Export_Manifest.json/.csv, SHA256SUMS.txt.

All documents are generated deterministically from the ledger: the generation time and every other
input that is not in the batch row (drive identity, organisation, recording-log head) are frozen in
the batch row the first time the documents are made (review 2026-11-12), so regenerating them after
an interruption gives byte-identical files and never conflicts with copies already written. If an
earlier attempt's copy is found on the drive anyway, the engine keeps it. Nothing here reads or
writes the drive.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from ..clock import parse_iso_utc
from ..recorder.audio import elsewhere_words, sound_statement, words
from . import layout
from .media import audio_codec_of, review_audio

# The camera records H.265 (HEVC): Windows plays it only with Microsoft's "HEVC Video Extensions"
# (Microsoft Store) installed; VLC plays it without them.
SOUND_NOTE = "<p><b>Sound.</b> {text}</p>"
# (validation 2026-12-12, F-AUD-1/4) Said wherever sound is described: the picture checks are pictures only.
SOUND_NOT_CHECKED = ("The check of the pictures against the original recordings (content_sha256, content_check, "
                     "the per-frame SHA-256 lists) does not cover the sound; only each file's own SHA-256 does.")
SOUND_NOT_CHECKED_PLAIN = "The check of the pictures against the original recordings does not cover the sound."
HEVC_NOTE = ("<p><b>These videos are H.265 (HEVC).</b> If Windows' Media Player or Films &amp; TV shows no picture, "
             "install Microsoft's <i>HEVC Video Extensions</i> from the Microsoft Store, or open the files with VLC "
             "media player. The files themselves are complete.</p>")

FORMAT = "sentinel-review-export"
FORMAT_VERSION = 1

GAP_REASONS = {
    "graceful_stop": "Recording was stopped (the system was shut down or restarted)",
    "source_ended": "The camera stopped sending video",
    "ffmpeg_error": "Camera connection lost",
    "ffmpeg_killed": "The recording program stopped unexpectedly",
    "stall": "Camera video stopped (frozen)",
    "connect_timeout": "Could not connect to the camera",
    "storage_critical": "Recording storage was full",
    "service_interrupted": "The recording software stopped unexpectedly",
    "launch_failed": "The recording program could not start",
    "timeline_discontinuity": "Video from the camera was lost",
    "internal_error": "Recording software problem",
    "scheduled_pause": "Recording was paused by the recording schedule (planned)",
    "motion_idle": "No motion was detected outside the recording hours (motion-triggered recording; planned)",
    # (review 2026-11-10) written by the recorder after a planned pause / motion standby
    "resuming": "Recording was starting again after a planned pause",
    "recorder_not_running": "The recorder was not running",
    "timestamp_discontinuity": "The camera video paused inside a recording file",
    "timestamp_discontinuity_at_boundary": "The camera video paused between two recording files",
    "source_discontinuity_absorbed": "The camera video paused",
    "corrupt_segment": "Damaged recording (kept separately in the Quarantine folder)",
    "segment_file_missing": "A recording file is missing",
}

FLAG_TEXT = {
    "interrupted": "ends abruptly (recording was interrupted)",
    "clock_anomaly": "system clock was changed while recording; times may be inaccurate",
    "internal_gap": "contains a pause in the video (see gaps)",
    "time_from_file_mtime": "times estimated from the file date, not measured from the video; may be inaccurate",
    "damaged_frames": "contains damaged picture(s) where the recording was cut off",
    # F-VID-2 (0.3.34): docs/03 §3; the warning in this summary says which pictures and when
    "pictures_without_reference": "contains pictures that cannot be shown as the camera made them (after a break "
                                  "in the camera's data; see warnings)",
}

CONTENT_TEXT = {
    "full": "every picture (video frame) of this MP4, decoded from the bytes read back from the drive, equals the "
            "concatenated per-frame SHA-256 lists of its source segments (except any unverifiable_damaged_frames); "
            "pictures only: the sound is not compared",
    "sampled": "the MP4's picture (video frame) count equals its sources' total, and the pictures in 'spans' "
               "(decoded from the file on the drive) equal the sources' per-frame SHA-256 at the same positions; "
               "other pictures were NOT decoded; pictures only: the sound is not compared",
    "deferred": "content not yet verified: the pictures of this MP4 have not been compared with the originals "
                "(see 'reason'; a later Content_Verification file in this folder may complete it). The file's "
                "bytes were verified.",
}
HTML_LEVEL = {"full": "all frames checked", "sampled": "sample of frames checked",
              "deferred": "pictures not yet checked"}

VERIFY_NOTES = {
    "windows-unbuffered(FILE_FLAG_NO_BUFFERING)":
        "read back from the drive bypassing the Windows file cache (the drive's own internal cache "
        "cannot be bypassed by software)",
    "linux-o_direct(after fadvise-dontneed)":
        "read back from the drive with O_DIRECT, bypassing the Linux page cache",
    "posix-fadvise-dontneed+buffered":
        "read back after asking the OS to drop its cache for the file (not guaranteed)",
    "buffered-cache-not-bypassed":
        "read back through the operating-system cache: proves the file system holds the right data, "
        "not that the drive's surface does",
}

README_TEXT = """\
SENTINEL REVIEW DRIVE - READ THIS FIRST
=======================================

TO WATCH THE VIDEO
  1. Open the folder "Recordings".
  2. Open the folder for the day you want (named year-month-day, for example 2026-11-09).
  3. Double-click a video file. It opens in the normal Windows video player
     (Films & TV / Media Player) or in VLC.

  Each video file name is its local start time and end time (hours, minutes, seconds)
  followed by the time zone. Example:
      140000-150000_EST_UTC-0500.mp4
  means 14:00:00 to 15:00:00 Eastern Standard Time, which is 5 hours behind UTC.
  A video file never runs across a gap: if recording stopped, a new file starts when it resumed.

TO SEE WHAT IS ON THIS DRIVE, AND ANY GAPS
  Open the folder "Reports" and double-click the Export_Summary file. It opens in any web
  browser and lists every video, every period with no recording (gaps, shown in red) and any
  warnings. Each export to this drive adds its own summary.

WHAT THE OTHER FOLDERS ARE
  Originals   The recordings exactly as the recorder saved them (.ts files). These are the
              original evidence files. The MP4 videos were made from them without changing
              the pictures, only the file format.
              Where it was kept, the camera's own sound is there too, unchanged, in
              .mka files (aud_000000.mka and so on; VLC plays them). The sound in the MP4
              videos is a copy the recorder converted to AAC for listening with the picture.
  Quarantine  Recording files that were found to be damaged. Kept unchanged for examination.
              (This folder only exists if there were damaged files.)
  Manifests   Lists of every file with its SHA-256 fingerprint (hash), in machine-readable
              (Export_Manifest.json), spreadsheet (Export_Manifest.csv) and plain-text
              (SHA256SUMS.txt) form. A Content_Verification file, if present, records a later
              picture-by-picture check of the videos.

IF A VIDEO HAS SOUND
  The sound in the recordings is not the camera's own sound, unless the summary says
  otherwise: the recorder converted the camera's sound to AAC while recording. AAC is a
  lossy format, so this is a listening copy, and the camera's own sound was not kept.
  Export_Summary and Export_Manifest.json name the format the camera sent. The MP4 videos
  carry the sound of the .ts files copied unchanged. The picture-by-picture checks do not
  cover the sound; only each file's own fingerprint (SHA-256) does.

CHAIN OF CUSTODY
  Each export also puts a form named Chain_of_Custody_<date>_<id>.txt at the top of
  this drive. Print it and fill in one block each time the drive is handed over. It is
  a form, not one of the checked files, and is not listed in SHA256SUMS.txt. An agency
  may use its own custody form instead.

HOW TO CHECK THAT A FILE IS UNCHANGED (WINDOWS)
  1. Click Start, type PowerShell, and open "Windows PowerShell".
  2. Type the following, replacing the path with the file you want to check, then press Enter:
       Get-FileHash -Algorithm SHA256 -LiteralPath "E:\\Recordings\\2026-11-09\\140000-150000_EST_UTC-0500.mp4"
     (Use your drive letter instead of E:. Tip: type Get-FileHash -Algorithm SHA256 -LiteralPath
     and a space, then drag the file into the PowerShell window.)
  3. Compare the long "Hash" value with the value for that file in Manifests\\...\\SHA256SUMS.txt.
     Capital and small letters do not matter. If every character matches, the file is unchanged.
  Alternative in Command Prompt:  certutil -hashfile "E:\\path\\to\\file" SHA256

  An MP4 video and the original .ts file it was made from have DIFFERENT fingerprints; this is
  expected, because the file format differs. Each file is checked against its own fingerprint.

Do not save, rename or edit files on this drive. Copy files elsewhere if you need to work on them.
"""


@dataclass(frozen=True)
class Documents:
    readme: bytes
    html: bytes
    csv: bytes
    manifest: bytes
    sums: bytes


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _jl(v: str | None) -> Any:
    if not v:
        return None
    try:
        return json.loads(v)
    except ValueError:
        return v


# Attempts the recorder ended itself (validation F-VID-3, 0.3.38): said with the gap, because the gap's reason is
# that of the interruption that opened it and often names the camera.
ENDED_BY_RECORDER = {
    "connect_timeout": "no video was stored within the time allowed for connecting",
    "stall": "the video stopped coming",
    "timeline_discontinuity": "the video fell behind the clock",
}


def attempts_note(att: Any) -> str | None:
    """Plain words for the connection attempts inside a gap; None when the recorder ended none of them itself."""
    if not isinstance(att, dict):
        return None
    by = att.get("by_end_reason") or {}
    mine = [(k, int(by[k])) for k in ENDED_BY_RECORDER if by.get(k)]
    if not mine:
        return None
    n = sum(c for _, c in mine)
    return (f"The reason given is that of the interruption that began this gap. During the gap the recorder tried "
            f"{att.get('count')} time(s) to record again and ended {n} of the attempts itself ("
            + "; ".join(f"{c}: {ENDED_BY_RECORDER[k]}" for k, c in mine)
            + "). Anything the camera sent to an attempt that was ended is not in the recordings, so the camera "
              "may have been sending again before this gap ends.")


class ManifestBuilder:
    def __init__(self, batch: dict[str, Any], items: list[dict[str, Any]], segments: dict[str, dict[str, Any]],
                 drive: dict[str, Any], tz: ZoneInfo, organization: str = "",
                 log_head: dict[str, Any] | None = None) -> None:
        self.batch = batch
        # The recording log's fingerprint when this export was made (tamper evidence: the laptop's log
        # can later be checked against it with "Sentinel ledger verify --anchors-from <drive>").
        self.log_head = log_head
        self.organization = organization          # [site] organization; "" = not named
        self.items = [i for i in items if i["kind"] != "document"]
        self.segments = segments
        self.drive = drive
        self.tz = tz
        self.plan = _jl(batch.get("plan")) or {}

    # ------------------------------------------------------------------ helpers
    def _local(self, iso: str | None) -> str | None:
        return layout.local_text(parse_iso_utc(iso), self.tz) if iso else None

    def _orig_path(self, seg_id: str) -> str | None:
        for i in self.items:
            if i["segment_id"] == seg_id and i["kind"] in ("original", "quarantine"):
                return i["dest_rel_path"]
        return None

    def _sound_of(self, seg_id: str) -> list[dict[str, Any]]:
        """The camera's own sound files exported with this recording (2026-12-11)."""
        return [{"path": x["dest_rel_path"], "sha256": x["sha256"], "audio_id": (_jl(x["detail"]) or {}).get("audio_id")}
                for x in self.items if x["segment_id"] == seg_id and x["kind"] == "audio"]

    def _sidecar_of(self, seg_id: str) -> str | None:
        return next((x["dest_rel_path"] for x in self.items if x["segment_id"] == seg_id
                     and x["kind"] in ("framehash", "quarantine_framehash")), None)

    def _file_entries(self) -> list[dict[str, Any]]:
        """One self-contained entry per file (usable by an offline tool without Sentinel)."""
        out = []
        for i in self.items:
            d = _jl(i["detail"]) or {}
            seg = self.segments.get(i["segment_id"] or "")
            sids = [i["segment_id"]] if i["segment_id"] else (_jl(i["sources"]) or [])
            first = self.segments.get(sids[0]) if sids else None
            start = seg["start_utc"] if seg else d.get("start_utc")
            end = seg["end_utc"] if seg else d.get("end_utc")
            if i["kind"] == "audio":                  # a native sound file: its own times (2026-12-11)
                start, end = d.get("start_utc"), d.get("end_utc")
            content = None
            if i["kind"] == "mp4":
                content = i["content_sha256"]
            elif i["kind"] in ("original", "quarantine") and seg:
                content = seg["content_sha256"] or self._computed().get(seg["segment_id"], {}).get("content_sha256")
            out.append({
                "path": i["dest_rel_path"], "kind": i["kind"], "sha256": i["sha256"], "size_bytes": i["size_bytes"],
                "segment_ids": sids, "content_sha256": content,
                "framehash_path": self._sidecar_of(seg["segment_id"]) if seg and i["kind"] in ("original", "quarantine")
                else None,
                "start_utc": start, "end_utc": end, "start_local": self._local(start), "end_local": self._local(end),
                "video_codec": first["video_codec"] if first else None, "width": first["width"] if first else None,
                "height": first["height"] if first else None,
                "segment_state": seg["state"] if seg else None,
                "verified_utc": i["verified_utc"], "verify_method": i["verify_method"],
                "already_present": bool(i["already_present"]),
                "content_check": _level_of(i, d) if i["kind"] == "mp4" else None})
            if i["kind"] == "audio":
                out[-1].update(video_codec=None, width=None, height=None, segment_state=d.get("state"),
                               native_sound={k: d.get(k) for k in ("audio_id", "codec", "sample_rate", "channels",
                                                                   "payload_sha256")})
        return sorted(out, key=lambda e: e["path"])

    def _computed(self) -> dict[str, dict[str, Any]]:
        computed: dict[str, dict[str, Any]] = {}
        for i in self.items:
            if i["kind"] == "mp4":
                computed.update((_jl(i["detail"]) or {}).get("source_content", {}) or {})
        return computed

    def _originals(self) -> list[dict[str, Any]]:
        out = []
        computed = self._computed()
        for i in self.items:
            if i["kind"] not in ("original", "quarantine"):
                continue
            s = self.segments[i["segment_id"]]
            fh = self._sidecar_of(s["segment_id"])
            c = computed.get(s["segment_id"], {})
            out.append({
                "segment_id": s["segment_id"], "run_id": s["run_id"], "seq": s["seq"], "state": s["state"],
                "exported_path": i["dest_rel_path"], "quarantined": i["kind"] == "quarantine",
                "start_utc": s["start_utc"], "end_utc": s["end_utc"], "start_local": self._local(s["start_utc"]),
                "end_local": self._local(s["end_utc"]), "duration_s": s["duration_s"], "time_source": s["time_source"],
                "sealed_sha256": s["sha256"], "size_bytes": s["size_bytes"], "sealed_utc": s["sealed_utc"],
                "video_codec": s["video_codec"], "width": s["width"], "height": s["height"], "pix_fmt": s["pix_fmt"],
                "content_sha256": s["content_sha256"] or c.get("content_sha256"),
                "content_hash_method": s["content_hash_method"] or c.get("method"),
                "content_hash_computed_at_export": bool(not s["content_sha256"] and c),
                "framehash_file": fh, "interrupted": bool(s["interrupted"]), "clock_anomaly": bool(s["clock_anomaly"]),
                "warnings": _jl(s["warnings"]) or [], "late": bool((_jl(i["detail"]) or {}).get("late")),
                **({"sound": dict(o, covered_by_picture_check=False)} if (o := self._origin(s["segment_id"])) else {}),
                "native_sound_files": self._sound_of(s["segment_id"]),
            })
        return sorted(out, key=lambda e: (e["start_utc"] or "", e["exported_path"]))

    def _derivatives(self) -> list[dict[str, Any]]:
        out = []
        for i in self.items:
            if i["kind"] != "mp4":
                continue
            d = _jl(i["detail"]) or {}
            srcs = _jl(i["sources"]) or []
            codecs = [audio_codec_of(self.segments[sid]) for sid in srcs]
            how = review_audio(codecs)
            out.append({
                # Sound recorded with the video ([camera] include_audio). Not part of the picture check.
                "audio": dict(self._audio_of(srcs, codecs, how),
                              # native sound (0.3.34): the camera's own sound, exported unchanged beside the originals
                              native_sound_files=[f for sid in srcs for f in self._sound_of(sid)]),
                "path": i["dest_rel_path"], "sha256": i["sha256"], "size_bytes": i["size_bytes"],
                "content_sha256": i["content_sha256"], "frame_count": i["frame_count"],
                "start_utc": d.get("start_utc"), "end_utc": d.get("end_utc"),
                "start_local": self._local(d.get("start_utc")), "end_local": self._local(d.get("end_utc")),
                "flags": d.get("flags", []),
                "sources": [{"segment_id": sid, "original_path": self._orig_path(sid),
                             "original_sealed_sha256": self.segments[sid]["sha256"]} for sid in srcs],
                "made_by": MADE_BY[how],
                "byte_verification": "SHA-256 of the file as written by FFmpeg equals the SHA-256 read back from "
                                     "the drive (" + (i["verify_method"] or "") + ")",
                "written_sha256": i.get("written_sha256"),
                "content_check": dict(_content_of(i, d), description=CONTENT_TEXT.get(_level_of(i, d), "")),
                "note": "This file's SHA-256 differs from its sources' SHA-256 by design (different container).",
            })
        out.sort(key=lambda e: (e["start_utc"] or "", e["path"]))
        motion = self._motion()
        for d in out:
            d["motion"] = [{"from_s": w["from_s"], "to_s": w["to_s"], "start_local": m["start_local"]}
                           for m in motion for w in m["in_videos"] if w["video"] == d["path"]]
        # Gaps between consecutive reviewer files (the reason a new file was started).
        gaps = [g for g in self.plan.get("gaps", []) if g.get("start_utc")]
        for n, a in enumerate(out):
            nxt = out[n + 1]["start_utc"] if n + 1 < len(out) else None
            a_end = parse_iso_utc(a["end_utc"]) - 0.5 if a["end_utc"] else None
            a["gap_ids_after"] = [g["gap_id"] for g in gaps if a_end is not None
                                  and parse_iso_utc(g["start_utc"]) >= a_end
                                  and (nxt is None or g["start_utc"] < nxt)]
        return out

    # ------------------------------------------------------------------ sound (validation 2026-12-12, F-AUD-4)
    def _origin(self, sid: str) -> dict[str, Any] | None:
        """Where the sound of one recording comes from, as frozen in the export plan; None: no sound."""
        seg = self.segments.get(sid) or {}
        codec = audio_codec_of(seg)
        if not codec:
            return None
        src = seg.get("audio_source") if isinstance(seg, dict) else None
        src = src if isinstance(src, dict) else {}
        made = src.get("converted_by_recorder")
        cam = str(src.get("camera_words") or "")
        stored = words({"codec": codec}) or str(codec)
        native = bool(self._sound_of(sid))     # the camera's own sound, kept and exported unchanged (0.3.34)
        # No sound file of its own, in a run whose camera sound was kept (0.3.38, O-2; planner._sound_elsewhere):
        # the sound files that cover its time are named, with their place in this export if they are part of it.
        other = seg.get("native_sound_elsewhere") if isinstance(seg, dict) and not native and made is True else None
        covering: list[dict[str, Any]] | None = None
        if isinstance(other, dict):
            exported = {(_jl(x["detail"]) or {}).get("audio_id"): x["dest_rel_path"]
                        for x in self.items if x["kind"] == "audio"}
            covering = [{"audio_id": f.get("audio_id"), "file": f.get("file"), "sha256": f.get("sha256"),
                         "goes_with_segment_id": f.get("goes_with_segment_id"),
                         "exported_path": exported.get(f.get("audio_id"))} for f in other.get("files") or []]
        if native:
            kept: bool | None = True
        elif covering is not None:
            kept = True if covering else None          # kept for the run; none listed for this file's time
        else:
            kept = {True: False, False: True}.get(made)                                # None: not said
        recording = next((x["dest_rel_path"] for x in self.items if x["segment_id"] == sid
                          and x["kind"] in ("original", "quarantine")), str(seg.get("rel_path") or sid))
        return {"stored_in_original": codec,
                "made_by_recorder": made if made in (True, False) else None,
                "camera_sound": cam or None,
                "camera_sound_detail": src.get("camera_sound") or None,
                "camera_sound_kept": kept,
                **({"camera_sound_in": covering} if covering is not None else {}),
                "camera_format_in_recording_log": bool(src.get("recorded_in_log")),
                "statement": sound_statement(made if made in (True, False) else None, cam, stored,
                                             NATIVE_EXPORT_WORDS if native else None,
                                             elsewhere_words(recording, covering) if covering is not None else None)}

    def _audio_of(self, srcs: list[str], codecs: list[str | None], how: str | None) -> dict[str, Any]:
        origins: list[dict[str, Any]] = []
        for sid in srcs:
            o = self._origin(sid)
            if o is not None and o not in origins:
                origins.append(o)
        step = STEP_TEXT[how]
        if how is None:
            statement = ("This video has no sound." + (" The original recordings have sound; " + SOUND_NOT_CHECKED
                                                       if origins else ""))
        else:
            statement = " ".join([*dict.fromkeys(o["statement"] for o in origins), step, SOUND_NOT_CHECKED])
        return {"included": how is not None,
                # the sound format inside the original recording files (.ts), as the recorder stored it
                "in_originals": sorted({c for c in codecs if c}),
                "in_every_source": bool(codecs) and all(codecs),
                "made_by": {None: None, "copy": "this MP4's sound is the sound of the original recording files "
                                                "(.ts), copied unchanged in this step (-c:a copy); see sound_origin "
                                                "for how that sound was made",
                            "aac": "this MP4's sound was converted to AAC in this step (-c:a aac, lossy) from the "
                                   "sound of the original recording files (.ts); see sound_origin"}[how],
                "export_step": how,          # None | "copy" | "aac": what making this MP4 did to the sound
                "sound_origin": origins,
                "covered_by_picture_check": False,
                "statement": statement}

    def _sound_summary(self, derivs: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The export-wide statement about sound (manifest "sound", summary note); None: no sound anywhere."""
        with_sound = [d for d in derivs if d["audio"]["included"]]
        origins: list[dict[str, Any]] = []
        for sid in sorted({sid for i in self.items for sid in ([i["segment_id"]] if i["segment_id"] else
                                                              (_jl(i["sources"]) or []))}):
            o = self._origin(sid) if sid in self.segments else None
            if o is not None and o not in origins:
                origins.append(o)
        if not with_sound and not origins:
            return None
        hows = {d["audio"]["export_step"] for d in with_sound}
        parts = [f"{len(with_sound)} of {len(derivs)} videos have sound."]
        parts += list(dict.fromkeys(o["statement"] for o in origins))
        if with_sound:
            parts += [STEP_TEXT[h] for h in sorted(hows)]
        parts.append(SOUND_NOT_CHECKED_PLAIN)
        return {"videos_with_sound": len(with_sound), "videos": len(derivs),
                "made_by_recorder": sorted({str(o["made_by_recorder"]).lower() for o in origins}),
                "camera_sound": sorted({o["camera_sound"] for o in origins if o["camera_sound"]}),
                "camera_sound_kept": (lambda k: k.pop() if len(k) == 1 else None)(
                    {o["camera_sound_kept"] for o in origins}),                  # None: unknown or mixed
                "covered_by_picture_checks": False,
                "statement": " ".join(parts)}

    def _motion(self) -> list[dict[str, Any]]:
        """Motion periods with, for every video they fall in, the time into that video."""
        out = []
        derivs = [(d["path"], parse_iso_utc(d["start_utc"]), parse_iso_utc(d["end_utc"]))
                  for d in self._raw_derivatives() if d["start_utc"] and d["end_utc"]]
        for m in self.plan.get("motion", []) or []:
            a, b = parse_iso_utc(m["start_utc"]), parse_iso_utc(m["end_utc"])
            where = [{"video": path, "from_s": round(max(a, v0) - v0, 1), "to_s": round(min(b, v1) - v0, 1)}
                     for path, v0, v1 in derivs if a <= v1 and b >= v0]
            out.append(dict(m, start_local=self._local(m["start_utc"]), end_local=self._local(m["end_utc"]),
                            in_videos=where))
        return out

    def _raw_derivatives(self) -> list[dict[str, Any]]:
        out = []
        for i in self.items:
            if i["kind"] == "mp4":
                d = _jl(i["detail"]) or {}
                out.append({"path": i["dest_rel_path"], "start_utc": d.get("start_utc"), "end_utc": d.get("end_utc")})
        return out

    def _gaps(self) -> list[dict[str, Any]]:
        out = []
        for g in self.plan.get("gaps", []):
            d = dict(g, start_local=self._local(g.get("start_utc")), end_local=self._local(g.get("end_utc")),
                     reason_text=GAP_REASONS.get(g.get("reason") or "", f"Recording interrupted ({g.get('reason')})"))
            note = attempts_note(g.get("connection_attempts"))
            if note:
                d["attempts_note"] = note
            dur = g.get("duration_s")
            if isinstance(dur, (int, float)) and dur < 0:
                # (hardening 2026-12-11; review 2026-12-10 finding 5) the log keeps the row as written (a closed
                # gap is final in the hash chain); the export says what it means
                d["duration_note"] = (f"The recorded end is {round(-dur, 3)} s before the recorded start: the "
                                      "recordings on either side of this gap overlap in time. This is a clock or "
                                      "timing problem, not a period without recording.")
            out.append(d)
        return out

    # ------------------------------------------------------------------ documents
    def readme(self) -> bytes:
        return README_TEXT.replace("\n", "\r\n").encode("utf-8")

    def csv_bytes(self) -> bytes:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(["path", "kind", "sha256", "size_bytes", "segment_ids", "start_utc", "end_utc", "start_local",
                    "end_local", "segment_state", "verified_utc", "verify_method", "already_present",
                    "content_sha256"])
        for i in sorted(self.items, key=lambda x: x["dest_rel_path"]):
            d = _jl(i["detail"]) or {}
            seg = self.segments.get(i["segment_id"] or "")
            start = seg["start_utc"] if seg else d.get("start_utc")
            end = seg["end_utc"] if seg else d.get("end_utc")
            state, content = (seg["state"] if seg else ""), (seg["content_sha256"] if seg else "")
            if i["kind"] == "audio":                  # a native sound file: its own times and state (2026-12-11)
                start, end, state, content = d.get("start_utc"), d.get("end_utc"), d.get("state") or "", ""
            sids = [i["segment_id"]] if i["segment_id"] else (_jl(i["sources"]) or [])
            w.writerow([i["dest_rel_path"], i["kind"], i["sha256"], i["size_bytes"], ";".join(sids), start, end,
                        self._local(start), self._local(end), state, i["verified_utc"],
                        i["verify_method"], int(i["already_present"]),
                        i["content_sha256"] or content or ""])
        return ("\ufeff" + buf.getvalue()).encode("utf-8")  # BOM so Excel opens UTF-8 correctly

    def manifest(self, documents: list[dict[str, Any]]) -> bytes:
        b = self.batch
        derivs = self._derivatives()
        methods = sorted({i["verify_method"] for i in self.items if i["verify_method"]})
        doc = {
            "format": FORMAT, "format_version": FORMAT_VERSION,
            "export_id": b["batch_id"], "purpose": b["purpose"], "camera_id": b["camera_id"],
            **({"organization": self.organization} if self.organization else {}),
            **({"recording_log_head": self.log_head} if self.log_head else {}),
            "generated_utc": b["manifest_generated_utc"], "planned_utc": b["planned_utc"],
            "interval": {"start_utc": b["interval_start_utc"], "end_utc": b["interval_end_utc"],
                         "start_local": self._local(b["interval_start_utc"]),
                         "end_local": self._local(b["interval_end_utc"]),
                         "display_timezone": b["display_timezone"]},
            "drive": {"drive_id": b["drive_id"], **self.drive},
            "software": {"application": "Sentinel", "app_version": b["app_version"],
                         "ffmpeg_version": b["ffmpeg_version"]},
            "operator_id": b["operator_id"],
            "verification": {"file_hash": "SHA-256", "read_back_methods": methods,
                             "method_notes": {m: VERIFY_NOTES.get(m, "") for m in methods},
                             "rule": "every file listed was written as .partial, flushed, renamed, then read back "
                                     "from the drive and its SHA-256 compared with a value known beforehand "
                                     "(originals: the hash recorded when the recording was sealed; MP4s: the hash "
                                     "of the file as FFmpeg wrote it; documents: the hash of the generated text). "
                                     "MP4 pictures were additionally compared as stated per file in "
                                     "derivatives[].content_check (full | sampled | deferred).",
                             "content_check_configured": (self.plan.get("content_check") or {}).get("level", "full")},
            **({"sound": snd} if (snd := self._sound_summary(derivs)) else {}),
            "files": self._file_entries(),
            "originals": self._originals(),
            "derivatives": derivs,
            "gaps": self._gaps(),
            "motion": self._motion(),
            "motion_note": MOTION_NOTE,
            "coverage": self.plan.get("coverage", {}),
            "warnings": self.plan.get("warnings", []),
            "documents": documents,
            "notes": ["All stored times are UTC (ISO-8601, 'Z'). Local times use display_timezone.",
                      "Times are when the recording computer received the video, not the camera's own clock.",
                      "Nothing in this export claims forensic validation."],
        }
        return (json.dumps(doc, indent=2, sort_keys=False, ensure_ascii=False) + "\n").encode("utf-8")

    def sums(self, documents: list[dict[str, Any]]) -> bytes:
        rows = [(i["sha256"], i["dest_rel_path"]) for i in self.items]
        rows += [(d["sha256"], d["path"]) for d in documents]
        lines = [f"{h}  {p}" for h, p in sorted(rows, key=lambda r: r[1])]
        # Plain "<hash>  <path>" lines, paths relative to the drive root, LF endings, no comment
        # lines, so the file also works with `sha256sum -c` run from the drive root.
        return ("\n".join(lines) + "\n").encode("utf-8")

    def custody_sheet(self, sums_sha256: str, sums_rel: str, documents: list[dict[str, Any]]) -> bytes:
        """Chain-of-custody form for this export (hardening 2026-12-11, docs/11 G7): what the drive holds, then
        blank blocks for each hand-over, to print and fill in by hand. Written after SHA256SUMS.txt, whose
        SHA-256 it carries, so it is not in that list and changes nothing that is. Made only from frozen inputs
        (batch row, frozen document inputs, the generated SHA256SUMS.txt): the same bytes on every attempt.
        ``documents``: the documents listed in SHA256SUMS.txt (as passed to :meth:`sums`)."""
        b = self.batch
        kinds = [i["kind"] for i in self.items]
        total = len(self.items) + len(documents)
        videos, originals, damaged = kinds.count("mp4"), kinds.count("original"), kinds.count("quarantine")
        parts = [_count(videos, "video"), _count(originals, "original recording"),
                 _count(damaged, "damaged recording"), _count(total - videos - originals - damaged, "other file")]

        def when(iso: str | None) -> list[str]:
            return [self._local(iso) or "", f"({iso})"] if iso else ["not recorded"]

        def field(label: str, values: list[str]) -> list[str]:
            return [f"  {label:<20}{values[0]}"] + [f"  {'':<20}{v}" for v in values[1:]]

        sums_win = sums_rel.replace("/", "\\")
        head = self.log_head
        lines = ["CHAIN OF CUSTODY - SENTINEL REVIEW DRIVE",
                 "========================================",
                 "Print this sheet and keep it with the drive. Fill in one block each time the",
                 "drive passes from one person to another.",
                 "",
                 "This sheet is a form. It is not listed in SHA256SUMS.txt and is not one of",
                 "the checked files, because it is written on after the export. Your agency",
                 "may use its own custody form instead (for example DA Form 4137); if so,",
                 "copy the details below onto that form.",
                 "",
                 "WHAT THIS DRIVE HOLDS (filled in by Sentinel when the export was made)"]
        lines += field("Export ID:", [str(b["batch_id"])])
        lines += field("Camera:", [str(b["camera_id"])])
        if self.organization:
            lines += field("Organisation:", [self.organization])
        lines += field("Recordings from:", when(b["interval_start_utc"]))
        lines += field("Recordings to:", when(b["interval_end_utc"]))
        lines += field("Prepared:", when(b["manifest_generated_utc"]))
        lines += field("Operator:", [str(b["operator_id"] or "not recorded")])
        lines += field("Drive:", [" ".join(x for x in (str(self.drive.get("label") or ""), str(b["drive_id"])) if x)])
        lines += [f"  Files listed in SHA256SUMS.txt: {total} ({', '.join(parts)})",
                  "  SHA256SUMS.txt is the file", f"      {sums_win}",
                  "  SHA-256 of SHA256SUMS.txt (also written in the recording computer's log",
                  "  when the export completed):", f"      {sums_sha256}",
                  "  Recording log fingerprint when the drive was made:"]
        lines += ([f"      entry {head['seq']}, written {head.get('utc') or 'time not recorded'}", f"      {head['hash']}"]
                  if head else ["      not available"])
        lines += ["",
                  "TO CHECK THE DRIVE AGAINST THIS SHEET",
                  "  Open PowerShell and type (E: is the drive letter):",
                  f"    Get-FileHash -Algorithm SHA256 -LiteralPath \"E:\\{sums_win}\"",
                  "  The Hash shown must equal the SHA-256 of SHA256SUMS.txt above. Then check",
                  "  the files against SHA256SUMS.txt as README_FIRST.txt explains.",
                  ""]
        for n in range(1, 7):
            lines += [f"HAND-OVER {n}",
                      "  Released by (name, organisation): ______________________________________",
                      "  Signature: ____________________________",
                      "  Received by (name, organisation): ______________________________________",
                      "  Signature: ____________________________",
                      "  Date and time: _________________________  Reason: ________________________",
                      ""]
        return "\r\n".join(lines).encode("utf-8")

    def html(self) -> bytes:
        b = self.batch
        e = html.escape
        derivs = self._derivatives()
        gaps = self._gaps()
        warns = self.plan.get("warnings", [])
        quarantined = [o for o in self._originals() if o["quarantined"]]
        hevc = any((s or {}).get("video_codec") == "hevc" for s in self.segments.values())
        cov = self.plan.get("coverage", {})
        rows = []
        snd = self._sound_summary(derivs)
        for d in derivs:
            # A file timed from its date also carries clock_anomaly (F-VID-1); its own text says why.
            flags = [FLAG_TEXT.get(f, f) for f in d["flags"]
                     if not (f == "clock_anomaly" and "time_from_file_mtime" in d["flags"])]
            if d["audio"]["included"]:
                made = {o["made_by_recorder"] for o in d["audio"]["sound_origin"]}
                kind = " (AAC copy made by the recorder)" if made == {True} else ""
                flags.append(("with sound" if d["audio"]["in_every_source"] else "sound for part of it") + kind)
            elif d["audio"]["in_originals"]:
                flags.append("sound only in the original recordings")
            notes = "; ".join(flags)
            marks = [f"{_clock(m['from_s'])}&ndash;{_clock(m['to_s'])}" for m in d["motion"]]
            motion_cell = (", ".join(marks[:MAX_MOTION_LISTED])
                           + (f" and {len(marks) - MAX_MOTION_LISTED} more (see manifest)" if len(marks) > MAX_MOTION_LISTED
                              else "")) if marks else "&mdash;"
            dur = parse_iso_utc(d["end_utc"]) - parse_iso_utc(d["start_utc"]) if d["start_utc"] and d["end_utc"] else 0
            lvl = d["content_check"]["level"]
            rows.append(f"<tr><td>{e(d['start_local'] or '')}</td><td>{e(d['end_local'] or '')}</td>"
                        f"<td>{_dur(dur)}</td><td class='path'>{e(d['path'].replace('/', chr(92)))}</td>"
                        f"<td>{motion_cell}</td>"
                        f"<td>{e(HTML_LEVEL.get(lvl, lvl))}</td><td>{e(notes)}</td></tr>")
        gap_rows = []
        for g in gaps:
            dur = g.get("duration_s")
            gap_rows.append(f"<tr class='gap'><td>{e(g['start_local'] or 'unknown')}</td>"
                            f"<td>{e(g['end_local'] or ('still ongoing' if g.get('open') else 'unknown'))}</td>"
                            f"<td>{_dur(dur) if dur is not None else ''}</td><td>{e(g['reason_text'])}"
                            + (f"<br><span style='font-weight:400'>{e(g['attempts_note'])}</span>" if g.get("attempts_note")
                               else "") + "</td></tr>")
        warn_items = "".join(f"<li>{e(w.get('message', w.get('code', '')))}</li>" for w in warns)
        q_items = "".join(f"<li class='path'>{e(o['exported_path'].replace('/', chr(92)))} "
                          f"({e(o['start_local'] or 'time unknown')})</li>" for o in quarantined)
        unacc = cov.get("unaccounted") or []
        page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sentinel export summary</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:24px;color:#111;background:#fff;max-width:1100px}}
h1{{font-size:24px}} h2{{font-size:19px;margin-top:28px}}
table{{border-collapse:collapse;width:100%}} th,td{{border:1px solid #bbb;padding:6px 8px;text-align:left;vertical-align:top}}
th{{background:#eee}} tr.gap td{{background:#fde2e2;color:#7a0000;font-weight:600}}
.box{{border:2px solid #2a6;background:#eefaf1;padding:10px 14px}} .warn{{border:2px solid #c60;background:#fff4e5;padding:10px 14px}}
.bad{{border:2px solid #b00;background:#fde2e2;padding:10px 14px}} .path{{font-family:Consolas,monospace;font-size:13px}}
small{{color:#555}}
</style></head><body>
<h1>Sentinel review drive &mdash; export summary</h1>
<div class="box"><b>Recordings from {e(self._local(b['interval_start_utc']) or '')} to {e(self._local(b['interval_end_utc']) or '')}</b><br>
{('Organisation: ' + e(self.organization) + '. ') if self.organization else ''}Camera: {e(b['camera_id'])}. Every file listed was copied to this drive and then read back and checked.</div>
{('<p><small>Recording log fingerprint when this drive was made: entry ' + str(self.log_head['seq']) + ', ' + e(self.log_head['hash']) + ' (' + e(self.log_head['utc']) + '). Keep this drive: it lets the recording log be checked for later changes.</small></p>') if self.log_head else ''}
<h2>How to watch</h2>
<p>Open the <b>Recordings</b> folder, then the folder for the day, and double-click a video. File names are the local
start and end time followed by the time zone. A new file starts after every gap.</p>
{HEVC_NOTE if hevc else ''}
{SOUND_NOTE.format(text=e(snd["statement"])) if snd else ''}
<h2>Videos ({len(derivs)})</h2>
<table><tr><th>Starts</th><th>Ends</th><th>Length</th><th>File</th><th>Motion (time into the video)</th><th>Pictures compared with originals</th><th>Notes</th></tr>
{''.join(rows) or '<tr><td colspan=7>No videos in this export.</td></tr>'}
</table>
<p><small>{e(MOTION_NOTE)}</small></p>
<p><small>Every file's bytes were read back from this drive and checked. "All frames checked": every picture of the
video was compared with the original recordings. "Sample of frames checked": the number of pictures and selected
parts were compared. "Pictures not yet checked": only the bytes were checked so far.</small></p>
<h2>Gaps &mdash; periods with no recording ({len(gaps)})</h2>
{'<p>None recorded.</p>' if not gaps else '<table><tr><th>From</th><th>To</th><th>Length</th><th>Reason</th></tr>' + ''.join(gap_rows) + '</table>'}
{'<div class="bad"><b>Unexplained time:</b> ' + str(len(unacc)) + ' period(s) have neither video nor a recorded gap. Treat them as missing.</div>' if unacc else ''}
{'<h2>Warnings</h2><div class="warn"><ul>' + warn_items + '</ul></div>' if warns else ''}
{'<h2>Damaged recordings (Quarantine folder)</h2><div class="warn"><p>These files could not be played. They are kept unchanged for examination.</p><ul>' + q_items + '</ul></div>' if quarantined else ''}
<h2>About this export</h2>
<table>
<tr><th>Export ID</th><td class="path">{e(b['batch_id'])}</td></tr>
<tr><th>Prepared</th><td>{e(self._local(b['manifest_generated_utc']) or '')} ({e(b['manifest_generated_utc'] or '')})</td></tr>
<tr><th>Operator</th><td>{e(b['operator_id'] or 'not recorded')}</td></tr>
<tr><th>Time zone used for names</th><td>{e(b['display_timezone'])}</td></tr>
<tr><th>Drive</th><td>{e(self.drive.get('label') or '')} <small class="path">{e(b['drive_id'])}</small></td></tr>
<tr><th>Software</th><td>Sentinel {e(b['app_version'])}; {e(b['ffmpeg_version'] or 'FFmpeg version unknown')}</td></tr>
{('<tr><th>Chain of custody</th><td>A form to print and fill in at each hand-over: <span class="path">' + e(layout.custody_rel_path(b['stamp'], b['batch_id'])) + '</span> at the top of the drive (not one of the checked files).</td></tr>') if b.get('stamp') else ''}
</table>
<h2>Checking files</h2>
<p>The <b>Manifests</b> folder lists the SHA-256 fingerprint of every file. To check a file on Windows, open PowerShell and run
<span class="path">Get-FileHash -Algorithm SHA256 -LiteralPath "&lt;file&gt;"</span>, then compare the result with
<span class="path">SHA256SUMS.txt</span>. Instructions are in <span class="path">README_FIRST.txt</span>.
The original recordings (<b>Originals</b> folder) and the MP4 videos have different fingerprints because their file
format differs; the MP4 pictures were checked frame by frame against the originals.</p>
<p><small>Times are when the recording computer received the video. This summary does not claim forensic validation.</small></p>
</body></html>
"""
        return page.replace("\n", "\r\n").encode("utf-8")


# How each review MP4 was made, by how its sound got into it (media.review_audio). Without sound the text is
# the one used before sound existed.
MADE_BY = {None: "FFmpeg concat demuxer, stream copy (-c copy), -movflags +faststart; no re-encoding",
           "copy": "FFmpeg concat demuxer, stream copy of pictures and sound (-c:v copy -c:a copy), -movflags "
                   "+faststart; nothing is re-encoded in this step (the sound in the original recordings is "
                   "described in audio.sound_origin)",
           "aac": "FFmpeg concat demuxer; pictures stream-copied (-c:v copy, not re-encoded); sound converted to "
                  "AAC in this step (-c:a aac, lossy); -movflags +faststart"}
# The step from the original recording files (.ts) to the MP4, for the sound (F-AUD-4: "copied unchanged" is
# said only of this step).
NATIVE_EXPORT_WORDS = ("the sound files (.mka) exported beside the original recordings, listed under "
                       "native_sound_files")

STEP_TEXT = {None: "",
             "copy": "The MP4 videos carry that sound copied unchanged from the original recording files (.ts); "
                     "making the MP4 did not change it.",
             "aac": "For the MP4 videos that sound was converted to AAC (lossy) from the original recording files "
                    "(.ts)."}

MAX_MOTION_LISTED = 12
MOTION_NOTE = ("Motion times show where Sentinel's motion detector saw the picture change, as hours:minutes:"
               "seconds into each video, to help find activity. They are approximate (start watching a few "
               "seconds earlier) and are not evidence that nothing happened at other times: watch the whole "
               "video where it matters.")


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _clock(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def _level_of(i: dict[str, Any], d: dict[str, Any]) -> str:
    return i.get("content_check") or (d.get("content") or {}).get("level") or "full"


def _content_of(i: dict[str, Any], d: dict[str, Any]) -> dict[str, Any]:
    c = dict(d.get("content") or {})
    c["level"] = _level_of(i, d)
    c.setdefault("unverifiable_damaged_frames", [])
    c["checked_utc"] = i.get("content_verified_utc")
    return c


def _dur(seconds: float | None) -> str:
    if seconds is None:
        return ""
    if seconds < 0:
        # (hardening 2026-12-11; review 2026-12-10 finding 5) An end recorded before the start is not a length.
        # Rounding and divmod used to print -0.6 s as "-1 h 59 min", which reads as a gap of two hours.
        by = "under 1 s" if round(-seconds) == 0 else _length(-seconds)
        return f"none: the end is recorded {by} before the start (clock problem)"
    return _length(seconds)


def _length(seconds: float) -> str:
    """A length of zero or more seconds."""
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min {sec:02d} s"
    return f"{sec} s"
