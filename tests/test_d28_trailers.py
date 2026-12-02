"""Day 28 (owner): a title's trailer plays in the app, in YouTube's privacy-enhanced player (docs/SECURITY.md "Day 28:
trailers in the app"). The page may frame that one host and nothing else; before day 28 it framed nothing, so the
player was refused (default-src 'self')."""

from __future__ import annotations

from fastapi.testclient import TestClient


def directives(csp: str) -> dict[str, str]:
    return {d.split(" ", 1)[0]: d.split(" ", 1)[1] for d in (p.strip() for p in csp.split(";")) if " " in d}


def test_the_page_may_frame_youtube_s_privacy_enhanced_player_only(authed: TestClient) -> None:
    for path in ("/", "/api/providers"):
        csp = directives(authed.get(path).headers["content-security-policy"])
        assert csp["frame-src"] == "https://www.youtube-nocookie.com", path
        # The rest is as it was: the page itself is still never framed, and nothing else is loaded from YouTube.
        assert csp["frame-ancestors"] == "'none'" and csp["default-src"] == "'self'"
        assert all("youtube" not in v for k, v in csp.items() if k != "frame-src")
