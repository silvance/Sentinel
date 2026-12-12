#!/usr/bin/env python3
"""sentinel_verify.py - a second, independent check of Sentinel review drives, archive drives,
per-picture fingerprint lists and recording logs.

It is ONE file that needs only Python 3.8 or later and its standard library. It does not use any
part of Sentinel. It was written from Sentinel's published formats (docs/03, docs/04, docs/07,
docs/13 and the format notes at the top of the files that write them; the recording log's rules from
docs/12, the normative specification), so an examiner can read it,
run it on a copy of the evidence, and compare its answer with Sentinel's own.

    python sentinel_verify.py drive  <top folder of the drive, or of a copy of it>
    python sentinel_verify.py frames <video> <framehash.txt> [<framehash.txt> ...] [--ffmpeg PATH]
    python sentinel_verify.py ledger <sentinel.db> [--anchors-from DRIVE]... [--expect-head SEQ:HASH]...
                                                   [--camera ID] [--no-local-anchors]

Add --json to any command for a machine-readable report on standard output.

Exit status (all commands):
    0  consistent: everything that was checked matches
    1  altered or missing: at least one file, list or log entry does not match
    2  could not check everything (no "altered" finding, but part of the check was not possible)

This is a cross-check, not a validation. It answers "do these files and this log agree with the
lists and fingerprints Sentinel wrote?" It cannot say whether what Sentinel wrote was true, and a
person who could rewrite both a file and every list that names it, with nothing copied elsewhere
first, is not detected by any check of this kind. docs/13_INDEPENDENT_VERIFICATION.md says more.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

TOOL_VERSION = "2"      # 2: reads recording logs of chain format 2 (docs/12 section 3.1)
EXIT_CONSISTENT, EXIT_ALTERED, EXIT_NOT_CHECKED = 0, 1, 2
HEX64 = re.compile(r"[0-9a-f]{64}\Z")


# =====================================================================================================
# The report every command fills in
# =====================================================================================================
class Report:
    """What was found. ``problems`` make the result ALTERED (exit 1); ``not_checked`` make it NOT
    CONFIRMED (exit 2) when there is no problem; ``notes`` never change the result."""

    def __init__(self, command, target):
        self.command, self.target = command, target
        self.problems = []      # dicts: code, message, and where (path or log entry)
        self.not_checked = []
        self.notes = []
        self.facts = []         # (label, value) lines shown at the top
        self.extra = {}         # more machine-readable detail for --json

    def problem(self, code, message, **where):
        self.problems.append(dict(code=code, message=message, **where))

    def unchecked(self, code, message, **where):
        self.not_checked.append(dict(code=code, message=message, **where))

    def exit_code(self):
        if self.problems:
            return EXIT_ALTERED
        return EXIT_NOT_CHECKED if self.not_checked else EXIT_CONSISTENT

    def result_word(self):
        return {EXIT_CONSISTENT: "CONSISTENT", EXIT_ALTERED: "ALTERED",
                EXIT_NOT_CHECKED: "NOT CONFIRMED"}[self.exit_code()]

    def to_json(self):
        doc = {"tool": "sentinel_verify", "tool_version": TOOL_VERSION, "command": self.command,
               "target": self.target, "result": self.result_word(), "exit_code": self.exit_code(),
               "facts": {k: v for k, v in self.facts}, "problems": self.problems,
               "not_checked": self.not_checked, "notes": self.notes}
        doc.update(self.extra)
        return json.dumps(doc, indent=2, ensure_ascii=False)

    def to_text(self, title, explain, limit=200):
        lines = [title, "=" * len(title), "Checked: " + self.target]
        lines += ["%s: %s" % (k, v) for k, v in self.facts]
        lines += ["", "RESULT: %s - %s" % (self.result_word(), explain[self.exit_code()])]
        for head, items in (("Problems", self.problems), ("Not checked", self.not_checked)):
            if items:
                lines += ["", "%s (%d):" % (head, len(items))]
                for it in items[:limit]:
                    lines.append("  - " + it["message"])
                if len(items) > limit:
                    lines.append("  ... and %d more (use --json for all)" % (len(items) - limit))
        if self.notes:
            lines += ["", "Notes:"] + ["  - " + n for n in self.notes[:limit]]
            if len(self.notes) > limit:
                lines.append("  ... and %d more (use --json for all)" % (len(self.notes) - limit))
        return "\n".join(lines)


def sha256_file(path):
    """(lowercase hex SHA-256, number of bytes) of a file, read in 1 MiB pieces."""
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                return h.hexdigest(), n
            h.update(block)
            n += len(block)


def parse_utc(text):
    """Sentinel's UTC times look like 2026-11-09T14:00:00.123456Z. None if it is not one."""
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


SPEC_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{1,6}Z\Z")


def spec_utc(text):
    """docs/12 s3.3: a time compared by verification is read as a UTC instant of the form
    YYYY-MM-DDTHH:MM:SS.fZ with one to six fraction digits; None (no comparison holds) otherwise."""
    if not isinstance(text, str) or not SPEC_UTC.match(text):
        return None
    return parse_utc(text)


def _not_json(name):
    raise ValueError("%s is not JSON" % name)


def parse_json(text):
    """JSON text as RFC 8259 defines it: NaN and Infinity are not JSON (Python's json module accepts them)."""
    return json.loads(text, parse_constant=_not_json)


# =====================================================================================================
# Saved copies of the recording log's head ("fingerprints"), as Sentinel writes them on drives
# =====================================================================================================
# Line format of chain_heads.log (docs/07 "Anchoring"):
#   <UTC when saved> seq=<n> hash=<64 hex> entry_utc=<UTC of entry n> reason=<word> [chain=<64 hex>]
# chain= (since 2026-11-12) is the hash of entry 0 of the log the head belongs to: a label telling
# logs apart, never evidence. A review export's Export_Manifest.json carries the same values in
# "recording_log_head" (seq, hash, utc, chain).
HEAD_LINE = re.compile(r"^(?P<utc>\S+) seq=(?P<seq>\d+) hash=(?P<hash>[0-9a-f]{64}) entry_utc=(?P<eutc>\S*) "
                       r"reason=(?P<reason>\S+?)(?: chain=(?P<chain>[0-9a-f]{64}))?$")


def read_head_log(path, drive=None, camera=None, label=None):
    """(heads, unreadable line numbers) of one chain_heads.log. A partial last line (power cut) is
    expected now and then and is reported, not fatal."""
    heads, bad = [], []
    text = Path(path).read_bytes().decode("ascii", "replace")
    for i, raw in enumerate(text.split("\n"), 1):          # LF line ends (docs/12 s8.1); a CR is white space
        if not raw.strip():
            continue
        m = HEAD_LINE.match(raw.strip())
        if m is None:
            bad.append(i)
            continue
        heads.append({"seq": int(m.group("seq")), "hash": m.group("hash"), "entry_utc": m.group("eutc"),
                      "saved_utc": m.group("utc"), "reason": m.group("reason"), "chain": m.group("chain"),
                      "source": "%s line %d" % (label or path, i), "drive": drive, "camera": camera})
    return heads, bad


def head_from_manifest(doc, path, drive=None):
    """The recording_log_head of a review export manifest, or None."""
    h = doc.get("recording_log_head") if isinstance(doc, dict) else None
    if not isinstance(h, dict) or type(h.get("seq")) is not int or not HEX64.match(str(h.get("hash"))):
        return None
    chain = h.get("chain") if HEX64.match(str(h.get("chain"))) else None
    camera = doc.get("camera_id") if isinstance(doc.get("camera_id"), str) else None
    return {"seq": h["seq"], "hash": h["hash"], "entry_utc": h.get("utc") if isinstance(h.get("utc"), str) else None,
            "saved_utc": h.get("utc") if isinstance(h.get("utc"), str) else None, "reason": "review_export",
            "chain": chain, "source": "recording_log_head in %s" % path, "drive": drive, "camera": camera}


def heads_on_drive(path):
    """Every saved head on a drive (or a copy of one): archive drives keep them in
    Sentinel/<camera>/INDEX/chain_heads.log, review drives in Manifests/*/Export_Manifest.json.
    Given a folder inside a drive, the drive's top folder is found the way Sentinel does (the
    nearest parent that holds either). Returns (heads, notes)."""
    path = Path(path)
    notes, logs, manifests = [], [], []
    if path.is_file():
        logs = [path] if path.suffix == ".log" else []
        manifests = [path] if path.suffix == ".json" else []
    else:
        for base in [path] + list(path.parents):
            try:
                logs = sorted(base.glob("Sentinel/*/INDEX/chain_heads.log"))
                manifests = sorted(base.glob("Manifests/*/Export_Manifest.json"))
            except OSError:
                logs, manifests = [], []
            if logs or manifests:
                if base != path:
                    notes.append("%s is a folder inside a drive; the saved heads were read from %s" % (path, base))
                break
    heads = []
    for lg in logs:
        camera = lg.parent.parent.name if lg.parent.name == "INDEX" else None
        try:
            found, bad = read_head_log(lg, str(path), camera)
        except OSError as exc:
            notes.append("%s could not be read (%s)" % (lg, exc))
            continue
        heads += found
        notes += ["line %d of %s could not be read" % (i, lg) for i in bad]
    for m in manifests:
        try:
            doc = json.loads(m.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            notes.append("%s could not be read (%s)" % (m, exc))
            continue
        h = head_from_manifest(doc, m, str(path))
        if h is not None:
            heads.append(h)
    if not logs and not manifests:          # docs/12 s8.2: a note; s9.4 makes the result NOT CONFIRMED
        notes.append("%s: no saved recording-log heads were found there (not an archive or review drive?)" % path)
    return heads, notes


# =====================================================================================================
# Command "drive": review drives and archive drives
# =====================================================================================================
# Names an operating system (not a person, not Sentinel) puts at the top of a volume, and small
# files a file browser may leave in any folder. They are reported as notes, never as evidence.
OS_TOP_ENTRIES = {"system volume information", "$recycle.bin", "recycler", "lost+found", ".trashes", ".fseventsd",
                  ".spotlight-v100", ".trash-1000", ".trash-0"}
OS_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
PARTIAL = ".partial"              # a copy Sentinel had not finished (never counted as a copy)
SET_ASIDE = ".unverified-"        # archive: a file that failed Sentinel's read-back check, kept aside


class Listing:
    """Every claim "this file has this SHA-256 (and size)" found in the lists on the drive, and the
    files Sentinel writes outside the lists on purpose."""

    def __init__(self):
        self.claims = {}            # relative path -> list of (sha256, size or None, which list)
        self.outside = {}           # relative path -> why it is not in any list
        self.lists = []             # (relative path, sha256) of the lists themselves

    def claim(self, rel, sha, size, source):
        self.claims.setdefault(rel, []).append((sha, size, source))


def _rel_ok(rel):
    """A listed path must stay inside the drive: relative, '/' separated, no '..' part."""
    return (isinstance(rel, str) and rel and not rel.startswith(("/", "\\")) and ":" not in rel
            and ".." not in rel.replace("\\", "/").split("/"))


def _read_sums(path, rel, rep):
    """SHA256SUMS.txt: lines '<64 lowercase hex>  <path>' (two spaces). Returns {path: sha}."""
    out = {}
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        rep.problem("list_unreadable", "%s cannot be read (%s)." % (rel, exc), path=rel)
        return None
    for i, line in enumerate(text.splitlines(), 1):
        if not line:
            continue
        sha, sep, name = line.partition("  ")
        if not sep or not HEX64.match(sha) or not name:
            rep.problem("list_unreadable", "Line %d of %s is not '<SHA-256>  <path>'." % (i, rel), path=rel)
            continue
        if name in out and out[name] != sha:
            rep.problem("lists_disagree", "%s lists %s twice with different SHA-256." % (rel, name), path=rel)
        out[name] = sha
    return out


def _read_json(path, rel, rep):
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        rep.problem("list_unreadable", "%s cannot be read as JSON (%s)." % (rel, exc), path=rel)
        return None


def _read_csv(path, rel, rep):
    """Rows of a CSV list as dicts (a leading byte-order mark is allowed)."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text, newline="")))
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        rep.problem("list_unreadable", "%s cannot be read as CSV (%s)." % (rel, exc), path=rel)
        return None


def _entries(items, rel, rep):
    """{path: (sha256, size)} from JSON list entries that carry path, sha256 and size_bytes."""
    out = {}
    for e in items if isinstance(items, list) else []:
        if not isinstance(e, dict) or not _rel_ok(e.get("path")) or not HEX64.match(str(e.get("sha256"))):
            rep.problem("list_unreadable", "%s holds an entry without a usable path and SHA-256: %s"
                        % (rel, json.dumps(e)[:200]), path=rel)
            continue
        size = e.get("size_bytes")
        out[e["path"]] = (e["sha256"], size if type(size) is int else None)
    return out


def _compare_lists(a, a_name, b, b_name, rep, sizes=True):
    """Two lists of the same files must agree path by path."""
    for p in sorted(set(a) | set(b)):
        if p not in a or p not in b:
            rep.problem("lists_disagree", "%s is in %s but not in %s." % (p, b_name if p in b else a_name,
                                                                         a_name if p in b else b_name), path=p)
        elif a[p][0] != b[p][0] or (sizes and a[p][1] is not None and b[p][1] is not None and a[p][1] != b[p][1]):
            rep.problem("lists_disagree", "%s has different values in %s and %s." % (p, a_name, b_name), path=p)


def check_review_export(root, mdir, listing, heads, rep):
    """One review export: Manifests/<export>/ with Export_Manifest.json, Export_Manifest.csv and
    SHA256SUMS.txt (src/sentinel/export/manifest.py). SHA256SUMS.txt lists every file of the export,
    including the README, the summary page, the CSV and the JSON manifest; it does not list itself.
    The JSON lists the same files: files[] (videos, originals, fingerprint lists) and documents[]
    (all documents except itself)."""
    rel_dir = mdir.relative_to(root).as_posix()
    sums_p, json_p, csv_p = mdir / "SHA256SUMS.txt", mdir / "Export_Manifest.json", mdir / "Export_Manifest.csv"
    if not sums_p.is_file() and not json_p.is_file():
        rep.problem("list_missing", "%s holds no SHA256SUMS.txt and no Export_Manifest.json." % rel_dir, path=rel_dir)
        return
    sums = doc = None
    for p, name in ((sums_p, "SHA256SUMS.txt"), (json_p, "Export_Manifest.json")):
        if not p.is_file():
            rep.problem("list_missing", "%s/%s is missing." % (rel_dir, name), path=rel_dir + "/" + name)
    if sums_p.is_file():
        sums = _read_sums(sums_p, rel_dir + "/SHA256SUMS.txt", rep)
    if json_p.is_file():
        doc = _read_json(json_p, rel_dir + "/Export_Manifest.json", rep)
    listing.outside[rel_dir + "/SHA256SUMS.txt"] = "the list of the export (its SHA-256 is in the recording log)"
    for p in sorted(mdir.glob("Content_Verification_*.json")):
        listing.outside[p.relative_to(root).as_posix()] = "a later picture-by-picture check record"
        _content_record(root, p, rep)
    if sums is not None:
        listing.lists.append((rel_dir + "/SHA256SUMS.txt", sha256_file(sums_p)[0]))
        for p, sha in sums.items():
            if _rel_ok(p):
                listing.claim(p, sha, None, rel_dir + "/SHA256SUMS.txt")
            else:
                rep.problem("path_outside", "%s/SHA256SUMS.txt names a path outside the drive: %s" % (rel_dir, p),
                            path=p)
    if doc is None:
        return
    if not isinstance(doc, dict) or doc.get("format") != "sentinel-review-export":
        rep.problem("list_unreadable", "%s/Export_Manifest.json is not a Sentinel review export manifest." % rel_dir,
                    path=rel_dir)
        return
    if doc.get("format_version") != 1:
        rep.unchecked("unknown_format", "%s/Export_Manifest.json has format_version %r; this tool knows version 1."
                      % (rel_dir, doc.get("format_version")), path=rel_dir)
    listing.lists.append((rel_dir + "/Export_Manifest.json", sha256_file(json_p)[0]))
    name = rel_dir + "/Export_Manifest.json"
    files = _entries(doc.get("files"), name, rep)
    documents = _entries(doc.get("documents"), name, rep)
    for p, (sha, size) in list(files.items()) + list(documents.items()):
        listing.claim(p, sha, size, name)
    if sums is not None:
        listed = dict(files)
        listed.update(documents)
        in_sums = {p: (s, None) for p, s in sums.items() if p != name}
        _compare_lists(listed, name, in_sums, rel_dir + "/SHA256SUMS.txt", rep, sizes=False)
        if name not in sums:
            rep.problem("lists_disagree", "%s/SHA256SUMS.txt does not list Export_Manifest.json." % rel_dir, path=name)
    if csv_p.is_file():
        rows = _read_csv(csv_p, rel_dir + "/Export_Manifest.csv", rep)
        if rows is not None:
            in_csv = {}
            for r in rows:
                size = r.get("size_bytes") or ""
                in_csv[r.get("path") or ""] = (r.get("sha256") or "", int(size) if size.isdigit() else None)
            _compare_lists(files, name, in_csv, rel_dir + "/Export_Manifest.csv", rep)
    # An original on a review drive is a bit-for-bit copy: its SHA-256 must be the one recorded when the
    # recording was sealed, which the manifest also states (originals[].sealed_sha256).
    for o in doc.get("originals") or []:
        if isinstance(o, dict) and o.get("exported_path") in files and o.get("sealed_sha256"):
            if files[o["exported_path"]][0] != o["sealed_sha256"]:
                rep.problem("lists_disagree", "%s: the manifest's file entry and the recording's sealed SHA-256 "
                            "differ." % o["exported_path"], path=o["exported_path"])
    h = head_from_manifest(doc, name)
    if h is not None:
        heads.append(h)


def _content_record(root, path, rep):
    """A Content_Verification_*.json document (written after the export, outside its lists) says
    which videos Sentinel later compared picture by picture. Its results are reported, not checked."""
    rel = path.relative_to(root).as_posix()
    try:
        doc = json.loads(path.read_bytes().decode("utf-8"))
        videos = [v for v in doc.get("videos") or [] if isinstance(v, dict)]
    except (OSError, UnicodeDecodeError, ValueError, AttributeError) as exc:
        rep.notes.append("%s could not be read (%s)." % (rel, exc))
        return
    bad = [v.get("path") for v in videos if v.get("result") != "OK"]
    rep.notes.append("%s: Sentinel's later picture check covered %d video(s)%s. This record is not in any list on "
                     "the drive." % (rel, len(videos), (", %d NOT OK: %s" % (len(bad), ", ".join(map(str, bad[:5]))))
                                     if bad else ", all OK"))


ARCHIVE_INDEX_FILES = ("archive_index.json", "archive_index.csv", "gaps.csv", "SHA256SUMS.txt",
                       "verified_journal.csv", "chain_heads.log")
JOURNAL_FIELDS = ("verified_utc", "camera_id", "segment_id", "kind", "sha256", "size_bytes", "path")


def check_archive_camera(root, index_dir, listing, heads, rep):
    """One camera on an archive drive: Sentinel/<camera>/INDEX/ (src/sentinel/archive/index.py).
    archive_index.json lists copies[] and carried_forward[] (path, sha256, size_bytes);
    SHA256SUMS.txt and archive_index.csv list the same files. verified_journal.csv has one line per
    copy verified since (and before) the index was last written."""
    camera = index_dir.parent.name
    rel_dir = index_dir.relative_to(root).as_posix()
    for n in ARCHIVE_INDEX_FILES:
        listing.outside[rel_dir + "/" + n] = "the archive index of camera %s" % camera
    j_path, s_path, c_path = (index_dir / "archive_index.json", index_dir / "SHA256SUMS.txt",
                              index_dir / "archive_index.csv")
    listed, generated = {}, None
    if j_path.is_file():
        doc = _read_json(j_path, rel_dir + "/archive_index.json", rep)
        if isinstance(doc, dict) and doc.get("format") == "sentinel-archive-index":
            if doc.get("format_version") not in (1, 2):
                rep.unchecked("unknown_format", "%s/archive_index.json has format_version %r; this tool knows "
                              "versions 1 and 2." % (rel_dir, doc.get("format_version")), path=rel_dir)
            listing.lists.append((rel_dir + "/archive_index.json", sha256_file(j_path)[0]))
            name = rel_dir + "/archive_index.json"
            listed = _entries(list(doc.get("copies") or []) + list(doc.get("carried_forward") or []), name, rep)
            for p, (sha, size) in listed.items():
                listing.claim(p, sha, size, name)
            for e in doc.get("set_aside_files") or []:
                if isinstance(e, dict) and isinstance(e.get("path"), str):
                    listing.outside[e["path"]] = "set aside by Sentinel: it failed the read-back check (not a copy)"
            generated = parse_utc(doc.get("generated_utc"))
        elif doc is not None:
            rep.problem("list_unreadable", "%s/archive_index.json is not a Sentinel archive index." % rel_dir,
                        path=rel_dir)
    if s_path.is_file():
        sums = _read_sums(s_path, rel_dir + "/SHA256SUMS.txt", rep)
        if sums is not None:
            listing.lists.append((rel_dir + "/SHA256SUMS.txt", sha256_file(s_path)[0]))
            for p, sha in sums.items():
                if _rel_ok(p):
                    listing.claim(p, sha, None, rel_dir + "/SHA256SUMS.txt")
                else:
                    rep.problem("path_outside", "%s/SHA256SUMS.txt names a path outside the drive: %s"
                                % (rel_dir, p), path=p)
            if j_path.is_file():
                _compare_lists(listed, rel_dir + "/archive_index.json", {p: (s, None) for p, s in sums.items()},
                               rel_dir + "/SHA256SUMS.txt", rep, sizes=False)
    if c_path.is_file() and j_path.is_file():
        rows = _read_csv(c_path, rel_dir + "/archive_index.csv", rep)
        if rows is not None:
            in_csv = {}
            for r in rows:
                size = r.get("size_bytes") or ""
                in_csv[r.get("path") or ""] = (r.get("sha256") or "", int(size) if size.isdigit() else None)
            _compare_lists(listed, rel_dir + "/archive_index.json", in_csv, rel_dir + "/archive_index.csv", rep)
    journal = index_dir / "verified_journal.csv"
    if journal.is_file():
        _check_journal(journal, rel_dir, listed, generated, listing, rep)
    if not j_path.is_file():
        has_files = journal.is_file() or any((index_dir.parent).glob("*/*.ts"))
        if has_files:
            rep.problem("list_missing", "%s/archive_index.json is missing, but the camera folder holds recordings "
                        "(Sentinel writes the index before the first copy)." % rel_dir, path=rel_dir)
    log = index_dir / "chain_heads.log"
    if log.is_file():
        found, bad = read_head_log(log, None, camera, rel_dir + "/chain_heads.log")
        heads += found
        rep.notes += ["Line %d of %s/chain_heads.log could not be read (a power cut can leave a partial last "
                      "line)." % (i, rel_dir) for i in bad]
    for p in sorted(index_dir.parent.glob("Playlists/*.m3u")):     # playlists of Sentinel 0.3.21 and older
        listing.outside[p.relative_to(root).as_posix()] = "a playlist (points at recordings; not evidence)"


def _check_journal(path, rel_dir, listed, generated, listing, rep):
    """verified_journal.csv: 'verified_utc,camera_id,segment_id,kind,sha256,size_bytes,path' after a
    header line. A last line without a line end was torn by a power cut and is ignored (as Sentinel
    does). A line for a file the index does not list is a copy verified after the index was written
    (it must be on the drive), or one the recorder later found missing or damaged and dropped from
    the index (it may be gone)."""
    name = rel_dir + "/verified_journal.csv"
    try:
        text = path.read_bytes().decode("utf-8", "replace")
    except OSError as exc:
        rep.unchecked("file_unreadable", "%s could not be read (%s)." % (name, exc), path=name)
        return
    lines = text.split("\n")
    if lines and lines[-1]:
        rep.notes.append("%s ends with an unfinished line (a power cut while writing); it was ignored." % name)
    for i, ln in enumerate(lines[1:-1], 2):
        parts = ln.split(",")
        if len(parts) != len(JOURNAL_FIELDS) or not HEX64.match(parts[4]) or not parts[5].isdigit():
            rep.notes.append("Line %d of %s could not be read; it was ignored." % (i, name))
            continue
        e = dict(zip(JOURNAL_FIELDS, parts))
        p, sha, size = e["path"], e["sha256"], int(e["size_bytes"])
        if not _rel_ok(p):
            rep.problem("path_outside", "%s names a path outside the drive: %s" % (name, p), path=p)
            continue
        if p in listed:
            if listed[p][0] != sha:
                rep.problem("lists_disagree", "%s and the index give %s different SHA-256." % (name, p), path=p)
            continue
        when = parse_utc(e["verified_utc"])
        if generated is None or when is None or when > generated:
            listing.claim(p, sha, size, name)            # verified after the index was written
        else:
            listing.outside.setdefault(p, "dropped from the index written after it was copied (the recorder "
                                          "found it missing or damaged)")
            listing.claim(p, sha, size, name + " (only if still present)")


def _custody_forms(root, exports, listing, rep):
    """Chain_of_Custody_<stamp>_<id8>.txt at the top of a review drive (hardening 2026-12-11): a printable form, in no
    list, so its bytes are not protected. What it states is checked instead: the export it names must be on the drive,
    and the SHA-256 of SHA256SUMS.txt written on it must be that file's SHA-256 now. A form that disagrees is a
    custody discrepancy (the list changed after the form was printed, or the form was changed)."""
    by_id = {}
    for m in exports:
        doc = None
        try:
            doc = json.loads((m / "Export_Manifest.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        eid = doc.get("export_id") if isinstance(doc, dict) else None
        if isinstance(eid, str) and (m / "SHA256SUMS.txt").is_file():
            by_id[eid] = m
    for f in sorted(root.glob("Chain_of_Custody_*.txt")):
        rel = f.relative_to(root).as_posix()
        try:
            lines = [ln.strip() for ln in f.read_text("utf-8", errors="replace").splitlines()]
        except OSError as exc:
            rep.problem("custody_form_unreadable", "%s cannot be read: %s" % (rel, exc), path=rel)
            continue
        eid = stated = None
        for i, ln in enumerate(lines):
            if ln.startswith("Export ID:") and eid is None:
                eid = ln.split(":", 1)[1].strip() or (lines[i + 1] if i + 1 < len(lines) else None)
            if ln.startswith("SHA-256 of SHA256SUMS.txt") and stated is None:
                for nxt in lines[i + 1:i + 4]:
                    if re.fullmatch(r"[0-9a-f]{64}", nxt):
                        stated = nxt
                        break
        m = by_id.get(eid or "")
        if m is None or stated is None:
            rep.problem("custody_form_unmatched", "%s names export %s, which is not on this drive, or states no SHA-256 "
                        "of SHA256SUMS.txt." % (rel, eid or "(none)"), path=rel)
            continue
        actual = sha256_file(m / "SHA256SUMS.txt")[0]
        if actual != stated:
            rep.problem("custody_form_mismatch", "%s states that %s/SHA256SUMS.txt has SHA-256 %s, but it now has %s: the "
                        "list was changed after the form was made, or the form was changed."
                        % (rel, m.relative_to(root).as_posix(), stated, actual), path=rel)
            continue
        listing.outside[rel] = ("the chain-of-custody form of export %s (in no list; the SHA-256 of SHA256SUMS.txt "
                                "written on it matches)" % eid)


def check_drive(root, rep):
    root = Path(root)
    if not root.is_dir():
        rep.unchecked("not_found", "%s is not a folder." % root)
        return
    listing, heads = Listing(), []
    exports = sorted(p for p in (root / "Manifests").glob("*") if p.is_dir()) if (root / "Manifests").is_dir() else []
    cameras = sorted(p for p in root.glob("Sentinel/*/INDEX") if p.is_dir())
    for m in exports:
        check_review_export(root, m, listing, heads, rep)
    for c in cameras:
        check_archive_camera(root, c, listing, heads, rep)
    kinds = []
    if exports:
        kinds.append("review drive, %d export(s)" % len(exports))
    if cameras:
        kinds.append("archive drive, camera folder(s) %s" % ", ".join(c.parent.name for c in cameras))
    rep.facts.append(("Found", "; ".join(kinds) or "nothing Sentinel wrote"))
    if not exports and not cameras:
        rep.unchecked("nothing_found", "No review-export manifest (Manifests\\...) and no archive index "
                      "(Sentinel\\<camera>\\INDEX) was found in %s. Give the top folder of the drive or of "
                      "its copy." % root)
        return
    _custody_forms(root, exports, listing, rep)
    # Files Sentinel writes on purpose outside the lists (not evidence; their contents are not checked).
    for name, why in (("SENTINEL_DRIVE.json", "the drive's identity file"),
                      ("START HERE.txt", "the archive drive's note for people"),
                      ("Sentinel/README_ARCHIVE.txt", "the archive drive's description")):
        listing.outside[name] = why
    # 1. every listed file: present, and its SHA-256 (and size) as listed
    checked = bytes_checked = 0
    hashed = {}
    for rel in sorted(listing.claims):
        claims = listing.claims[rel]
        p = root / rel
        optional = all(src.endswith("(only if still present)") for _, _, src in claims)
        if not p.is_file():
            if optional:
                rep.notes.append("%s is not on the drive. %s lists it; the index written after it no longer does "
                                 "(the recorder found it missing or damaged)." % (rel, claims[0][2].split(" (")[0]))
            else:
                where = ", ".join(sorted({c[2] for c in claims}))
                rep.problem("file_missing", "%s is missing (listed in %s)." % (rel, where), path=rel)
            continue
        try:
            sha, size = sha256_file(p)
        except OSError as exc:
            rep.unchecked("file_unreadable", "%s could not be read (%s)." % (rel, exc), path=rel)
            continue
        checked += 1
        bytes_checked += size
        hashed[rel] = sha
        if optional:
            if sha != claims[0][0]:
                rep.notes.append("%s differs from its line in %s; the index written after that line no longer lists "
                                 "it (the recorder found it missing or damaged)." % (rel, claims[0][2].split(" (")[0]))
            continue
        for want_sha, want_size, src in claims:
            if src.endswith("(only if still present)"):
                continue
            if sha != want_sha:
                rep.problem("file_altered", "%s has SHA-256 %s, but %s lists %s." % (rel, sha, src.split(" (")[0],
                                                                                   want_sha), path=rel)
                break
            if want_size is not None and size != want_size:
                rep.problem("file_altered", "%s has %d bytes, but %s lists %d." % (rel, size, src, want_size), path=rel)
                break
        if sys.stderr.isatty() and checked % 25 == 0:
            print("  %d of %d listed files checked..." % (checked, len(listing.claims)), file=sys.stderr)
    # 2. every file on the drive: listed, or one Sentinel (or the operating system) puts there on purpose
    known = {_key(r) for r in listing.claims}
    outside = {_key(r): why for r, why in listing.outside.items()}
    unlisted = 0
    for rel in _walk(root, rep):
        k = _key(rel)
        name = rel.rsplit("/", 1)[-1]
        if k in known:
            continue
        if k in outside:
            continue
        if name.lower() in OS_FILES or name.startswith("._"):
            rep.notes.append("%s was left by a file browser (not evidence)." % rel)
        elif name.endswith(PARTIAL):
            rep.notes.append("%s is a copy Sentinel had not finished; it is not evidence and is not listed." % rel)
        elif SET_ASIDE in name and rel.startswith("Sentinel/"):
            rep.notes.append("%s was set aside by Sentinel because it failed the read-back check; not a copy." % rel)
        elif rel.startswith("1 - Watch the recordings/"):
            continue        # archive: playlists and date-and-time captions for people; they only point at the files
        else:
            unlisted += 1
            rep.problem("file_unlisted", "%s is on the drive but in no list." % rel, path=rel)
    rep.facts.append(("Files checked against the lists", "%d (%.1f MB)" % (checked, bytes_checked / 1e6)))
    rep.extra["heads"] = heads
    rep.extra["lists"] = [{"path": p, "sha256": s} for p, s in listing.lists]
    rep.extra["files"] = hashed                # every listed file found: its SHA-256 as read now
    rep.extra["files_checked"] = checked
    rep.extra["bytes_checked"] = bytes_checked
    rep.extra["files_unlisted"] = unlisted
    if heads:
        rep.notes.append("Recording-log heads saved on this drive: %d (listed below). Check the recording log against "
                         "them with: sentinel_verify.py ledger <sentinel.db> --anchors-from %s" % (len(heads), root))


def _key(rel):
    return rel.lower() if os.name == "nt" else rel


def _walk(root, rep):
    """Relative '/' paths of every file under root, without the operating system's own top folders."""
    def failed(exc):
        rep.unchecked("folder_unreadable", "A folder could not be listed: %s" % exc)
    for here, dirs, files in os.walk(root, onerror=failed):
        if Path(here) == root:
            dirs[:] = [d for d in dirs if d.lower() not in OS_TOP_ENTRIES]
        dirs.sort()
        for f in sorted(files):
            yield (Path(here) / f).relative_to(root).as_posix()


def render_drive(rep):
    text = rep.to_text("SENTINEL DRIVE CHECK (independent verifier sentinel_verify.py, version %s)" % TOOL_VERSION, {
        EXIT_CONSISTENT: "every listed file is present with its listed SHA-256, the lists agree with each other, "
                         "and nothing else is on the drive except the files Sentinel adds outside its lists.",
        EXIT_ALTERED: "at least one file is missing, changed or not listed, or the lists disagree (see Problems).",
        EXIT_NOT_CHECKED: "no difference was found, but part of the drive could not be checked (see Not checked)."})
    heads = rep.extra.get("heads") or []
    if heads:
        text += "\n\nRecording-log heads saved on this drive (%d):" % len(heads)
        for h in heads:
            text += "\n  entry %s  %s  (entry written %s; %s%s)" % (
                h["seq"], h["hash"], h.get("entry_utc") or "?", h["source"],
                "; log " + h["chain"][:16] + "..." if h.get("chain") else "")
    lists = rep.extra.get("lists") or []
    if lists:
        text += ("\n\nThe lists themselves (no list on the drive covers them; compare these with the values Sentinel "
                 "recorded in its log, e.g. the export_complete event's manifest_sha256 and sums_sha256):")
        text += "".join("\n  %s  %s" % (x["sha256"], x["path"]) for x in lists)
    return text


# =====================================================================================================
# Command "frames": the per-picture SHA-256 list of a video
# =====================================================================================================
# Sentinel's list (".framehash.txt") is the output of FFmpeg's framehash muxer: every decoded picture
# of the first video stream, in decoder order, as SHA-256 of its raw pixels (src/sentinel/media/
# videohash.py). FFprobe cannot hash decoded pictures, so this uses FFmpeg with the same options.
# The comparison uses only the hash column: the other columns (stream, time stamps, size) and the
# header lines depend on the container and the FFmpeg version, the pictures do not.
FRAMEHASH_ARGS = ["-hide_banner", "-nostdin", "-v", "error", "-i", None, "-map", "0:v:0", "-an", "-sn", "-dn",
                  "-fps_mode", "passthrough", "-f", "framehash", "-hash", "sha256", "-"]


def parse_framehash(text):
    """The SHA-256 of each picture, in order, from framehash text."""
    out = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 6:
            h = parts[5]
            out.append(h[len("SHA256="):] if h.startswith("SHA256=") else h)
    return out


def content_hash(frame_hashes):
    """Sentinel's 'content SHA-256': SHA-256 of the per-picture hashes joined by newlines."""
    return hashlib.sha256("\n".join(frame_hashes).encode("ascii")).hexdigest()


def check_frames(video, sidecars, ffmpeg, rep):
    expected = []
    for s in sidecars:
        try:
            got = parse_framehash(Path(s).read_bytes().decode("ascii", "replace"))
        except OSError as exc:
            rep.unchecked("file_unreadable", "%s could not be read (%s)." % (s, exc))
            return
        if not got:
            rep.problem("list_unreadable", "%s holds no per-picture SHA-256 lines." % s)
        expected += got
    if not Path(video).is_file():
        rep.problem("file_missing", "%s does not exist." % video)
        return
    exe = ffmpeg or shutil.which("ffmpeg")
    if not exe:
        rep.unchecked("no_ffmpeg", "FFmpeg was not found (not on PATH and no --ffmpeg given), so the pictures cannot "
                      "be decoded and checked here. Sentinel's program folder has one in its ffmpeg folder.")
        return
    try:
        ver = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, timeout=60)
        rep.facts.append(("FFmpeg", (ver.stdout.decode("utf-8", "replace").splitlines() or ["?"])[0]))
        argv = [exe] + [video if a is None else a for a in FRAMEHASH_ARGS]
        cp = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=24 * 3600)
    except (OSError, subprocess.SubprocessError) as exc:
        rep.unchecked("ffmpeg_failed", "FFmpeg could not be run (%s)." % exc)
        return
    if cp.returncode != 0:
        msg = (cp.stderr.decode("utf-8", "replace").strip().splitlines() or ["exit %d" % cp.returncode])[-1]
        rep.unchecked("ffmpeg_failed", "FFmpeg could not decode %s: %s" % (video, msg))
        return
    got = parse_framehash(cp.stdout.decode("ascii", "replace"))
    if not got:
        rep.unchecked("no_pictures", "FFmpeg decoded no pictures from %s." % video)
        return
    said = cp.stderr.decode("utf-8", "replace").strip()
    if said:
        rep.notes.append("FFmpeg reported while decoding: " + " | ".join(said.splitlines()[:5]))
    diff = [i for i, (a, b) in enumerate(zip(got, expected)) if a != b]
    diff += list(range(min(len(got), len(expected)), max(len(got), len(expected))))
    rep.facts += [("Pictures decoded", str(len(got))), ("Pictures in the list(s)", str(len(expected))),
                  ("Content SHA-256 of the video", content_hash(got)),
                  ("Content SHA-256 of the list(s)", content_hash(expected) if expected else "-")]
    rep.extra.update(pictures=len(got), listed=len(expected), differing=diff[:1000], differing_total=len(diff),
                     content_sha256_video=content_hash(got),
                     content_sha256_lists=content_hash(expected) if expected else None)
    if diff:
        rep.problem("pictures_differ", "%d picture(s) differ from the list; the first at picture %d (counted from 0)%s."
                    % (len(diff), diff[0], "" if len(got) == len(expected) else
                       "; the video has %d pictures and the list(s) %d" % (len(got), len(expected))))
    rep.notes.append("Decoding is bit-exact for undamaged H.264/H.265 streams. Damaged pictures (for example at the "
                     "end of an interrupted recording) can decode differently in another FFmpeg version; Sentinel "
                     "lists those it could not compare as unverifiable_damaged_frames in the export manifest.")


def render_frames(rep):
    return rep.to_text("SENTINEL PICTURE CHECK (independent verifier sentinel_verify.py, version %s)" % TOOL_VERSION, {
        EXIT_CONSISTENT: "every decoded picture has the SHA-256 the list gives for it, in the same order and number.",
        EXIT_ALTERED: "the pictures and the list differ (see Problems).",
        EXIT_NOT_CHECKED: "the pictures could not be checked (see Not checked)."})


# =====================================================================================================
# Command "ledger": the recording log's hash chain (chain formats 1 and 2)
# =====================================================================================================
# Specification: docs/12_LEDGER_CHAIN_SPEC.md (chain formats 1 and 2), which is normative. Comments below cite
# its sections ("12 s9.2 step 8.2" = section 9.2, step 8, rule 2). In short: table ledger_chain(seq, kind,
# ref_table, ref_key, record, prev_hash, entry_hash);
#   entry_hash(n) = SHA-256( prev_hash(n) as 64 ASCII hex characters  ||  record(n) as UTF-8 )
#   prev_hash(0) = 64 zeros, prev_hash(n) = entry_hash(n-1)
#   record(n) = canonical JSON (RFC 8785) of {"v":..,"seq":n,"utc":..,"kind":..,"table":..,"key":..,"data":..}
# and every protected row must equal "data" of the latest entry naming it.
# (Fix F-LOG-1, 2026-12-12: the rules of 12 s7 and s9.2 step 8 were re-implemented from docs/12's text, not
# from Sentinel's code; tests/unit/test_verifier_spec_conformance.py compares these tables with docs/12.)
# Chain format 2 (docs/12 3.1): "v" says each entry's format. An entry about a row of a format-2 table (only
# audio_files: the camera's own sound files) must say 2; every other entry must say 1 and is read exactly as in
# format 1. Any other "v" is not a record Sentinel writes.

def jcs_string(s):
    """RFC 8785 string: escape '"', '\\' and U+0000..U+001F (\\b \\f \\n \\r \\t, else \\u00xx), all else
    literal. json.dumps(ensure_ascii=False) does exactly this; a lone surrogate (not encodable as
    UTF-8) is written as \\udxxx, as JavaScript's JSON.stringify does."""
    out = json.dumps(s, ensure_ascii=False)
    return re.sub("[\ud800-\udfff]", lambda m: "\\u%04x" % ord(m.group()), out)


def jcs_number(x):
    """ECMAScript Number-to-String, as RFC 8785 requires: shortest digits that read back as the same
    double (Python's repr gives those), then placed by the ECMAScript rules."""
    if x != x:
        return '"NaN"'                      # not reachable from Sentinel's writes (documented deviation)
    if x in (float("inf"), float("-inf")):
        return '"Infinity"' if x > 0 else '"-Infinity"'
    if x == 0:
        return "0"                          # also -0
    sign = "-" if x < 0 else ""
    mant, _, exp = repr(abs(x)).partition("e")
    whole, _, frac = mant.partition(".")
    digits = whole + frac
    lead = len(digits) - len(digits.lstrip("0"))
    point = len(whole) + int(exp or 0) - lead            # value = 0.<digits> x 10^point
    digits = digits.strip("0")
    k = len(digits)
    if k <= point <= 21:
        s = digits + "0" * (point - k)
    elif 0 < point <= 21:
        s = digits[:point] + "." + digits[point:]
    elif -6 < point <= 0:
        s = "0." + "0" * (-point) + digits
    else:
        e = point - 1
        s = digits[0] + ("." + digits[1:] if k > 1 else "") + "e" + ("+" if e >= 0 else "-") + str(abs(e))
    return sign + s


def canonical(v):
    """RFC 8785 canonical JSON of a value made of dict, list, str, int, float, bool, None (and the
    SQLite BLOB, written as the string x'<hex>', a documented Sentinel deviation)."""
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)                       # exact digits, also beyond 2^53 (documented deviation)
    if isinstance(v, float):
        return jcs_number(v)
    if isinstance(v, str):
        return jcs_string(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return jcs_string("x'" + bytes(v).hex() + "'")
    if isinstance(v, dict):
        keys = sorted(v, key=lambda k: k.encode("utf-16-be"))        # by UTF-16 code units
        return "{" + ",".join(jcs_string(k) + ":" + canonical(v[k]) for k in keys) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(canonical(x) for x in v) + "]"
    raise TypeError("not a JSON value: %s" % type(v).__name__)


# Tables whose rows the chain protects: primary key and covered columns (chain format 1). The list is
# part of the format; a column that is not listed is bookkeeping and may change freely.
RUN_FIELDS = ("run_id", "camera_id", "directory", "launched_utc", "launch_mono", "anchor_utc", "anchor_method",
              "timeline_break_stream_s", "timeline_shift_s", "display_timezone", "ended_utc", "end_reason",
              "exit_code", "end_detail", "clock_anomaly", "app_version", "ffmpeg_version", "host", "command_redacted",
              "time_method", "time_correction_s", "camera_drift_ppm", "host_clock_drift_ppm", "drift_measured_over_s",
              "time_correction_limited_count")
SEGMENT_FIELDS = ("segment_id", "camera_id", "run_id", "seq", "rel_path", "state", "stream_start_s", "stream_end_s",
                  "start_utc", "end_utc", "time_source", "observed_first_utc", "observed_closed_utc", "duration_s",
                  "size_bytes", "sha256", "content_sha256", "content_hash_method", "decoded_frame_count",
                  "framehash_rel_path", "framehash_sha256", "pix_fmt", "video_codec", "width", "height", "packet_count",
                  "keyframe_count", "max_pts_gap_s", "interrupted", "clock_anomaly", "warnings", "validation_detail",
                  "sealed_utc", "audit_status", "created_utc", "time_correction_start_s", "time_correction_end_s",
                  "time_correction_stream_s", "time_correction_limited", "time_correction_detail", "local_deleted_utc")
COVERED = {
    "recording_runs": ("run_id", RUN_FIELDS),
    "segments": ("segment_id", SEGMENT_FIELDS),
    "recording_gaps": ("gap_id", ("gap_id", "camera_id", "kind", "start_utc", "end_utc", "duration_s", "reason",
                                  "prev_segment_id", "next_segment_id", "ended_run_id", "start_basis", "attempts",
                                  "clock_anomaly", "detail", "opened_utc", "closed_utc")),
    "events": ("event_id", ("event_id", "ts_utc", "severity", "category", "code", "message", "detail")),
    "clock_observations": ("obs_id", (
        "obs_id", "observed_utc", "mono_s", "reason", "platform", "sync_tool", "synchronized", "sync_source",
        "last_sync_utc", "os_offset_s", "os_detail", "wall_minus_mono_s", "host_clock_drift_s",
        "host_clock_drift_ppm", "clock_steps_total_s", "run_id", "stream_time_s", "camera_drift_ppm",
        "time_correction_s", "ref_server", "ref_offset_s", "ref_delay_s", "ref_detail")),
    "archive_copies": ("copy_id", ("copy_id", "segment_id", "drive_id", "kind", "path", "sha256", "size_bytes",
                                   "verify_method", "already_present", "verified_utc", "state", "lost_utc",
                                   "lost_reason")),
    "archive_problems": ("problem_id", ("problem_id", "drive_id", "kind", "segment_id", "path", "detail",
                                        "created_utc", "acknowledged_utc", "acknowledged_by")),
    "archive_drive_sessions": ("session_id", ("session_id", "drive_id", "seen_utc", "gone_utc", "gone_how")),
    "retention_deletions": ("deletion_id", ("deletion_id", "segment_id", "state", "rel_path", "sha256", "size_bytes",
                                            "framehash_rel_path", "archive_copies", "reason", "free_before",
                                            "free_after", "decided_utc", "deleted_utc")),
    # chain format 2 (docs/12 3.1): a native sound file of the camera, beside its video file
    "audio_files": ("audio_id", ("audio_id", "camera_id", "run_id", "seq", "rel_path", "segment_id", "state", "codec",
                                 "sample_rate", "channels", "stream_start_s", "stream_end_s", "start_utc", "end_utc",
                                 "time_source", "duration_s", "block_count", "payload_bytes", "payload_sha256",
                                 "size_bytes", "sha256", "interrupted", "warnings", "validation_detail", "sealed_utc",
                                 "created_utc", "local_deleted_utc")),
}
FORMAT_2 = {"audio_files"}                       # tables whose entries are written in chain format 2
LATER_TABLES = {"clock_observations", "archive_copies", "archive_problems", "archive_drive_sessions",
                "retention_deletions", "audio_files"}   # absent from ledgers made before these features (12 s5.1, s9.6)
SEALED = {"FINALIZED", "INTERRUPTED", "CORRUPT"}   # 12 s5.1 spec:sealed-states
RUN_END_FIELDS = ("last_stream_time_s",)           # 12 s5.1 spec:run-end-columns: covered once ended_utc is set
ANY_TABLE = "any covered table"
# 12 s6.1 spec:kinds: kind -> the tables an entry of that kind may name. None: the kind describes the log
# itself (Table "—"), so its table and key are null.
KIND_TABLES = {
    "genesis": None,
    "adopted": ANY_TABLE,
    "run_started": ("recording_runs",), "run_updated": ("recording_runs",), "run_ended": ("recording_runs",),
    "segment_sealed": ("segments",), "segment_updated": ("segments",),
    "gap_opened": ("recording_gaps",), "gap_recorded": ("recording_gaps",), "gap_updated": ("recording_gaps",),
    "gap_closed": ("recording_gaps",),
    "event": ("events",),
    "clock_observation": ("clock_observations",),
    "archive_copy_recorded": ("archive_copies",), "archive_copy_updated": ("archive_copies",),
    "archive_problem_recorded": ("archive_problems",), "archive_problem_updated": ("archive_problems",),
    "drive_session_opened": ("archive_drive_sessions",), "drive_session_closed": ("archive_drive_sessions",),
    "retention_decided": ("retention_deletions",), "retention_updated": ("retention_deletions",),
    "audio_sealed": ("audio_files",), "audio_updated": ("audio_files",),      # format 2 (12 s3.1)
    "chain_repair": ANY_TABLE,
    "discrepancy": None,
    "protection_gap": None,
}
LOG_KINDS = {k for k, t in KIND_TABLES.items() if t is None}     # genesis, discrepancy, protection_gap
NOUN = {"recording_runs": "recording run", "segments": "recording segment", "recording_gaps": "recording gap",
        "events": "log event", "clock_observations": "clock observation", "archive_copies": "archive copy record",
        "archive_problems": "archive problem record", "archive_drive_sessions": "archive drive presence record",
        "retention_deletions": "local removal record", "audio_files": "native sound file"}


def protected_values(table, row):
    """The covered values of a database row as the chain records them, or None while the row is
    not protected yet (a segment still being written). A run's last_stream_time_s is covered only
    once the run has ended (it is updated every few seconds while recording)."""
    if table in ("segments", "audio_files") and row["state"] not in SEALED:
        return None
    d = {c: row[c] for c in COVERED[table][1]}
    if table == "recording_runs" and row["ended_utc"] is not None:
        for c in RUN_END_FIELDS:
            d[c] = row[c]
    return d


def data_problem(table, data):
    """12 s9.2 step 8.10: why ``data`` is not exactly a snapshot of ``table`` (12 s5.2), or None. Its members
    must be exactly the covered columns (for a run, with the run-end columns exactly when ended_utc is not
    null), and a segment's state must be a sealed state."""
    want = set(COVERED[table][1])
    if table == "recording_runs" and data.get("ended_utc") is not None:
        want |= set(RUN_END_FIELDS)
    if set(data) != want:
        extra, missing = sorted(set(data) - want), sorted(want - set(data))
        return "; ".join(x for x in ("members that are not covered columns: " + ", ".join(extra) if extra else "",
                                     "covered columns missing: " + ", ".join(missing) if missing else "") if x)
    state = data.get("state")
    if table in ("segments", "audio_files") and not (isinstance(state, str) and state in SEALED):
        return "a %s that is not in a sealed state (state %s)" % (
            "segment" if table == "segments" else "native sound file", _short(state))
    return None


# --- 12 s7: the changes the recorder makes between two entries of one row ------------------------------------
# Between two consecutive entries for the same row, only these changes are ones the recorder makes. A
# well-formed entry APPENDED by someone else that changes what the recorder treats as final is caught here.
# The rows of 12 s7's table spec:transitions, in its order: (table, rule, columns, values). "values" holds
# the listed note names, the placeholder reason, or the allowed (from, to) pairs.
TRANSITIONS = (
    ("events", "insert-only", (), ()),
    ("clock_observations", "insert-only", (), ()),
    ("any", "raise-only", ("clock_anomaly",), ()),
    ("segments", "free", ("audit_status",), ()),
    ("segments", "write-once", ("sha256", "size_bytes", "rel_path", "start_utc", "end_utc", "duration_s",
                                "content_sha256", "content_hash_method", "decoded_frame_count", "framehash_rel_path",
                                "framehash_sha256", "time_correction_start_s", "time_correction_end_s",
                                "time_correction_stream_s"), ()),
    ("segments", "set-once", ("local_deleted_utc",), ()),
    ("recording_runs", "while-running", ("ended_utc", "end_reason", "exit_code", "end_detail", "last_stream_time_s",
                                         "time_correction_s", "camera_drift_ppm", "host_clock_drift_ppm",
                                         "drift_measured_over_s", "time_correction_limited_count"), ()),
    ("recording_runs", "write-once-while-running", ("anchor_utc", "anchor_method", "timeline_break_stream_s",
                                                    "timeline_shift_s", "time_method"), ()),
    ("recording_gaps", "while-open", ("ended_run_id", "end_utc", "duration_s", "next_segment_id", "closed_utc"), ()),
    ("recording_gaps", "count-up-while-open", ("attempts",), ()),
    ("recording_gaps", "notes-while-open", ("detail",), ("ended_by", "planned_period_ended_by")),
    ("recording_gaps", "placeholder-reason-while-open", ("reason",), ("resuming",)),
    ("archive_copies", "set-once", ("lost_utc", "lost_reason"), ()),
    ("archive_copies", "transition", ("state",), (("VERIFIED", "LOST"), ("VERIFIED", "TRANSFERRED"))),
    ("archive_problems", "set-once", ("acknowledged_utc", "acknowledged_by"), ()),
    ("archive_drive_sessions", "set-once", ("gone_utc", "gone_how"), ()),
    ("retention_deletions", "set-once", ("deleted_utc", "free_after"), ()),
    ("retention_deletions", "transition", ("state",), (("DELETING", "DONE"),)),
    ("audio_files", "set-once", ("local_deleted_utc",), ()),
)
NOTE_MAX_CHARS = 64          # 12 s7 notes-while-open: "at most 64 characters each"
INSERT_ONLY = {t for t, rule, _c, _v in TRANSITIONS if rule == "insert-only"}
# Views of the two docs/12 tables above, under the names the 0.3.33 validation's independence check
# (validation/tests/integrity/ind_checks.py, IND-02) reads. Nothing below uses them.
TABLE_KINDS = {t: {k for k, ts in KIND_TABLES.items() if ts == ANY_TABLE or (ts is not None and t in ts)}
               for t in COVERED}                                                      # 12 s9.2 step 8.2
ROW_KINDS = set(KIND_TABLES) - LOG_KINDS
SEG_WRITE_ONCE = {c for t, r, cols, _v in TRANSITIONS if (t, r) == ("segments", "write-once") for c in cols}
SET_ONCE = {t: ({c for t2, r, cols, _v in TRANSITIONS if t2 == t and r == "set-once" for c in cols},
                {cols[0]: set(v) for t2, r, cols, v in TRANSITIONS if t2 == t and r == "transition"})
            for t in ("archive_copies", "archive_problems", "archive_drive_sessions", "retention_deletions",
                      "audio_files")}


def _is_number(x, n):
    """x is the JSON number n. 12 s7: JSON true and false are not numbers."""
    return type(x) in (int, float) and x == n


def _is_integer(x):
    return type(x) is int        # a bool is not an integer (12 s7 count-up-while-open, s9.2 step 2)


def json_object_text(text):
    """12 s7 notes-while-open and s9.4 links: TEXT holding a JSON object; null or empty text is {}. None if it
    is not one (not text, not JSON, or JSON that is not an object)."""
    if text is None or text == "":
        return {}
    if not isinstance(text, str):
        return None
    try:
        v = parse_json(text)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def _notes_added(a, b, names):
    """12 s7 notes-while-open: the later object has every member of the earlier one with an equal value
    (canonical JSON; a removed member is a change), and adds at least one member; each added member is a
    listed note name whose value is a string of at most 64 characters (code points)."""
    old, new = json_object_text(a), json_object_text(b)
    if old is None or new is None:
        return False
    added = set(new) - set(old)
    return (bool(added) and all(k in new and canonical(new[k]) == canonical(old[k]) for k in old)
            and all(k in names and isinstance(new[k], str) and len(new[k]) <= NOTE_MAX_CHARS for k in added))


def _rule_allows(rule, values, a, b, prev):
    """One rule of 12 s7, as its text words it. ``prev`` is the earlier snapshot."""
    if rule == "raise-only":
        return (a is None or _is_number(a, 0)) and _is_number(b, 1)
    if rule == "free":
        return True
    if rule in ("write-once", "set-once"):
        return a is None
    if rule == "while-running":
        return prev.get("ended_utc") is None
    if rule == "write-once-while-running":
        return prev.get("ended_utc") is None and a is None
    if prev.get("closed_utc") is not None:            # the four gap rules: only while the gap was open
        return False
    if rule == "while-open":
        return True
    if rule == "count-up-while-open":
        return _is_integer(a) and _is_integer(b) and b >= a
    if rule == "notes-while-open":
        return _notes_added(a, b, values)
    if rule == "placeholder-reason-while-open":
        return isinstance(a, str) and a == values[0] and isinstance(b, str) and b != ""
    if rule == "transition":
        return isinstance(a, str) and isinstance(b, str) and (a, b) in values
    return False


def not_a_recorder_change(table, prev, cur):
    """12 s7: why prev -> cur (two consecutive entries of one row) is not a change the recorder makes;
    an empty list if it is one."""
    if table in INSERT_ONLY:            # a second entry is a finding even when its data is identical
        return ["these are never changed once written (an entry was added for one already written)"]
    why = []
    for f in sorted(set(prev) | set(cur)):
        a, b = prev.get(f), cur.get(f)          # a missing member counts as null
        if canonical(a) == canonical(b):
            continue
        if any(_rule_allows(rule, values, a, b, prev) for t, rule, cols, values in TRANSITIONS
               if f in cols and (t == table or (t == "any" and f in COVERED[table][1]))):
            continue
        why.append("%s changed from %s to %s" % (f, _short(a), _short(b)))
    return why


def _label(table, key, data):
    """How a record is named in messages: a segment by its file, an event by its code."""
    if table in ("segments", "audio_files") and isinstance(data, dict) and data.get("rel_path"):
        return str(data["rel_path"])
    if table == "events" and isinstance(data, dict) and data.get("code"):
        return "#%s (%s)" % (key, data["code"])
    return "#%s" % key


def _short(v):
    s = "empty" if v is None else str(v)
    return "'" + (s if len(s) <= 70 else s[:67] + "...") + "'"


def parse_expect_head(text):
    m = re.match(r"(\d+):([0-9a-fA-F]{64})\Z", text.strip())
    if m is None:
        raise ValueError("--expect-head needs SEQ:HASH (a number, a colon, 64 hex digits), not %r" % text)
    return {"seq": int(m.group(1)), "hash": m.group(2).lower(), "source": "given with --expect-head",
            "drive": None, "chain": None, "camera": None, "saved_utc": None}


def open_read_only(db, rep):
    """Open the SQLite file read-only (it is never written). A database copied together with its
    -wal file is read with it. On a write-protected copy without a -wal file SQLite may refuse
    mode=ro (it wants to create the -shm file); the file is then opened as unchangeable
    (immutable=1), which is safe only because there is no -wal file to miss."""
    uri = Path(db).resolve().as_uri()
    try:
        c = sqlite3.connect(uri + "?mode=ro", uri=True, isolation_level=None)
        c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.OperationalError:
        if Path(str(db) + "-wal").exists():
            raise
        c = sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True, isolation_level=None)
        c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        rep.notes.append("The database was opened as unchangeable (immutable=1): read-only access was refused, and "
                         "there is no -wal file beside it.")
    c.row_factory = sqlite3.Row
    return c


class LedgerCheck:
    """Recomputes the chain and compares it with the rows and with saved heads. Positions are log
    entry numbers (seq): the first position at which the log can no longer be confirmed is what
    Sentinel reports first, too."""

    def __init__(self, conn, rep, heads, drives, camera):
        self.c, self.rep, self.heads, self.drives, self.camera = conn, rep, heads, drives, camera
        self.genesis = None             # (entry_hash, utc) of entry 0: the log's identity
        self.links = []                 # earlier logs this log says it replaced (recording_log_started)
        self.disc = {}                  # (table, key) -> positions of 'discrepancy' entries
        self.compared = {d: 0 for d in drives}
        self.held_back = []             # drive heads of no log named, that did not match: decided at the end
        self.set_aside = {}             # (drive, why) -> count of drive heads of another log, not compared
        self.protection_gaps = []
        self.rows_checked = 0
        self.stopped = False            # pass 1 stopped at a broken entry (12 s9.2)

    def find(self, pos, code, msg):
        self.rep.problem(code, msg, position=pos)

    # ---- which saved heads count (Sentinel's rules for drives that may hold heads of another log) --------
    def other_log(self, h):
        return h["drive"] is not None and h["chain"] is not None and self.genesis is not None \
            and h["chain"] != self.genesis[0]

    def other_camera(self, h):
        return bool(self.camera and h.get("camera") and h["camera"] != self.camera)

    def linked(self, h):
        """h belongs to an earlier log that this log records replacing ("Start a new recording log")."""
        for link in self.links:
            if h["chain"] is not None and link["chain"] is not None:
                if h["chain"] == link["chain"]:
                    return True
                continue
            saved, when = spec_utc(h.get("saved_utc")), spec_utc(link["utc"])
            if link["seq"] is not None and h["seq"] <= link["seq"] and saved and when and saved <= when:
                return True
        return False

    def counted(self, h):
        self.rep.extra["heads_compared"] = self.rep.extra.get("heads_compared", 0) + 1
        if h["drive"] is not None:
            self.compared[h["drive"]] = self.compared.get(h["drive"], 0) + 1

    def head_differs(self, h, pos, code, msg):
        if h["drive"] is not None and h["chain"] is None:          # an older drive head naming no log
            if self.other_camera(h):
                self.set_aside[(h["drive"], "camera")] = self.set_aside.get((h["drive"], "camera"), 0) + 1
            else:
                self.held_back.append((h, pos, code, msg))
            return
        self.counted(h)
        self.find(pos, code, msg)

    # ---- pass 1: the chain itself -------------------------------------------------------------------
    def chain_pass(self):
        """Returns the number of entries confirmed in an unbroken run from entry 0."""
        by_seq = {}
        for h in self.heads:
            by_seq.setdefault(h["seq"], []).append(h)
        prev, expected, prev_kind, head = "0" * 64, 0, None, None
        # 12 s9.2 step 0: an entry numbered below 0 is outside the chain (the recorder numbers from 0) and is
        # illegal_entry, with no position. It would otherwise count as a row's entry in passes 2 and 3.
        for (seq,) in self.c.execute("SELECT seq FROM ledger_chain WHERE seq < 0 ORDER BY seq"):
            self.find(None, "illegal_entry", "Log entry %s is numbered below 0: it is outside the chain, and the "
                      "recorder never writes such an entry." % seq)
        for row in self.c.execute("SELECT seq, kind, ref_table, ref_key, record, prev_hash, entry_hash "
                                  "FROM ledger_chain WHERE seq >= 0 ORDER BY seq"):
            seq, record = row["seq"], row["record"]
            if seq != expected:
                self.find(expected, "entry_missing", "Log entry %d is missing (the next one present is %s)."
                          % (expected, seq))
                self.stopped = True
                break
            try:
                rec = parse_json(record) if isinstance(record, str) else None
                ok = (isinstance(rec, dict) and set(rec) == {"v", "seq", "utc", "kind", "table", "key", "data"}
                      and type(rec["v"]) is int and rec["v"] in (1, 2) and type(rec["seq"]) is int
                      and isinstance(rec["utc"], str) and isinstance(rec["kind"], str)
                      and (rec["table"] is None or isinstance(rec["table"], str))
                      and (rec["key"] is None or isinstance(rec["key"], str))
                      and (rec["data"] is None or isinstance(rec["data"], dict))
                      and canonical(rec) == record)
            except (TypeError, ValueError):
                ok = False
            if not ok:
                self.find(seq, "entry_unreadable", "Log entry %d is not in the canonical record format: it was "
                          "altered." % seq)
                self.stopped = True
                break
            if rec["seq"] != seq:
                self.find(seq, "entry_out_of_place", "Log entry %d holds the record written as entry %d."
                          % (seq, rec["seq"]))
                self.stopped = True
                break
            if row["prev_hash"] != prev:
                pos = max(seq - 1, 0)
                self.find(pos, "link_broken", "Entry %d does not link to entry %d as it is now: entry %d was altered "
                          "or replaced." % (seq, pos, pos))
                self.stopped = True
                break
            h = hashlib.sha256(prev.encode("ascii") + record.encode("utf-8")).hexdigest()
            if h != row["entry_hash"]:
                self.find(seq, "entry_altered", "Log entry %d does not match its own hash: it was altered." % seq)
                self.stopped = True
                break
            kind, table, key, data = rec["kind"], rec["table"], rec["key"], rec["data"]
            if seq == 0:
                self.genesis = (h, rec["utc"])
            if (row["kind"], row["ref_table"], row["ref_key"]) != (kind, table, key):
                self.find(seq, "entry_index_altered", "The look-up columns of log entry %d differ from its record."
                          % seq)
            if rec["v"] != (2 if table in FORMAT_2 else 1):
                self.find(seq, "illegal_entry", "Log entry %d says chain format %d, which Sentinel never writes for %s."
                          % (seq, rec["v"], "the table %s" % table if table else "an entry without a table"))
            try:
                self.kind_rules(seq, kind, table, key, data, prev_kind, rec["utc"])
            except (TypeError, ValueError, AttributeError, KeyError) as exc:
                self.find(seq, "illegal_entry", "Log entry %d holds values of a type the recorder never writes (%s)."
                          % (seq, type(exc).__name__))
            if kind == "event" and isinstance(data, dict) and data.get("code") == "recording_log_started":
                self.note_link(data, rec["utc"])
            for a in by_seq.get(seq, []):
                if self.other_log(a):
                    continue
                if a["hash"] != h:
                    self.head_differs(a, seq, "head_mismatch", "Log entry %d differs from the head saved %s: the "
                                      "log was rewritten." % (seq, a["source"]))
                else:
                    self.counted(a)
            prev, prev_kind, expected = h, kind, seq + 1
            head = {"seq": seq, "hash": h, "utc": rec["utc"]}
        else:
            if expected == 0:
                self.find(0, "chain_empty", "The recording log's chain is empty: its entries were removed.")
        self.rep.extra["entries"] = expected
        self.rep.extra["head"] = dict(head, chain=self.genesis[0] if self.genesis else None) if head else None
        return expected

    def kind_rules(self, seq, kind, table, key, data, prev_kind, utc):
        """12 s9.2 step 8: the first of these rules that applies. Each finding is illegal_entry unless said
        otherwise."""
        def illegal(why):
            self.find(seq, "illegal_entry", "Log entry %d (%s) %s: the recorder never writes such an entry."
                      % (seq, kind, why))
        tables = KIND_TABLES.get(kind)
        if kind not in KIND_TABLES:                                                         # 8.1
            illegal("is of a kind that does not exist")
        elif (tables is None) != (table is None) or (table is None) != (key is None):     # 8.1
            illegal("has a table %s and a key %s that do not fit its kind" % (_short(table), _short(key)))
        elif table is not None and (table not in COVERED or (tables != ANY_TABLE and table not in tables)):   # 8.2
            illegal("names the table %s, for which there are no entries of this kind" % _short(table))
        elif (kind == "genesis") != (seq == 0) or (kind == "adopted" and prev_kind not in ("genesis", "adopted")):
            illegal("is out of place: such entries are written only when the log is started")              # 8.3
        elif tables is None and not isinstance(data, dict):                                 # 8.4
            illegal("holds no details (its data is not an object)")
        elif kind == "genesis" and not self._counts(data.get("pre_existing_rows")):        # 8.5
            illegal("does not hold its row counts as an object of integers")
        elif kind == "genesis":                                                             # 8.6
            missing = data.get("previous_chain_missing")
            if missing is not None and missing is not False:
                self.find(seq, "chain_restarted", "When the recorder started at %s, the chain of an earlier log was "
                          "missing and a new one was begun; what happened before cannot be checked." % utc)
            pre = data.get("pre_existing_rows") or {}
            if any(v > 0 for v in pre.values()):
                self.rep.notes.append("%d records made before %s were adopted into the log then; changes made to them "
                                      "before that time cannot be detected." % (sum(pre.values()), utc))
        elif kind == "discrepancy":                                                         # 8.7
            self.find(seq, "discrepancy_recorded", "At %s the recorder itself found that the %s %s had been changed "
                      "outside it (recorded in log entry %d)." % (utc, NOUN.get(str(data.get("table")), "record"),
                                                                  data.get("key"), seq))
            self.disc.setdefault((str(data.get("table")), str(data.get("key"))), []).append(seq)
        elif kind == "protection_gap":                                                      # 8.8
            self.protection_gaps.append(seq)
            self.rep.unchecked("protection_gap", "Log entry %d: the entry for %s #%s could not be written at %s; it "
                               "was recorded again later. Changes in between are not covered by the chain."
                               % (seq, NOUN.get(str(data.get("table")), "a record"), data.get("key"),
                                  data.get("failed_utc")), position=seq)
        elif data is None:                                                                  # 8.9
            illegal("removes a record from protection (its data is null)")
        else:                                                                               # 8.10
            why = data_problem(table, data)
            if why is not None:
                illegal("does not hold exactly the covered values of the %s #%s: %s" % (NOUN[table], key, why))

    @staticmethod
    def _counts(pre):
        """12 s9.2 step 8.5: pre_existing_rows absent, null, or an object whose values are all integers."""
        return pre is None or (isinstance(pre, dict) and all(_is_integer(v) for v in pre.values()))

    def note_link(self, data, utc):
        """12 s9.4 Links: data.detail is TEXT holding a JSON object (anything else: no link)."""
        detail = json_object_text(data.get("detail"))
        if not detail:
            return
        earlier = detail.get("earlier_logs")
        for p in [detail.get("previous_log")] + (earlier if isinstance(earlier, list) else []):
            if isinstance(p, dict):
                chain = p.get("chain") if HEX64.match(str(p.get("chain"))) else None
                seq = p.get("chain_seq") if type(p.get("chain_seq")) is int else None
                if chain is not None or seq is not None:
                    self.links.append({"chain": chain, "seq": seq, "utc": utc})

    # ---- pass 2: saved heads past the end, and heads of other logs ---------------------------------------
    def heads_pass(self, entries):
        for h in self.heads:
            if h["seq"] >= entries and not self.other_log(h):
                self.head_differs(h, entries, "log_truncated", "The log ends at entry %d, but the head saved %s shows "
                                  "it had reached entry %d: entries were removed from the end."
                                  % (entries - 1, h["source"], h["seq"]))
        for h in self.heads:
            if self.other_log(h):
                why = ("camera" if self.other_camera(h) else "previous" if self.linked(h) else
                       "earlier" if self._saved_before_this_log(h) else "later")
                self.set_aside[(h["drive"], why)] = self.set_aside.get((h["drive"], why), 0) + 1
        for h, pos, code, msg in self.held_back:
            if self.linked(h):
                self.set_aside[(h["drive"], "previous")] = self.set_aside.get((h["drive"], "previous"), 0) + 1
            else:
                self.rep.unchecked(code, msg + " (This head was saved by an older Sentinel that did not record which "
                                   "log it belongs to: it may be another computer's, or the log was rewritten.)",
                                   position=pos)
        for (drive, why), n in sorted(self.set_aside.items()):
            if why in ("camera", "previous"):
                whose = "another camera's log" if why == "camera" else "an earlier log this log records replacing"
                self.rep.notes.append("%d head(s) on %s belong to %s; they were not compared." % (n, drive, whose))
            else:
                self.rep.unchecked("head_other_log", "%d head(s) on %s belong to a different recording log, saved %s "
                                   "this log was started, and this log does not record replacing it: another computer "
                                   "or installation used the drive, or this log was rebuilt from its first entry. "
                                   "They could not be compared." % (n, drive, {"earlier": "before"}.get(why, "after")))
        for d, n in sorted(self.compared.items()):
            if d in self.drives and n == 0:
                self.rep.unchecked("drive_not_compared", "Nothing on %s could be compared with this log: no saved head "
                                   "of this log was found there." % d)

    def _saved_before_this_log(self, h):
        saved = spec_utc(h.get("saved_utc"))
        started = spec_utc(self.genesis[1]) if self.genesis else None
        return bool(saved and started and saved < started)

    # ---- pass 3: every protected row against its entries -----------------------------------------------
    def rows_pass(self, entries):
        tables = {r[0] for r in self.c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        pending = set()
        if "ledger_chain_pending" in tables:
            pending = {(str(r[0]), str(r[1])) for r in self.c.execute(
                "SELECT ref_table, ref_key FROM ledger_chain_pending")}
        for table, (pk, _cols) in COVERED.items():
            # 12 s9.5: every key with entries is checked, also when its table no longer exists (that row cannot
            # be read: table_altered). Only a table with no entries may be absent from a log made by an older
            # version (12 s9.6).
            self.entries_of(table, pk, pending)
            if table not in tables:
                if table in LATER_TABLES:
                    self.rep.notes.append("This log has no %s table (made by an older version)." % table)
                else:
                    self.find(None, "table_missing", "The %s table is missing." % table)
                continue
            self.unlogged(table, pk, entries, pending)

    def entries_of(self, table, pk, pending):
        noun = NOUN[table]
        key, prev_seq, prev, last_seq, last = None, None, None, None, None
        rows = self.c.execute("SELECT seq, ref_key, record FROM ledger_chain WHERE ref_table=? AND ref_key IS NOT NULL "
                              "ORDER BY ref_key, seq", (table,))
        for seq, k, record in itertools.chain(rows, [(None, None, None)]):
            if k != key or seq is None:
                if key is not None and last is not None:
                    self.compare_row(table, pk, noun, key, last_seq, last, pending)
                key, prev_seq, prev, last_seq, last = k, None, None, None, None
                if seq is None:
                    break
            try:                                            # 12 s9.5 step 1 (pass 1 reports these entries)
                rec = parse_json(record) if isinstance(record, str) else None
            except ValueError:
                continue
            data = rec.get("data") if isinstance(rec, dict) else None
            if not isinstance(data, dict):
                continue
            if prev is not None and not any(prev_seq < d < seq for d in self.disc.get((table, str(k)), ())):
                try:
                    why = not_a_recorder_change(table, prev, data)
                except (TypeError, ValueError, AttributeError, KeyError) as exc:
                    why = ["it holds a value of a type the recorder never writes (%s)" % type(exc).__name__]
                if why:
                    self.find(seq, "illegal_change", "Log entry %d records a change the recorder never makes to the %s "
                              "%s: %s." % (seq, noun, _label(table, k, data), "; ".join(why)))
            prev_seq, prev, last_seq, last = seq, data, seq, data

    def compare_row(self, table, pk, noun, key, last_seq, last, pending):
        try:
            row = self.c.execute("SELECT * FROM %s WHERE %s=?" % (table, pk), (key,)).fetchone()
            now = protected_values(table, row) if row is not None else None
        except (sqlite3.Error, IndexError, KeyError) as exc:
            self.find(None, "table_altered", "The %s table cannot be read as recorded (%s)." % (table, exc))
            return
        if row is None:
            self.find(last_seq, "record_deleted", "The %s %s recorded in log entry %d was deleted from the database."
                      % (noun, _label(table, key, last), last_seq))
        elif now is None:
            self.find(last_seq, "record_unsealed", "The %s %s was sealed in log entry %d but is no longer marked "
                      "sealed." % (noun, _label(table, key, last), last_seq))
        elif canonical(now) != canonical(last):
            diff = "; ".join("%s is %s, log entry %d says %s" % (f, _short(now.get(f)), last_seq, _short(last.get(f)))
                             for f in sorted(set(now) | set(last)) if canonical(now.get(f)) != canonical(last.get(f)))
            try:
                legal = (table, str(key)) in pending and not not_a_recorder_change(table, last, now)
            except (TypeError, ValueError, AttributeError, KeyError):
                legal = False
            if legal:
                self.rep.unchecked("not_yet_protected", "The latest change to the %s %s could not be entered in the "
                                   "log (Sentinel marked it pending): %s." % (noun, _label(table, key, last), diff),
                                   position=last_seq)
            else:
                self.find(last_seq, "record_altered", "The %s %s was changed after log entry %d recorded it: %s."
                          % (noun, _label(table, key, last), last_seq, diff))

    def unlogged(self, table, pk, entries, pending):
        noun = NOUN[table]
        logged = {str(r[0]) for r in self.c.execute("SELECT DISTINCT ref_key FROM ledger_chain WHERE ref_table=?",
                                                    (table,))}
        for row in self.c.execute("SELECT * FROM %s ORDER BY rowid" % table):
            self.rows_checked += 1
            try:
                now = protected_values(table, row)
            except (IndexError, KeyError):
                self.find(None, "table_altered", "The %s table's columns were changed." % table)
                return
            key = str(row[pk])
            if now is None or key in logged:
                continue
            if (table, key) in pending:
                self.rep.unchecked("not_yet_protected", "The %s #%s could not be entered in the log yet (Sentinel "
                                   "marked it pending)." % (noun, key), position=entries)
            else:
                self.find(entries, "record_unlogged", "The %s %s is in the database but in no log entry: it was added "
                          "outside the recorder, or the end of the log was removed." % (noun, _label(table, key, now)))


def local_heads(db):
    """Heads Sentinel keeps beside its database: chain_heads.log and status.json."""
    heads, notes = [], []
    log = Path(db).parent / "chain_heads.log"
    if log.is_file():
        found, bad = read_head_log(log)
        heads += found
        notes += ["line %d of %s could not be read" % (i, log) for i in bad]
    st = Path(db).parent / "status.json"
    if st.is_file():
        try:
            doc = json.loads(st.read_text("utf-8"))
            h = (doc.get("integrity") or {}).get("ledger_chain") or {}
            if type(h.get("seq")) is int and isinstance(h.get("hash"), str):         # docs/12 s8.3
                heads.append({"seq": h["seq"], "hash": h["hash"], "source": "in %s" % st, "drive": None, "chain": None,
                              "camera": None, "saved_utc": doc.get("generated_utc")})
        except (OSError, ValueError, AttributeError):
            notes.append("%s could not be read" % st)
    return heads, notes


def check_ledger(db, rep, anchors_from=(), expect=(), camera=None, use_local=True):
    db = Path(db)
    if not db.is_file():
        rep.unchecked("not_found", "%s does not exist." % db)
        return
    heads = list(expect)
    drives = []
    for d in anchors_from:
        found, notes = heads_on_drive(d)
        heads += found
        drives.append(str(Path(d)))
        rep.notes += notes
        rep.facts.append(("Saved heads found on %s" % d, str(len(found))))
    if use_local:
        found, notes = local_heads(db)
        heads += found
        rep.notes += notes
    try:
        conn = open_read_only(db, rep)
    except sqlite3.Error as exc:
        rep.unchecked("not_readable", "%s cannot be opened read-only as an SQLite database (%s). If it was copied, "
                      "copy its -wal and -shm files with it, or copy it with the recorder stopped." % (db, exc))
        return
    try:
        conn.execute("BEGIN")       # one read snapshot: rows and entries are compared as of one moment
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_chain'").fetchone() is None:
            rep.problem("chain_missing", "The database has no ledger_chain table: the log has no chain (made by an "
                        "old version, or the chain was removed).", position=0)
            return
        if camera is None:
            cams = [r[0] for r in conn.execute("SELECT DISTINCT camera_id FROM recording_runs")] \
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='recording_runs'").fetchone() else []
            camera = cams[0] if len(cams) == 1 else None
        chk = LedgerCheck(conn, rep, heads, drives, camera)
        entries = chk.chain_pass()
        if chk.stopped:
            rep.notes.append("Checks after the first broken entry are reported but cannot be fully trusted.")
        chk.heads_pass(entries)
        chk.rows_pass(entries)
        rep.facts.append(("Log entries confirmed", str(entries)))
        rep.facts.append(("Database rows checked", str(chk.rows_checked)))
        rep.facts.append(("Saved heads compared", str(rep.extra.get("heads_compared", 0))))
        head = rep.extra.get("head")
        if head:
            rep.facts.append(("Log head", "entry %d, %s, written %s" % (head["seq"], head["hash"], head["utc"])))
        if camera:
            rep.facts.append(("Camera", camera))
        first = min((p for p in rep.problems if p.get("position") is not None), key=lambda p: p["position"],
                    default=None)
        rep.extra["first_problem"] = first or (rep.problems[0] if rep.problems else None)
    finally:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        conn.close()


def render_ledger(rep):
    text = rep.to_text("SENTINEL RECORDING LOG CHECK (independent verifier sentinel_verify.py, version %s)"
                       % TOOL_VERSION, {
        EXIT_CONSISTENT: "the chain is complete and unbroken, every protected record equals its latest log entry, "
                         "and every saved head that was compared matches.",
        EXIT_ALTERED: "the recording log was altered (see Problems; the lowest entry number is where it can first no "
                      "longer be confirmed).",
        EXIT_NOT_CHECKED: "no alteration was found, but part of what was asked could not be checked (see Not "
                          "checked)."})
    first = rep.extra.get("first_problem")
    if first:
        text += "\n\nFirst problem%s: %s" % (" at log entry %d" % first["position"]
                                             if first.get("position") is not None else "", first["message"])
    text += ("\n\nLimits: the chain has no secret key. Anyone who can rewrite the database can build a new, "
             "consistent chain; only a head saved elsewhere before (a review or archive drive, a report, a head "
             "written down) shows that. Entries added after the last such head are not detected if they follow the "
             "recorder's rules.")
    return text


# =====================================================================================================
# Command line
# =====================================================================================================
def main(argv=None):
    ap = argparse.ArgumentParser(prog="sentinel_verify.py", description=__doc__.split("\n\n")[0],
                                 epilog="Exit status: 0 consistent, 1 altered or missing, 2 could not check "
                                        "everything.")
    sub = ap.add_subparsers(dest="command")
    d = sub.add_parser("drive", help="check a review drive or an archive drive (or a copy of one)")
    d.add_argument("path", help="the top folder of the drive or of its copy")
    f = sub.add_parser("frames", help="decode a video and compare every picture with a .framehash.txt list")
    f.add_argument("video")
    f.add_argument("lists", nargs="+", metavar="framehash.txt",
                   help="the per-picture list; for an MP4 made from several recordings, give their lists in order")
    f.add_argument("--ffmpeg", help="the FFmpeg program to use (default: ffmpeg on PATH)")
    g = sub.add_parser("ledger", help="recompute the recording log's hash chain (sentinel.db, read-only)")
    g.add_argument("db", help="sentinel.db (copy its -wal file with it if there is one)")
    g.add_argument("--anchors-from", action="append", default=[], metavar="DRIVE",
                   help="a review or archive drive (or copy) whose saved heads the log must match; repeatable")
    g.add_argument("--expect-head", action="append", default=[], metavar="SEQ:HASH",
                   help="a head saved elsewhere (report, written down); repeatable")
    g.add_argument("--camera", help="this log's camera (default: the only camera in the log), to tell apart heads "
                                    "of other cameras on a shared drive")
    g.add_argument("--no-local-anchors", action="store_true",
                   help="ignore chain_heads.log and status.json beside the database")
    for p in (d, f, g):
        p.add_argument("--json", action="store_true", help="print a machine-readable report")
    args = ap.parse_args(argv)
    if args.command is None:
        ap.print_help()
        return EXIT_NOT_CHECKED
    if args.command == "drive":
        rep = Report("drive", str(args.path))
        check_drive(args.path, rep)
        render = render_drive
    elif args.command == "frames":
        rep = Report("frames", "%s against %s" % (args.video, ", ".join(args.lists)))
        check_frames(args.video, args.lists, args.ffmpeg, rep)
        render = render_frames
    else:
        rep = Report("ledger", str(args.db))
        try:
            expect = [parse_expect_head(x) for x in args.expect_head]
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_NOT_CHECKED
        check_ledger(args.db, rep, args.anchors_from, expect, args.camera, not args.no_local_anchors)
        render = render_ledger
    out = rep.to_json() if args.json else render(rep)
    try:
        print(out)
    except UnicodeEncodeError:                      # a console that cannot show every character
        print(out.encode("ascii", "replace").decode("ascii"))
    return rep.exit_code()


if __name__ == "__main__":
    sys.exit(main())
