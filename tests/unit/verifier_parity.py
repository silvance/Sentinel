"""Run Sentinel's recording-log check and the independent verifier on the same database (fix F-LOG-1).

Both implement docs/12_LEDGER_CHAIN_SPEC.md. A rule that one of them enforces and the other does not makes the
tests that use this module fail (validation finding F-LOG-1, 2026-12-12: six rules of docs/12 had been tested
only against Sentinel, and the verifier lacked them).

Attack data is made the way an attacker with SQLite and a SHA-256 tool would make it, without Sentinel's or the
verifier's JSON encoder: records are canonical JSON, so they are edited as text, and hashes are computed with
hashlib (as validation/tests/integrity/tc_log.py does). Genuine data is made by the real Sentinel code.

The verifier runs as an examiner runs it: its own process, ``python -I`` (it cannot import Sentinel).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from sentinel import ledgerchain as lc

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "sentinel_verify.py"
ZERO = "0" * 64
ALTERED, NOT_CONFIRMED, INTACT = 1, 2, 0          # the verifier's exit statuses (docs/13 s5)
# Sentinel's exit 3 (intact with protection gaps) is the verifier's 2; two codes have other names (docs/13 s5).
S_TO_V_EXIT = {0: 0, 1: 1, 2: 2, 3: 2}
V_CODE = {"anchor_mismatch": "head_mismatch", "anchor_other_log": "head_other_log"}


def tool_module() -> Any:
    """The verifier as a module, for comparing its rule functions with Sentinel's (in this test process only)."""
    spec = importlib.util.spec_from_file_location("sentinel_verify_parity", TOOL)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------------------------------- the two checkers
def run_verifier(db: Path, drives: tuple[Path, ...] = (), expect: tuple[str, ...] = (), camera: str | None = None,
                 local: bool = True) -> tuple[int, dict[str, Any]]:
    args: list[str] = [sys.executable, "-I", str(TOOL), "ledger", str(db), "--json"]
    for d in drives:
        args += ["--anchors-from", str(d)]
    for x in expect:
        args += ["--expect-head", x]
    if camera:
        args += ["--camera", camera]
    if not local:
        args.append("--no-local-anchors")
    cp = subprocess.run(args, capture_output=True, timeout=300, cwd=str(TOOL.parent))
    assert cp.stdout, cp.stderr.decode("utf-8", "replace")
    doc = json.loads(cp.stdout.decode("utf-8"))
    assert doc["exit_code"] == cp.returncode
    return cp.returncode, doc


def run_sentinel(db: Path, drives: tuple[Path, ...] = (), expect: tuple[str, ...] = (), camera: str | None = None,
                 local: bool = True) -> tuple[int, lc.VerifyReport]:
    anchors: list[lc.Anchor] = []
    for d in drives:
        anchors += lc.anchors_from(d)[0]
    anchors += [lc.parse_expected_head(x) for x in expect]
    rep = lc.verify_ledger(db, anchors=anchors, drives=[str(d) for d in drives], camera_id=camera,
                           use_local_anchors=local)
    return lc.exit_status(rep), rep


def v_codes(doc: dict[str, Any]) -> set[str]:
    return {p["code"] for p in doc["problems"]} | {p["code"] for p in doc["not_checked"]}


def s_codes(rep: lc.VerifyReport) -> set[str]:
    return {V_CODE.get(f.code, f.code) for f in (*rep.findings, *rep.unconfirmed, *rep.faults)}


def assert_both(db: Path, exit_v: int, code: str | None = None, position: Any = "any", *,
                sentinel_exit: int | None = None, codes: set[str] | None = None, **kw: Any
                ) -> tuple[lc.VerifyReport, dict[str, Any]]:
    """Both checkers give ``exit_v`` (the verifier's exit status; Sentinel's mapped by S_TO_V_EXIT). When ALTERED:
    the same first position in both, the same codes found there, and ``code`` among them (and ``position``, if
    given). ``codes``: codes both must report anywhere (verifier names)."""
    s_exit, rep = run_sentinel(db, **kw)
    v_exit, doc = run_verifier(db, **kw)
    if sentinel_exit is not None:
        assert s_exit == sentinel_exit, rep.render_text()
    assert S_TO_V_EXIT[s_exit] == exit_v, "Sentinel:\n" + rep.render_text()
    assert v_exit == exit_v, ("verifier", doc["problems"], doc["not_checked"])
    if exit_v == ALTERED:
        # docs/12 s10: the first problem is the lowest position; the order of findings with the same position is
        # informative, so the SETS of codes found at that position are compared.
        first = doc["first_problem"]
        assert rep.first is not None
        assert first["position"] == rep.first.position, (first, rep.first)
        pos = first["position"]
        at_v = {p["code"] for p in doc["problems"] if p.get("position") == pos}
        at_s = {V_CODE.get(f.code, f.code) for f in rep.findings if f.position == pos}
        assert at_v == at_s, ("verifier", at_v, "Sentinel", at_s)
        if code is not None:
            assert V_CODE.get(code, code) in at_v, (code, at_v)
        if position != "any":
            assert pos == position, first
    if codes:
        assert codes <= s_codes(rep), ("Sentinel", s_codes(rep))
        assert codes <= v_codes(doc), ("verifier", v_codes(doc))
    return rep, doc


# ------------------------------------------------------------------------------------------- attacker's tools
def sql(db: Path, q: str, params: tuple = ()) -> list[Any]:
    c = sqlite3.connect(db)
    try:
        rows = c.execute(q, params).fetchall()
        c.commit()
        return rows
    finally:
        c.close()


def entry_hash(prev: str, record: str) -> str:
    return hashlib.sha256(prev.encode("ascii") + record.encode("utf-8")).hexdigest()


def plain_json(v: Any) -> str:
    """Canonical JSON of a value made only of text, integers, null, lists and objects with ASCII member names:
    for such values the standard library's compact sorted output IS RFC 8785 (no number formatting involved)."""
    def ok(x: Any) -> bool:
        if isinstance(x, dict):
            return all(isinstance(k, str) and k.isascii() and ok(y) for k, y in x.items())
        if isinstance(x, list):
            return all(ok(y) for y in x)
        return x is None or isinstance(x, (str, bool)) or type(x) is int
    assert ok(v), v
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def record_text(seq: int, kind: Any, table: Any, key: Any, data_text: str, utc: str) -> str:
    """A record written by hand: its members in sorted order (docs/12 s3)."""
    return '{"data":%s,"key":%s,"kind":%s,"seq":%d,"table":%s,"utc":"%s","v":1}' % (
        data_text, plain_json(key), plain_json(kind), seq, plain_json(table), utc)


_TAIL = re.compile(r',"key":(null|"[^"]*"),"kind":"([a-z_]+)","seq":(\d+),"table":(null|"[^"]*"),"utc":"([^"]*)",'
                   r'"v":1}$')


def retag(record: str, seq: int = 0, kind: str | None = None, table: Any = "same", key: Any = "same") -> str:
    """A canonical record with a new seq (and kind, table, key), changed as text."""
    m = _TAIL.search(record)
    assert m, record[-200:]
    return record[:m.start()] + ',"key":%s,"kind":"%s","seq":%d,"table":%s,"utc":"%s","v":1}' % (
        m.group(1) if key == "same" else plain_json(key), kind or m.group(2), seq,
        m.group(4) if table == "same" else plain_json(table), m.group(5))


def swap(record: str, old: str, new: str) -> str:
    """Replace one exact piece of a record's text (it must occur once)."""
    assert record.count(old) == 1, (old, record[:300])
    return record.replace(old, new)


def last_entry(db: Path) -> tuple[int, str]:
    seq, h = sql(db, "SELECT seq, entry_hash FROM ledger_chain ORDER BY seq DESC LIMIT 1")[0]
    return int(seq), str(h)


def latest_record(db: Path, table: str, key: Any) -> str:
    return str(sql(db, "SELECT record FROM ledger_chain WHERE ref_table=? AND ref_key=? ORDER BY seq DESC LIMIT 1",
                   (table, str(key)))[0][0])


def append(db: Path, record: str, index: tuple[Any, Any, Any] | None = None) -> int:
    """Append ``record`` (its seq replaced by the next number) as a well-linked, correctly hashed entry. The look-up
    columns copy the record's kind, table and key, or ``index`` (kind, ref_table, ref_key) when given."""
    seq, prev = last_entry(db)
    n = seq + 1
    # the record's own seq is the last ,"seq":N,"table": in it (the members are sorted; data comes first)
    m = list(re.finditer(r',"seq":-?\d+,"table":', record))[-1]
    rec = record[:m.start()] + ',"seq":%d,"table":' % n + record[m.end():]
    if index is None:
        r = json.loads(rec)
        index = (r["kind"], r["table"], r["key"])
    sql(db, "INSERT INTO ledger_chain(seq, kind, ref_table, ref_key, record, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?)",
        (n, *index, rec, prev, entry_hash(prev, rec)))
    return n


def rebuild(db: Path, edit: Callable[[int, str], str]) -> None:
    """Rewrite every record through ``edit`` and recompute every hash from entry 0 (the chain has no key)."""
    c = sqlite3.connect(db)
    prev = ZERO
    for seq, rec in c.execute("SELECT seq, record FROM ledger_chain ORDER BY seq").fetchall():
        new = edit(seq, rec)
        h = entry_hash(prev, new)
        c.execute("UPDATE ledger_chain SET record=?, prev_hash=?, entry_hash=? WHERE seq=?", (new, prev, h, seq))
        prev = h
    c.commit()
    c.close()


def head_of(db: Path) -> tuple[int, str, str, str]:
    """(seq, hash, utc of that entry, log name = hash of entry 0) of the log, read with plain sqlite3."""
    seq, h, rec = sql(db, "SELECT seq, entry_hash, record FROM ledger_chain ORDER BY seq DESC LIMIT 1")[0]
    first = sql(db, "SELECT entry_hash FROM ledger_chain WHERE seq=0")[0][0]
    return int(seq), str(h), str(json.loads(rec)["utc"]), str(first)


def head_line(path: Path, seq: int, h: str, entry_utc: str, saved: str, chain: str | None,
              reason: str = "archive_swap") -> None:
    """Append one anchor-log line in the format of docs/12 s8.1 (``chain=`` left out, as before 2026-11-12, when
    ``chain`` is None)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = "%s seq=%d hash=%s entry_utc=%s reason=%s%s\n" % (saved, seq, h, entry_utc, reason,
                                                              " chain=" + chain if chain else "")
    with open(path, "a", encoding="ascii", newline="\n") as fh:
        fh.write(line)
