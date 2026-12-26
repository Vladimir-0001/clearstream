"""Day 27 lean (docs/FRONTEND-PERFORMANCE.md "Day 27: lean"): the server's JS also loses the spaces between tokens
that can't run together (app/strip.py ``_apart``), and keeps every one that two tokens need. acorn's proof that the
token stream is the same, for the served files and for every pair of tokens, is apps/tv-web/tests/strip23.test.js."""
from __future__ import annotations

import pytest

from app.main import STATIC_DIR
from app.strip import Unsure, strip, strip_css, strip_js


@pytest.mark.parametrize(("source", "served"), [
    ("const a = (b + 1) * c;", "const a=(b+1)*c;"),
    ("if (x) { return [a, ...b]; } else { f(); }", "if(x){return[a,...b];}else{f();}"),
    ("const t = `a ${ b } c`;", "const t=`a ${b} c`;"),  # inside the template's text the spaces are text
    ('x = { "k": y ? 1 : 2 };', 'x={"k":y?1:2};'), ("x = 1e3 + 2;", "x=1e3+2;"),
    ("f = async (x) => x ** 2;", "f=async(x)=>x**2;"),
])
def test_spaces_next_to_brackets_quotes_and_operators_go(source: str, served: str) -> None:
    assert strip_js(source) == served


@pytest.mark.parametrize(("source", "served"), [
    ("a in b", "a in b"), ("typeof x", "typeof x"),  # two names
    ("x = a - -b", "x=a- -b"), ("y++ + +z", "y++ + +z"), ("x < !--y", "x< !--y"),  # "--", "++", "<!--"
    ("a ? .5 : b", "a? .5:b"),  # "?." is one token, ". 5" two
    ("1 .toString()", "1 .toString()"), ("n = 1. in o", "n=1. in o"),  # after a number
    ("/re/g in x", "/re/g in x"), ("a / b", "a / b"), ("x = /re/", "x= /re/"),  # flags, "//", "/*"
    ("a .b", "a .b"), ("class A { static #p; }", "class A{static #p;}"),  # a name before "." or "#"
])
def test_spaces_two_tokens_need_stay(source: str, served: str) -> None:
    assert strip_js(source) == served


@pytest.mark.parametrize("source", ["for (const m of /a = b/.exec(s)) f(m);", "export default /a = b/g;",
                                    "class A extends /x y/ {}", "x = of / 2"])
def test_a_slash_after_of_default_or_extends_serves_the_file_as_written(source: str) -> None:
    # Review: read as division, the regex's spaces went ("/a=b/"); a regex or a division may follow each of these
    with pytest.raises(Unsure):
        strip_js(source)


def test_css_keeps_its_spaces() -> None:
    # A space in CSS can be a descendant combinator or calc()'s operator: only JS is made tight.
    assert strip_css("a :hover { width: calc(1px + 2px); }\n") == "a :hover { width: calc(1px + 2px); }\n"


def test_the_served_app_has_no_space_around_its_assignments() -> None:
    served = strip((STATIC_DIR / "app.js").read_bytes(), "app.js")[0]
    # Day 47 joins the line after a statement's ";", so "const state={" follows the line above's ";".
    assert served.count(b" = ") == 0 and served.count(b"} else {") == 0 and b";const state={\n" in served
