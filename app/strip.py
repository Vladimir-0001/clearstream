"""Comments and indentation out of the JS and CSS the server sends (day 23; docs/FRONTEND-PERFORMANCE.md "Day 23:
lean — comments stripped when served").

Not a minifier: every token, every name and every line break between tokens stays, so a stack trace from a phone
still reads like the source. Only comments, leading indentation, trailing spaces and blank lines go, and in JS (day 27,
docs/FRONTEND-PERFORMANCE.md "Day 27: lean") a space between two tokens that can't run together, and (day 29, "Day
29: lean") the line break before a line of closing brackets only ("}", "});"), which joins the line above. A small lexer
(strings, template literals with nested ``${}``, regex literals told from division by the token before, comments)
decides what is code. Anything it is not sure of raises ``Unsure`` and the file is served exactly as written.

Stdlib only, so CI's TV step (node + acorn, no venv) can run it: apps/tv-web/tests/strip23.test.js checks acorn's
token stream of each stripped file against the original's.
"""

from __future__ import annotations

import re


class Unsure(Exception):
    """The lexer met something it doesn't handle; the caller serves the original."""


class _Out:
    """Output by lines: indentation at a line's start, trailing spaces and blank lines are dropped."""

    def __init__(self, tight: bool = False) -> None:
        self.parts: list[str] = []
        self.content = False  # this output line has something on it
        self.pending = ""  # spaces seen since the last lexeme on this line
        self.after_comment = False  # a removed comment already left a space here
        self.tight = tight  # JS (day 27): a space between two tokens that can't run together goes too
        self.number = False  # the last lexeme was a number ("1 .x" and "1. in" need their space)
        self.line_start = 0  # where this output line's first lexeme is in `parts`
        self.closers = False  # JS (day 29): this line so far is only closing brackets, then ";" and ","

    def space(self, text: str) -> None:
        if self.content and not (self.after_comment and self.pending):
            self.pending += text

    def gap(self) -> None:
        """A comment removed inside a line: it still separates the tokens around it."""
        if self.content and not self.pending:
            self.pending = " "
        self.after_comment = True

    def newline(self) -> None:
        if self.content:
            # Day 29 (docs/FRONTEND-PERFORMANCE.md "Day 29: lean"): a line of closing brackets only ("}", "});")
            # joins the line above. A line break before "}", ")" or "]" never changes what JS runs: "}" ends a
            # statement with or without one, and a ";" put before ")" or "]" could never parse.
            if self.closers and self.line_start and self.parts[self.line_start - 1] == "\n":
                del self.parts[self.line_start - 1]
            self.parts.append("\n")
        self.content, self.pending, self.after_comment = False, "", False

    def emit(self, text: str, number: bool = False) -> None:
        if self.content and self.pending and (not self.tight or _apart(self.parts[-1][-1], text[0], self.number)):
            self.parts.append(self.pending)
        if not self.content:
            self.line_start, self.closers = len(self.parts), self.tight and text in _CLOSERS
        elif self.closers:
            self.closers = text in _CLOSERS or text in {";", ","}
        self.parts.append(text)
        self.content, self.pending, self.after_comment, self.number = True, "", False, number

    def text(self, ends_with_newline: bool) -> str:
        if self.content and ends_with_newline:
            self.parts.append("\n")
        return "".join(self.parts)


_CLOSERS = frozenset({"}", ")", "]"})  # a template's "}`…" is one lexeme, so it is never one of these
_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")
_OPERATOR_CHARS = frozenset("+-*/%&|^~!?:<>=.#@")


def _apart(before: str, after: str, number: bool) -> bool:
    """Whether a space between a JS lexeme ending in ``before`` and one starting with ``after`` must stay (day 27).
    It goes only where no two tokens can run together: next to a bracket, ";", ",", a quote or a backtick, and
    between a name and an operator. It stays between two names or numbers ("a in b"), two operator characters
    ("a - -b", "x < !--y"), between "." and a digit (". 5" is not ".5"), before "." or "#" after a name or a
    number ("1 .x", "1. in o"), and on either side of "/" (a regex literal's flags, "//" and "/*")."""
    if before == "/" or after == "/" or (before == "." and after.isdigit()):
        return True
    if before in _NAME_CHARS or number:
        return after in _NAME_CHARS or after in ".#"
    return before in _OPERATOR_CHARS and after in _OPERATOR_CHARS


# Day 41 (review of #637 r4): U+2028 and U+2029 end a line for JS as LF does (ASI, "//" comments), so each is a line
# break here too, and a block comment holding any line terminator becomes one. CR is never lexed: ``strip`` serves a
# file with one as written.
_JS = re.compile(r"""
 (?P<ws>[ \t]+)
|(?P<nl>[\n\u2028\u2029])
|(?P<line>//[^\n\u2028\u2029]*)
|(?P<block>/\*[\s\S]*?\*/)
|(?P<word>[A-Za-z_$][\w$]*)
|(?P<num>\.?[0-9][\w.]*)
|(?P<str>"(?:[^"\\\n]|\\[\s\S])*"|'(?:[^'\\\n]|\\[\s\S])*')
|(?P<tick>`)
|(?P<slash>/)
|(?P<punct>\+\+|--|[{}()\[\];,<>=!+\-*%&|^~?:.@\#])
""", re.X | re.ASCII)
_TEMPLATE = re.compile(r"(?:[^`\\$]|\\[\s\S]|\$(?!\{))*")
_REGEX = re.compile(r"/(?:[^/\\\[\n\u2028\u2029]|\\[^\n\u2028\u2029]"
                    r"|\[(?:[^\]\\\n\u2028\u2029]|\\[^\n\u2028\u2029])*\])+/([A-Za-z]*)")
_TERMINATOR = re.compile("[\n\r\u2028\u2029]")
# A "/" after one of these words starts a regex literal; after any other word or a value it divides.
_BEFORE_REGEX = {"return", "typeof", "instanceof", "in", "new", "delete", "void", "throw", "case", "do", "else",
                 "yield", "await"}
_CONTROL = {"if", "while", "for", "with"}  # a ")" closing their condition can be followed by a regex
# Review of #637 r5 (P1-a, r4's guard back): "yield" and "await" are names in some code ("var await = 4; await / 2")
# and operators in other code, so a "/" after either is not sure either way.
_EITHER = {"yield", "await"}


def strip_js(text: str) -> str:
    out, i, n = _Out(tight=True), 0, len(text)
    prev, prev_value = "", ""  # the last lexeme's kind ("word", "value", "punct") and text; "" at the start
    regex_after_paren: bool | None = False  # what the last ")" allows; None: not sure
    braces: list[str] = []  # "{" or "${" (a template substitution) for each open brace
    # for each open "(": whether it is a control statement's condition; None after "await", where it may be "for
    # await (", whose ")" a regex follows, or "await (x)", whose ")" a "/" divides (review of #637 r5, P1-b)
    parens: list[bool | None] = []
    while i < n:
        m = _JS.match(text, i)
        if not m:
            raise Unsure(f"character {text[i]!r} at {i}")
        kind, lexeme, i = m.lastgroup, m[0], m.end()
        if kind == "ws":
            out.space(lexeme)
        elif kind == "nl":
            out.newline()
        elif kind == "line":
            out.gap()
        elif kind == "block":
            out.newline() if _TERMINATOR.search(lexeme) else out.gap()
        elif kind == "word":
            word_is_name = prev_value in {".", "#"}
            out.emit(lexeme)
            prev, prev_value = ("value" if word_is_name or lexeme not in _BEFORE_REGEX | _CONTROL else "word"), lexeme
        elif kind in {"num", "str"}:
            out.emit(lexeme, number=kind == "num")
            prev, prev_value = "value", lexeme
        elif kind == "tick":
            i = _template(text, i - 1, out, braces)
            prev, prev_value = ("punct", "${") if text[i - 1] == "{" else ("value", "`")
        elif kind == "slash":
            if text.startswith("/*", i - 1):
                raise Unsure(f"unterminated comment at {i - 1}")
            if prev == "word" and prev_value in _EITHER:
                raise Unsure(f"'/' after {prev_value!r} at {i - 1}")
            if prev_value == ")" and regex_after_paren is None:
                raise Unsure(f"'/' after the ')' of 'await (' at {i - 1}")
            if prev == "value" and prev_value in {"of", "default", "extends"}:
                # Review (day 27): a regex may follow these, and each is also a name ("of / 2"), so neither reading
                # is sure; read as division, the regex's spaces would go (``for (m of /a b/.exec(s))``)
                raise Unsure(f"'/' after {prev_value!r} at {i - 1}")
            if prev == "word" or (prev == "punct" and prev_value not in {")", "]", "}", "++", "--"}) or not prev \
                    or (prev_value == ")" and regex_after_paren):
                r = _REGEX.match(text, i - 1)
                if not r or "v" in r[1]:
                    raise Unsure(f"regex literal at {i - 1}")
                out.emit(r[0])
                i, prev, prev_value = r.end(), "value", r[0]
            elif prev_value in {"}", "++", "--"}:
                raise Unsure(f"'/' after {prev_value!r} at {i - 1}")
            elif not out.content:
                # Review of #637 (r4, P1): JS reads division across a line break unless the line above can't go on
                # ("break", "continue", "let x", an import's "from" string, ...), and then it reads a regex. Rather
                # than list those, a line that starts with a dividing "/" serves the file as written.
                raise Unsure(f"'/' starting a line at {i - 1}")
            else:
                out.emit("/")
                prev, prev_value = "punct", "/"
        else:  # punct
            if (lexeme == "<" and text.startswith("<!--", i - 1)) or (
                    lexeme == "--" and not out.content and text.startswith("-->", i - 2)):
                raise Unsure(f"HTML-like comment at {i - 1}")
            if lexeme == "{":
                braces.append("{")
            elif lexeme == "}":
                if not braces:
                    raise Unsure(f"unbalanced '}}' at {i - 1}")
                if braces.pop() == "${":
                    i = _template(text, i - 1, out, braces)
                    prev, prev_value = ("punct", "${") if text[i - 1] == "{" else ("value", "`")
                    continue
            elif lexeme == "(":
                parens.append(None if prev == "word" and prev_value == "await" else
                              prev == "word" and prev_value in _CONTROL)
            elif lexeme == ")":
                if not parens:
                    raise Unsure(f"unbalanced ')' at {i - 1}")
                regex_after_paren = parens.pop()
            out.emit(lexeme)
            prev, prev_value = "punct", lexeme
    if braces or parens:
        raise Unsure("unbalanced brackets at the end")
    return out.text(text.endswith("\n"))


def _template(text: str, start: int, out: _Out, braces: list[str]) -> int:
    """A template literal's text, as written, from its "`" (or the "}" ending a substitution) to its closing "`" or
    the next "${"; returns the index after it."""
    m = _TEMPLATE.match(text, start + 1)
    end = m.end()
    if text.startswith("`", end):
        out.emit(text[start:end + 1])
        return end + 1
    if text.startswith("${", end):
        braces.append("${")
        out.emit(text[start:end + 2])
        return end + 2
    raise Unsure(f"unterminated template literal at {start}")


_CSS = re.compile(r"""
 (?P<ws>[ \t]+)
|(?P<nl>\n)
|(?P<block>/\*[\s\S]*?\*/)
|(?P<str>"(?:[^"\\\n]|\\[\s\S])*"|'(?:[^'\\\n]|\\[\s\S])*')
|(?P<esc>\\[^\n])
|(?P<ident>[\w-]+)
|(?P<other>[^\s"'\\\w-])
""", re.X)
_URL = re.compile(r"\([ \t]*(?:[^\"'()\\\s]|\\[^\n])*[ \t]*\)")
_QUOTED_URL = re.compile(r"\([ \t]*[\"']")
_CSS_SAFE = set("{};,()")  # a comment next to one of these can go without joining two tokens


def strip_css(text: str) -> str:
    out, i, n = _Out(), 0, len(text)
    while i < n:
        m = _CSS.match(text, i)
        if not m:
            raise Unsure(f"character {text[i]!r} at {i}")
        kind, lexeme, i = m.lastgroup, m[0], m.end()
        if kind == "ws":
            out.space(lexeme)
        elif kind == "nl":
            out.newline()
        elif kind == "block":
            # In CSS a comment isn't a space: "a/**/b" is two tokens, "a b" a descendant. Keep an empty one there.
            before = out.parts[-1][-1] if out.content and not out.pending else " "
            after = text[i] if i < n else " "
            if before.isspace() or after.isspace() or before in _CSS_SAFE or after in _CSS_SAFE:
                out.after_comment = bool(out.pending)
            else:
                out.emit("/**/")
        elif kind == "esc" and lexeme[1] in "0123456789abcdefABCDEF":
            raise Unsure(f"hex escape at {i - 2}")  # a space after one is part of it, and trailing spaces go
        elif kind == "other" and lexeme == "/" and text.startswith("/*", i - 1):
            raise Unsure(f"unterminated comment at {i - 1}")
        elif kind == "ident" and lexeme.lower() == "url" and text.startswith("(", i):
            if _QUOTED_URL.match(text, i):
                out.emit(lexeme)
                continue
            u = _URL.match(text, i)
            if not u:
                raise Unsure(f"url() at {i}")
            out.emit(lexeme + u[0])
            i = u.end()
        else:
            out.emit(lexeme)
    return out.text(text.endswith("\n"))


def strippable(name: str) -> bool:
    """The files the server strips: its own JS and CSS. Vendor files are already minified and keep their licence."""
    return name.endswith((".js", ".css")) and not name.startswith("vendor/") and "/vendor/" not in name


def strip(body: bytes, name: str) -> tuple[bytes, str | None]:
    """``body`` with comments and indentation out, for a ``.js`` or ``.css`` ``name``; with the reason, the original
    when the lexer isn't sure (or the file is neither)."""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return body, "not UTF-8"
    if "\r" in text or "\f" in text:
        return body, "carriage return or form feed"
    try:
        if name.endswith(".js"):
            return strip_js(text).encode(), None
        if name.endswith(".css"):
            return strip_css(text).encode(), None
    except Unsure as error:
        return body, str(error)
    return body, "not JS or CSS"
