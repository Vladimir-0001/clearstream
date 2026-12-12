"""Day 32 (user team P2-2): the title sheet says a damaged copy once, in plain words. The client reads the times out of
the check's own message (app.js ``damagedWords``), so the two formats are pinned here: a change to app/health.py's
``decode_errors`` / ``truncated`` wording that the client no longer parses fails this test, not a family's title sheet."""
from __future__ import annotations

import re
from pathlib import Path

HEALTH = (Path(__file__).resolve().parent.parent / "app" / "health.py").read_text(encoding="utf-8")
APP = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")


def _client_regex(code: str) -> str:
    return re.search(rf'(/[^/]*/)\.exec\(flaw\(problem, "{code}"\)\)', APP).group(1)


def test_decode_errors_message_keeps_the_shape_the_client_parses():
    assert "decoding error{plural} in " in HEALTH and "short samples at {where}; the picture or sound may glitch there" in HEALTH
    assert _client_regex("decode_errors") == r"/^\d+ decoding errors? in short samples at (.+?);/"


def test_truncated_message_keeps_the_shape_the_client_parses():
    assert 'f"The file stops at {clock(at)} of {total}; "' in HEALTH
    assert _client_regex("truncated") == r"/^The file stops at ([\d:]+)/"
