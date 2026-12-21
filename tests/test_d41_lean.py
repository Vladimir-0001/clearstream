"""Day 41 lean (docs/FRONTEND-PERFORMANCE.md "Day 41: lean"). Line-joining was cut after three review rounds on the
same bug class (#637 r2-r4), so served JS keeps every line break the earlier days kept. What r5 keeps: U+2028 and
U+2029 are line breaks like LF, in code, in "//" comments and in block comments (app/strip.py ``_JS``), and a line that
starts with a dividing "/" serves the file as written. acorn's proof that every token of every served file stays is
apps/tv-web/tests/strip23.test.js."""
from __future__ import annotations

import pytest

from app.strip import Unsure, strip, strip_css, strip_js

TERMINATORS = pytest.mark.parametrize("end", ["\n", " ", " "], ids=["LF", "LS", "PS"])


# Review of #637 r4 (P1): after "break", "continue" or "let x" and a line break, JS inserts a ";" and reads "/[//]/" as
# a regex. r4 saw a line break only in a comment holding LF, so with U+2028 or U+2029 it read division and "//]/; ..."
# as a comment: "for(;;){break /[b}", the template's text gone, served without a word. The base before #637 did the
# same with LF too. Each case now serves the file as written.
@TERMINATORS
@pytest.mark.parametrize("head", ["for (;;) { break", "for (;;) { continue", "{ let x"])
def test_a_regex_after_a_line_break_in_a_comment_serves_the_file_as_written(head: str, end: str) -> None:
    source = f"{head}/*{end}*//[//]/; y = `a\n  b // c`;\n}}\n"
    body, unsure = strip(source.encode(), "a.js")
    assert body == source.encode() and unsure  # served as written, and the fallback is logged


@TERMINATORS
@pytest.mark.parametrize("head", ["for (;;) { break", "{ let x"])
def test_a_regex_after_a_bare_or_commented_line_break_serves_the_file_as_written(head: str, end: str) -> None:
    for gap in (end, f" // why{end}"):  # the break itself, or one ending a "//" comment
        source = f"{head}{gap}/[//]/; y = `a\n  b // c`;\n}}\n"
        assert strip(source.encode(), "a.js")[0] == source.encode()


@TERMINATORS
def test_every_line_terminator_stays_a_line_break(end: str) -> None:
    assert strip_js(f"a = b{end}c()\n") == "a=b\nc()\n"
    assert strip_js(f"a = b /* x{end}y */ c()\n") == "a=b\nc()\n"  # a comment holding one becomes one
    assert strip_js(f"a = b // x{end}c()\n") == "a=b\nc()\n"  # and ends a "//" comment
    assert strip_js(f"return{end}a;\n") == "return\na;\n"
    assert strip_js("a = b /* x y */ c()\n") == "a=b c()\n"  # one without stays a space
    assert strip(f"a{end}\r\nb\n".encode(), "a.js")[1] == "carriage return or form feed"  # CR: served as written


@TERMINATORS
def test_an_html_like_comment_after_a_line_break_serves_the_file_as_written(end: str) -> None:
    # "-->" is a comment only at a line's start.
    for source in (f"a{end}--> b\n", f"a /* x{end} */ --> b\n", f"a // x{end}--> b\n"):
        with pytest.raises(Unsure, match="HTML-like"):
            strip_js(source)


def test_no_line_joins_beyond_day_29() -> None:
    assert strip_js("function f(a) {\n  return a;\n}\n") == "function f(a){\nreturn a;}\n"
    assert strip_js("f(\n  a,\n  b\n);\n") == "f(\na,\nb);\n"


@pytest.mark.parametrize("source", [
    "x = a\n/ 2 / b;\n", "x = f(a)\n  / 2;\n", "x = a[0]\n  / 2;\n",  # division, as JS reads it
    "for (const s of a) {\n  if (s) continue\n  /^`/.test(s) ? log(`Hello,\nworld`) : 0;\n}\n",  # a regex
    "for await (const s of ['`'])\n  /^`/.test(s) ? log(`Hello,\nworld`) : /`$/.test(s) && log(s);\n",
    *(f"{end}\n/^`/.test(s) ? log(`Hello,\nworld`) : /`$/.test(s) && log(s);\n"
      for end in ("let x", "var x", "debugger", "export let x", "import 'm'")),
])
def test_a_line_starting_with_a_dividing_slash_serves_the_file_as_written(source: str) -> None:
    # Which one JS reads depends on the line above; the lexer doesn't follow ASI, so it doesn't guess.
    body, unsure = strip(source.encode(), "a.js")
    assert body == source.encode() and unsure  # "starting a line", or after "for await (...)" its own reason


# Review of #637 r5 (P1-a): in a classic script "await" and "yield" are names, so the "/" after one divides; r5 read a
# regex and served 'await\n/ "file:/', the rest gone as a "//" comment. r4's guard is back: a "/" after either is unsure.
@pytest.mark.parametrize("word", ["await", "yield"])
@pytest.mark.parametrize("gap", [" ", "\n", " ", " "], ids=["same line", "LF", "LS", "PS"])
def test_a_slash_after_await_or_yield_serves_the_file_as_written(word: str, gap: str) -> None:
    source = f'var {word} = 4; {word}{gap}/ "file:///tmp".length;\n'
    body, unsure = strip(source.encode(), "a.js")
    assert body == source.encode() and unsure and f"after '{word}'" in unsure


# Review of #637 r5 (P1-b): a regex may follow the ")" of "for await (...)" on the same line; r5 read division and
# served "/a+b/". A "/" after the ")" of a "(" that follows "await" is unsure ("await (x) / 2" divides).
@pytest.mark.parametrize("regex", ["/a + b/.test(x)", "/[//]/.test(x)"])
def test_a_slash_after_a_for_await_header_serves_the_file_as_written(regex: str) -> None:
    source = f"async function h(xs) {{\n  for await (const x of xs) {regex};\n}}\n"
    body, unsure = strip(source.encode(), "a.js")
    assert body == source.encode() and unsure and "'await ('" in unsure


@pytest.mark.parametrize(("source", "served"), [
    ("x = o.continue / 2;\n", "x=o.continue / 2;\n"),  # a property named "continue" is a name
    ("for (;;) { break; }\ny = a / 2 / b;\n", "for(;;){break;}\ny=a / 2 / b;\n"),
    ("async function f() {\n  return (await g()) / 2;\n}\n", "async function f(){\nreturn(await g()) / 2;}\n"),
    ("x = a /\n  2;\n", "x=a /\n2;\n"),  # a "/" ending a line is sure
    ("for (;;)\n  /a`/.test(s) ? f(`x,\ny`) : 0;\n", "for(;;)\n/a`/.test(s)?f(`x,\ny`):0;\n"),  # a regex after ")"
    ("x =\n  /a/.test(s);\n", "x=\n/a/.test(s);\n"),  # a regex after "="
])
def test_slashes_that_are_sure_still_strip(source: str, served: str) -> None:
    assert strip_js(source) == served


def test_css_is_unchanged() -> None:
    assert strip_css("a {\n  color: red,\n    blue;\n}\n") == "a {\ncolor: red,\nblue;\n}\n"
