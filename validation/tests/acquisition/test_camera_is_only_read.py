"""A-ACQ-06: the recorder never changes camera settings or the camera clock (validation 2026-12-11).

Sentinel talks to the camera in two ways: FFmpeg's RTSP client (DESCRIBE/SETUP/PLAY/TEARDOWN: playback only) and,
only when a technician runs `onvif-probe`, ONVIF SOAP requests. This test fixes the ONVIF side: every request the
module can send is a Get request, and no code sends a request outside that list. It is a static check of the
source, by design: it proves what requests CAN be sent, not what a camera does with them."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from sentinel import onvif

SRC = Path(onvif.__file__)


def test_every_onvif_request_only_reads() -> None:
    assert onvif.QUESTIONS, "no ONVIF requests listed"
    for service, name in onvif.QUESTIONS:
        assert re.fullmatch(r"Get[A-Z]\w+", name), f"{service}.{name} is not a read (Get) request"


def test_no_onvif_request_is_sent_outside_the_list() -> None:
    asked = set()
    for node in ast.walk(ast.parse(SRC.read_text("utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "ask" and len(node.args) >= 2:
            s, n = node.args[0], node.args[1]
            assert isinstance(s, ast.Constant) and isinstance(n, ast.Constant), \
                f"line {node.lineno}: a request whose name is not fixed in the source"
            asked.add((s.value, n.value))
    assert asked and asked <= set(onvif.QUESTIONS), asked - set(onvif.QUESTIONS)


def test_no_other_module_talks_onvif_or_http_to_the_camera() -> None:
    src = Path(onvif.__file__).parent
    offenders = []
    for p in src.rglob("*.py"):
        if p == SRC:
            continue
        text = p.read_text("utf-8")
        if re.search(r"onvif\.org/ver\d+|SOAPAction|urllib\.request|http\.client|<tds:|<trt:", text):
            offenders.append(str(p.relative_to(src)))
    assert offenders == [], offenders
