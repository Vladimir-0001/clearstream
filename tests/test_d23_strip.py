"""Day 23: JS and CSS are served without comments and indentation (app/strip.py, app/assets.py; docs/FRONTEND-
PERFORMANCE.md "Day 23: lean — comments stripped when served"). The JS proof against acorn's tokens is
apps/tv-web/tests/strip23.test.js (CI installs acorn there); the CSS proof is here, with a tokeniser of its own."""
from __future__ import annotations

import logging
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main
from app import assets as assets_module
from app.assets import Assets
from app.config import Settings
from app.main import STATIC_DIR, TV_DIR
from app.strip import strip, strip_css, strip_js

CSS_FILES = [STATIC_DIR / "styles.css", STATIC_DIR / "base.css", TV_DIR / "css" / "tv.css",
             TV_DIR / "css" / "channels.css"]

# CSS Syntax §4, coarse but on its own: comments vanish, a run of spaces is one flag on the next token, and names,
# numbers with units, strings, unquoted url()s and escapes are whole tokens, so two that a removed comment glued
# together read as one different token.
_CSS_TOKEN = re.compile(r"""(?P<comment>/\*.*?\*/)|(?P<space>\s+)|(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
    |(?P<url>url\([^"')]*\))|(?P<name>(?:[\w-]|\\.)+)|(?P<char>.)""", re.S | re.X | re.I)


def css_tokens(text: str) -> list[tuple[str, bool]]:
    out: list[tuple[str, bool]] = []
    space = False
    for m in _CSS_TOKEN.finditer(text):
        if m.lastgroup == "space":
            space = True
        elif m.lastgroup != "comment":
            out.append((m[0], space and bool(out)))
            space = False
    return out


@pytest.mark.parametrize("path", CSS_FILES, ids=lambda p: p.name)
def test_served_css_has_the_same_tokens_and_spaces_as_the_source(path: Path) -> None:
    source = path.read_bytes()
    served, unsure = strip(source, path.name)
    assert unsure is None
    assert len(served) < len(source) * 0.95
    assert "/*" not in served.decode().replace("/**/", "")
    assert css_tokens(served.decode()) == css_tokens(source.decode())


def test_css_keeps_what_a_removed_comment_would_change() -> None:
    assert strip_css("a/* x */b {\n  color: red; /* why */\n}\n") == "a/**/b {\ncolor: red;\n}\n"
    assert strip_css(".a /* x */ .b{}") == ".a .b{}"
    assert strip_css('a { content: "/* not a comment */"; }') == 'a { content: "/* not a comment */"; }'
    assert strip_css("a { background: url(data:image/svg+xml;utf8,a//b/*c*/d); }") == \
        "a { background: url(data:image/svg+xml;utf8,a//b/*c*/d); }"
    assert strip_css("\n\n  a {}\n\n\n  b {}\n") == "a {}\nb {}\n"


def test_js_strips_comments_and_indentation_and_keeps_every_token() -> None:
    source = """// head
const a = 1; // why
  /* block */ const b = a / 2 / 3;
function f(x) {
    return /\\/\\/ not a comment/.test(x) ? `x ${ `y ${x /* in code */}` } // in text` : "/* s */";
}
if (a) /re/g.exec("a");
const c = (a + b) / 2, d = a
/* line break */ + b
"""
    # Day 27: spaces between tokens that can't run together go too (tests/test_d27_lean.py has the rule's cases).
    assert strip_js(source) == """const a=1;
const b=a / 2 / 3;
function f(x){
return /\\/\\/ not a comment/.test(x)?`x ${`y ${x}`} // in text`:"/* s */";}
if(a) /re/g.exec("a");
const c=(a+b) / 2,d=a
+b
"""
    # Indentation inside a template literal is text, so it stays.
    assert strip_js("const t = `a\n    b`;\n    x();\n") == "const t=`a\n    b`;\nx();\n"
    # A comment between two tokens on a line still separates them.
    assert strip_js("a/**/in/**/b") == "a in b"


@pytest.mark.parametrize("source", [
    "const s = 'never closed\n",  # an unterminated string
    "const t = `never closed",  # an unterminated template
    "let x = {} / 2;",  # "/" after "}": a block or an object? Not guessed
    "x++ / 2;",  # "/" after "++"
    "/* never closed",
    "const café = 1;",  # a non-ASCII name
    "a = 1;\r\nb = 2;",  # a carriage return
    "x = /[/]v;",  # a v-flag regex (nested classes)
    "x = 1;\n--> html comment\n",
    "f(a));",  # unbalanced
])
def test_anything_the_lexer_cannot_be_sure_of_is_served_as_written(source: str) -> None:
    body = source.encode()
    out, unsure = strip(body, "app.js")
    assert out is body and unsure


def test_css_the_lexer_cannot_be_sure_of_is_served_as_written() -> None:
    for source in ["a { content: 'never closed\n}", ".a\\31 b {}", "a { background: url(x\"y) }", "/* open"]:
        out, unsure = strip(source.encode(), "x.css")
        assert out == source.encode() and unsure, source


def test_assets_serve_the_original_and_say_why_when_unsure(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    directory = tmp_path / "static"
    shutil.copytree(STATIC_DIR, directory)
    odd = b"window.boot = {} / 2; // a file the lexer won't guess at\n"
    (directory / "boot.js").write_bytes(odd)
    with caplog.at_level(logging.WARNING, "clearstream.assets"):
        assets = Assets(directory)
    assert assets.bodies["boot.js"] == odd
    assert "serving boot.js as written" in caplog.text
    # The rest is still stripped: the served app.js has no comment lines.
    assert b"\n// " not in assets.bodies["app.js"] and len(assets.bodies["app.js"]) < 0.7 * len(
        (directory / "app.js").read_bytes())


def test_versions_etags_and_the_worker_follow_the_served_bytes(client: TestClient) -> None:
    assets = Assets(STATIC_DIR)
    body = assets.bodies["styles.css"]
    assert body == assets.version_urls(strip((STATIC_DIR / "styles.css").read_bytes(), "styles.css")[0].decode()).encode()
    response = client.get(assets.url("styles.css"), headers={"Accept-Encoding": "identity"})
    assert response.content == body
    assert response.headers["etag"] == f'"{assets.versions["styles.css"]}"'
    # The worker: this build's URLs filled in, then stripped (its placeholders are comments), every asset listed.
    worker = client.get("/sw.js").text
    assert "__PRECACHE__" not in worker and "__ASSETS__" not in worker and "\n// " not in worker
    for name in ("app.js", "boot.js", "styles.css", "base.css"):
        assert assets.url(name) in worker
    # hls.js is minified with its licence: served as shipped.
    assert assets.bodies["vendor/hls.light.min.js"] == (STATIC_DIR / "vendor/hls.light.min.js").read_bytes()


def test_the_tv_app_is_served_stripped_and_revalidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_client: Callable[[Settings], TestClient], settings: Settings
) -> None:
    www = tmp_path / "www"
    (www / "js").mkdir(parents=True)
    (www / "vendor").mkdir()
    (www / "index.html").write_text("<!doctype html><title>Clearstream TV</title>")
    (www / "js" / "app.js").write_text("// the TV\nfunction go() {\n    return 1; // why\n}\n")
    (www / "vendor" / "x.js").write_text("/*! licence */\nvar x=1;\n")
    monkeypatch.setattr(app.main, "TV_DIR", www)
    client = make_client(settings)
    script = client.get("/tv/js/app.js")
    assert script.status_code == 200 and script.text == "function go(){\nreturn 1;}\n"  # day 27: tight; day 29: "}" joins
    assert script.headers["cache-control"] == "no-cache" and "javascript" in script.headers["content-type"]
    again = client.get("/tv/js/app.js", headers={"If-None-Match": script.headers["etag"]})
    assert again.status_code == 304
    assert client.get("/tv/vendor/x.js").text == "/*! licence */\nvar x=1;\n"
    # A new UI on disk is a new body and a new ETag at the next load.
    (www / "js" / "app.js").write_text("function go() {\n    return 22;\n}\n")
    fresh = client.get("/tv/js/app.js", headers={"If-None-Match": script.headers["etag"]})
    assert fresh.status_code == 200 and fresh.text == "function go(){\nreturn 22;}\n"
    assert fresh.headers["etag"] != script.headers["etag"]


def test_stripping_is_done_once_per_body(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    real = assets_module.strip
    monkeypatch.setattr(assets_module, "strip", lambda body, name: calls.append(name) or real(body, name))
    monkeypatch.setattr(assets_module, "_STRIPPED", {})
    Assets(STATIC_DIR)
    Assets(STATIC_DIR)
    assert sorted(calls) == ["accounts.js", "app.js", "base.css", "boot.js", "caretaker.js", "completion.js",
                             "connectors.js", "downloads.js", "episodes.js", "firstrun.js", "intro.js", "library-use.js", "link.js",
                             "phone.js",
                             "player-stats.js", "settings.js", "sources.js", "styles.css", "system.js",
                             "wrongtitle.js"]
    # day 30: settings.js; day 31: app.js's other lazy pages, and settings.js's Connect your phone (phone.js); day 37:
    # completion.js; day 40: caretaker.js and library-use.js; day 47: downloads.js;
    # 2026-12-24: wrongtitle.js
