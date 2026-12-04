"""Day 29 lean (docs/FRONTEND-PERFORMANCE.md "Day 29: lean"): in served JS a line of closing brackets only ("}",
"});") joins the line above (app/strip.py ``_Out.newline``), and every other line break stays. acorn's proof that
only a closing bracket loses the break before it is apps/tv-web/tests/strip23.test.js."""
from __future__ import annotations

import pytest

from app.main import STATIC_DIR
from app.strip import strip, strip_css, strip_js


@pytest.mark.parametrize(("source", "served"), [
    ("f(() => {\n  x();\n});\n", "f(()=>{\nx();});\n"),
    ("if (a) {\n  if (b) {\n    c();\n  }\n}\n", "if(a){\nif(b){\nc();}}\n"),  # line after line
    ("x = [\n  1,\n];\n", "x=[\n1,];\n"), ("g(\n  a\n)\n", "g(\na)\n"),
    ("{\n  x(); // why\n  // a note\n\n}\n", "{\nx();}\n"),  # comment-only and blank lines were never lines
])
def test_a_line_of_closing_brackets_joins_the_line_above(source: str, served: str) -> None:
    assert strip_js(source) == served


@pytest.mark.parametrize(("source", "served"), [
    ("if (a) {\n  b();\n} else {\n  c();\n}\n", "if(a){\nb();\n}else{\nc();}\n"),  # "} else {" has more than closers
    ("x = `a ${\n  b\n}c`;\n", "x=`a ${\nb\n}c`;\n"),  # a template's "}c`" is text, not a bracket
    ("f(a\n, b)\n", "f(a\n,b)\n"), ("a\n;[b] = c\n", "a\n;[b]=c\n"),  # a line starting ";" or "," keeps its break
])
def test_every_other_line_break_stays(source: str, served: str) -> None:
    assert strip_js(source) == served


def test_css_is_unchanged() -> None:
    assert strip_css("a {\n  color: red;\n}\n") == "a {\ncolor: red;\n}\n"


def test_the_served_app_has_no_line_of_closing_brackets_only() -> None:
    served = strip((STATIC_DIR / "app.js").read_bytes(), "app.js")[0].decode()
    assert not [line for line in served.split("\n") if line and set(line) <= set("})];,") and line[0] in "})]"]
    assert "\n}\n" not in served and "\n});\n" not in served
