"""IND-05: canonical JSON numbers of BOTH implementations against RFC 8785 Appendix B (published ground truth).

    PYTHONPATH="src" python validation/tests/integrity/jcs_rfc_kat.py

The existing verifier test (test_canonical_json_is_the_same_text_as_sentinels) compares the verifier with Sentinel
(a consistency check). This compares each with the 24 finite samples of RFC 8785 Appendix B, Table 1 (fetched
2026-12-12 from rfc-editor.org/rfc/rfc8785.txt; NaN and Infinity rows have no expected value and are left out).
EXPECTED (before the run): both give the RFC's string for all 24 rows.
"""

from __future__ import annotations

import importlib.util
import json
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
from sentinel import ledgerchain as lc  # noqa: E402

RFC8785_B = [
    ("0000000000000000", "0"), ("8000000000000000", "0"), ("0000000000000001", "5e-324"),
    ("8000000000000001", "-5e-324"), ("7fefffffffffffff", "1.7976931348623157e+308"),
    ("ffefffffffffffff", "-1.7976931348623157e+308"), ("4340000000000000", "9007199254740992"),
    ("c340000000000000", "-9007199254740992"), ("4430000000000000", "295147905179352830000"),
    ("44b52d02c7e14af5", "9.999999999999997e+22"), ("44b52d02c7e14af6", "1e+23"),
    ("44b52d02c7e14af7", "1.0000000000000001e+23"), ("444b1ae4d6e2ef4e", "999999999999999700000"),
    ("444b1ae4d6e2ef4f", "999999999999999900000"), ("444b1ae4d6e2ef50", "1e+21"),
    ("3eb0c6f7a0b5ed8c", "9.999999999999997e-7"), ("3eb0c6f7a0b5ed8d", "0.000001"),
    ("41b3de4355555553", "333333333.3333332"), ("41b3de4355555554", "333333333.33333325"),
    ("41b3de4355555555", "333333333.3333333"), ("41b3de4355555556", "333333333.3333334"),
    ("41b3de4355555557", "333333333.33333343"), ("becbf647612f3696", "-0.0000033333333333333333"),
    ("43143ff3c1cb0959", "1424953923781206.2"),
]


def main() -> int:
    spec = importlib.util.spec_from_file_location("sv", REPO / "tools" / "sentinel_verify.py")
    v = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(v)
    rows = []
    for hx, want in RFC8785_B:
        x = struct.unpack(">d", bytes.fromhex(hx))[0]
        s, w = lc.canonical_json(x), v.canonical(x)
        rows.append({"ieee754": hx, "rfc": want, "sentinel": s, "verifier": w, "sentinel_ok": s == want,
                     "verifier_ok": w == want})
    res = {"source": "RFC 8785 Appendix B Table 1", "rows": rows,
           "sentinel_correct": sum(r["sentinel_ok"] for r in rows), "verifier_correct": sum(r["verifier_ok"] for r in rows),
           "total": len(rows)}
    res["verdict"] = "PASS" if res["sentinel_correct"] == res["verifier_correct"] == len(rows) else "FAIL"
    out = REPO / "validation" / "results" / "independence" / "jcs_rfc8785_results.json"
    out.write_text(json.dumps(res, indent=2) + "\n", "utf-8")
    print(res["verdict"], res["sentinel_correct"], res["verifier_correct"], res["total"])
    for r in rows:
        if not (r["sentinel_ok"] and r["verifier_ok"]):
            print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
