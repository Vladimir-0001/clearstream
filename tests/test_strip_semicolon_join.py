"""Day 47 lean (docs/FRONTEND-PERFORMANCE.md "Day 47: lean"): in the web app.js only, the line after a statement's
";" joins it (app/strip.py ``_Out.emit``), and scripts/served-where.py maps a served line and column back to the
source. acorn's proof that the served tokens are the same, and that only a break after ";" (or before a closer) goes,
is apps/tv-web/tests/strip23.test.js."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from app.assets import Assets
from app.main import STATIC_DIR
from app.strip import Unsure, joins, strip, strip_js, strippable

NAS = Path(__file__).resolve().parent.parent
TV = NAS / "apps" / "tv-web" / "www"


def _served_where():
    spec = importlib.util.spec_from_file_location("served_where", NAS / "scripts" / "served-where.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", ["app.js", "app/static/app.js", "clearstream-nas/app/static/app.js",
                                  str(STATIC_DIR / "app.js"), "C:\\nas\\app\\static\\app.js"])
def test_the_web_app_js_joins_by_every_name_it_is_stripped_by(name: str) -> None:
    # The server ("app.js"), scripts/perf-budget.py ("app/static/app.js") and strip23.test.js (its full path).
    assert joins(name)


@pytest.mark.parametrize("name", ["js/app.js", "apps/tv-web/www/js/app.js", str(TV / "js" / "app.js"), "app.css",
                                  "sw.js", "myapp.js", "static/app.js", "foo/app.js", "app/static/app.js.map",
                                  "app/static/app.jsx", "app/static/xapp.js"])
def test_no_other_file_joins(name: str) -> None:
    # The TV's js/app.js shares the basename and keeps its lines; so does every other file.
    assert not joins(name)


@pytest.mark.parametrize(("source", "served"), [
    ("a();\nb();\n", "a();b();\n"), ("let a = 1;\nlet b = 2;", "let a=1;let b=2;"),
    ("a(); // x;\nb();\n", "a();b();\n"), ("a();\n\n// c\nb();\n", "a();b();\n"),  # comments were never lines
    ("x = 1; /* a;\n b */ y();\n", "x=1;y();\n"),
    ("x = 1;\n/re/.test(s);\n", "x=1;/re/.test(s);\n"),  # after ";" a "/" starts a regex either way
    ("a;\n++b;\n", "a;++b;\n"), ("if (a) b();\nelse c();\n", "if(a)b();else c();\n"),
    ("x();\n;[a] = b;\n", "x();;[a]=b;\n"),
    ("if (a) {\n  b();\n} else {\n  c();\n}\n", "if(a){\nb();}else{\nc();}\n"),  # day 29 kept "} else {"'s
    ("for (;;) {\n  x();\n}\n", "for(;;){\nx();}\n"), ("{\n  a();\n}\n", "{\na();}\n"),  # day 29's closers as before
])
def test_the_line_after_a_semicolon_joins(source: str, served: str) -> None:
    assert strip_js(source, True) == served
    assert strip(source.encode(), "app.js") == (served.encode(), None)


@pytest.mark.parametrize(("source", "served"), [
    ("a = b\n(c)\n", "a=b\n(c)\n"), ("return\nx\n", "return\nx\n"), ("a\n++b\n", "a\n++b\n"),  # ASI lines stay
    ("t = `a;\n${b};\nc`;\nd();\n", "t=`a;\n${b};\nc`;d();\n"),  # a template's ";" and line break are text
    ("s = 'a;';\nb();\n", "s='a;';b();\n"), ("r = /;/g;\nb();\n", "r= /;/g;b();\n"),  # ";" in a string or regex
    ("if (a) {\n  b\n} else {\n  c\n}\n", "if(a){\nb\n}else{\nc}\n"), ("f(a\n, b)\n", "f(a\n,b)\n"),
])
def test_every_other_line_break_stays(source: str, served: str) -> None:
    assert strip_js(source, True) == served


@pytest.mark.parametrize("source", ["x = 1;\n--> note\n", "x = 1;\n<!-- note\n", "x = 1;\n  --> note\n"])
def test_an_html_like_comment_still_serves_the_file_as_written(source: str) -> None:
    # Annex B: "-->" only at a line's start is a comment; joining could not make it one or unmake it, as the
    # stripper already refuses the file.
    with pytest.raises(Unsure):
        strip_js(source, True)
    out, unsure = strip(source.encode(), "app.js")
    assert out == source.encode() and unsure.startswith("HTML-like comment")


def test_other_files_are_served_as_before() -> None:
    # Every other file the stripper reads keeps its lines: the same bytes as without the join.
    names = [(p, p.relative_to(STATIC_DIR).as_posix()) for p in sorted(STATIC_DIR.rglob("*.js"))]
    names += [(p, p.relative_to(TV).as_posix()) for p in sorted(TV.rglob("*.js"))]
    checked = 0
    for path, name in names:
        if not strippable(name) or (name == "app.js" and path.parent == STATIC_DIR):
            continue
        assert not joins(name) and not joins(path.as_posix()), name
        body = path.read_bytes()
        out, unsure = strip(body, name)
        if unsure is None:
            assert out == strip_js(body.decode()).encode(), name
            checked += 1
    assert checked > 10


def test_the_served_app_joins_thousands_of_lines_and_the_budget_measures_its_bytes() -> None:
    body = (STATIC_DIR / "app.js").read_bytes()
    served, unsure = strip(body, "app.js")
    lined = strip_js(body.decode()).encode()
    assert unsure is None
    assert served.count(b"\n") < lined.count(b"\n") - 7000  # 12,144 lines to 4,321 on day 47
    assert served.replace(b"\n", b"") == lined.replace(b"\n", b"")  # only line breaks went
    assert strip(body, "app/static/app.js")[0] == served  # scripts/perf-budget.py's name for it


def test_served_where_answers_the_source_line_and_column_of_every_served_token() -> None:
    where = _served_where()
    served = where.Served(STATIC_DIR, "app.js")
    assets = Assets(STATIC_DIR)
    assert served.served.encode() == assets.bodies["app.js"] and served.version == assets.versions["app.js"]
    assert served.urls and served.served.count("\n") < served.source.count("\n") / 2
    shift, u = 0, 0  # served offset = stripped offset + what the versioned URLs before it added
    for k in range(0, len(served.starts), 7):
        start, (source_offset, length) = served.starts[k], served.lexemes[k]
        while u < len(served.urls) and served.urls[u][1] <= start:
            shift += served.urls[u][2] - (served.urls[u][1] - served.urls[u][0])
            u += 1
        token = served.stripped[start:start + length]
        assert served.source[source_offset:source_offset + length] == token
        line, column, _ = where.position_of(served.served, start + shift)
        assert served.to_source(where.offset_of(served.served, line, column)) == source_offset


def test_served_where_counts_columns_as_a_browser_does() -> None:
    where = _served_where()
    text = "a😀b\nc"
    assert where.position_of(text, 2) == (1, 4, "a😀b")  # the emoji is two UTF-16 units
    assert where.offset_of(text, 1, 4) == 2 and where.offset_of(text, 2, 1) == 4
    assert where.position_of("a\u2028b", 2)[:2] == (2, 1)  # U+2028 ends a JS line


def test_served_where_reads_a_stack_frame(capsys: pytest.CaptureFixture[str]) -> None:
    where = _served_where()
    served = where.Served(STATIC_DIR, "app.js")
    start, (source_offset, _) = served.starts[5000], served.lexemes[5000]
    assert start < served.urls[0][0]  # before the first versioned URL, a stripped offset is a served one
    line, column, _ = where.position_of(served.served, start)
    want_line, want_column, _ = where.position_of(served.source, source_offset)
    frame = f"at f (https://nas.example/static/app.js?v={served.version}:{line}:{column})"
    assert where.main([frame]) == 0
    assert f"app/static/app.js:{want_line}:{want_column}" in capsys.readouterr().out
    assert where.main([f"f@https://nas.example/static/app.js?v=0123456789abcdef0123:{line}:{column}"]) == 1
    assert "another release" in capsys.readouterr().err


def test_served_where_reads_a_retried_imports_frame(capsys: pytest.CaptureFixture[str]) -> None:
    # app.js's "Try again" re-imports a module as "/static/system.js?v=…&again=1": the frame names system.js, never
    # a fallback app.js, and its v is still checked.
    where = _served_where()
    served = where.Served(STATIC_DIR, "system.js")
    want_line, want_column, want_text = where.position_of(served.source, served.to_source(0))
    code = "".join(want_text[want_column - 1:].split())
    assert "".join(served.served.split("\n", 1)[0].split())[:20] == code[:20]  # served 1:1 is the code there
    assert where.main([f"https://nas.example/static/system.js?v={served.version}&again=1:1:1"]) == 0
    out = capsys.readouterr().out
    assert f"served system.js?v={served.version} 1:1 -> " in out
    assert f"app/static/system.js:{want_line}:{want_column}" in out and "app.js" not in out
    assert where.main(["at r (https://nas.example/static/system.js?again=1&v=deadbeefdeadbeefdead:1:1)"]) == 1
    captured = capsys.readouterr()
    assert "another release" in captured.err and "app/static/system.js:" in captured.out


def test_served_where_refuses_a_frame_it_cannot_place() -> None:
    where = _served_where()
    for frame in ("at go (https://nas.example/assets/app.js?v=0123456789abcdef0123:1:1)",
                  "at go (https://nas.example/static/?v=0123456789abcdef0123:1:1)", "go@:1:1", "app.js"):
        with pytest.raises(SystemExit):
            where.parse_frame(frame)
    with pytest.raises(SystemExit):  # a frame's own name wins over --file, and a clash is an error
        where.parse_frame("at go (https://nas.example/static/app.js?v=0123456789abcdef0123:1:1)", "system.js")
    assert where.parse_frame("812:40") == ("app.js", None, 812, 40)
    assert where.parse_frame("3:1", "system.js") == ("system.js", None, 3, 1)


def test_served_where_refuses_a_column_that_is_not_on_the_line() -> None:
    where = _served_where()
    text = "a😀b\nc\n\nd"
    for line, column in ((1, 0), (1, 5), (1, 3), (2, 2), (3, 2), (5, 1), (0, 1)):  # (1, 3): inside the emoji
        with pytest.raises(SystemExit):
            where.offset_of(text, line, column)
    assert where.offset_of(text, 1, 1) == 0 and where.offset_of(text, 1, 4) == 2 and where.offset_of(text, 2, 1) == 4
    assert where.offset_of(text, 3, 1) == 6  # an empty line has a column 1 (its end)
    served = where.Served(STATIC_DIR, "app.js")
    line = served.served.split("\n", 1)[0]
    with pytest.raises(SystemExit):  # past the end of served line 1 is not the start of line 2
        where.main([f"1:{where._units(line) + 1}"])


@pytest.mark.parametrize("guard", [True, False])
@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_served_where_keeps_a_carriage_returns_lines(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                     newline: str, guard: bool) -> None:
    # A file with a "\r" is served as written (strip.strip's guard, and the lexer's Unsure behind it), so its served
    # lines are the raw file's. read_text() would read "\r\n" as one character and answer 3:3 for 3:1.
    body = newline.join(["a();", "b();", "c();", ""]).encode()
    assert strip(body, "app.js") == (body, "carriage return or form feed")
    app = tmp_path / "app"
    (app / "static").mkdir(parents=True)
    code = (NAS / "app" / "strip.py").read_text(encoding="utf-8")
    if not guard:
        assert code.count('if "\\r" in text or "\\f" in text:') == 1
        code = code.replace('if "\\r" in text or "\\f" in text:', 'if "\\f" in text:')
    (app / "strip.py").write_text(code, encoding="utf-8")
    (app / "assets.py").write_text('STATIC_NAMES = ["app.js"]\n', encoding="utf-8")
    (app / "static" / "app.js").write_bytes(body)
    where = _served_where()
    served = where.Served(app / "static", "app.js")
    assert served.served == body.decode() and not served.starts
    assert where.main(["3:1", "--static", str(app / "static")]) == 0
    assert "app.js:3:1\n" in capsys.readouterr().out
    assert where.main(["2:4", "--static", str(app / "static")]) == 0
    assert "app.js:2:4\n" in capsys.readouterr().out
