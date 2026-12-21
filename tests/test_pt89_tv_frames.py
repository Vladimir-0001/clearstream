"""PT-89 (pentest cycle 33, docs/SECURITY.md "PT-89: the TV shell's bridge answers the TV page only"): the Android TV
shell's bridge is reachable from every frame of the page it shows. The TV page needs no frame, so its CSP now frames
nothing; the main site keeps its day-28 trailer frame (tests/test_d28_trailers.py)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_d28_trailers import directives


def test_the_tv_page_frames_nothing(authed: TestClient) -> None:
    site = directives(authed.get("/").headers["content-security-policy"])
    for path in ("/tv/", "/tv/index.html", "/tv/js/app.js", "/tv"):
        response = authed.get(path, follow_redirects=False)
        csp = directives(response.headers["content-security-policy"])
        assert csp["frame-src"] == "'none'", path
        assert {k: v for k, v in csp.items() if k != "frame-src"} == {k: v for k, v in site.items() if k != "frame-src"}


def test_the_main_site_and_lookalike_paths_keep_the_trailer_frame(authed: TestClient) -> None:
    for path in ("/", "/tvx", "/api/providers"):
        csp = directives(authed.get(path, follow_redirects=False).headers["content-security-policy"])
        assert csp["frame-src"] == "https://www.youtube-nocookie.com", path
