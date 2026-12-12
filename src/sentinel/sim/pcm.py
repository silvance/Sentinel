"""Alias of :mod:`sentinel.media.testsignal_pcm` (moved 2026-12-12 so that the built program's self-test can use it:
the simulator package ``sentinel.sim`` is left out of the built program, packaging/spec_common.py)."""

import sys

from ..media import testsignal_pcm as _impl

sys.modules[__name__] = _impl
