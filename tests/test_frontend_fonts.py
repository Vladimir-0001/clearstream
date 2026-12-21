"""Frontend-perf round 5: the UI's own text never needs the 352 KB full Inter font.

Inter is split into four faces of one family (base.css): Latin (preloaded), Symbols (the UI's few glyphs past Latin,
fetched at idle by app.js), LatinExt (on demand) and the full font for the rare rest. These tests check that every
non-ASCII character the UI source renders is in Latin or Symbols, that the faces don't overlap (so a character is
never fetched from two files) and that each range lists only characters its file has. The cmap checks need
fontTools (not a project dependency); without it they skip, and the pinned ranges below still hold the contract.
See docs/FRONTEND-PERFORMANCE.md, "Round 5".
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.assets import Assets
from app.main import STATIC_DIR

FONTS = ("InterVariable", "InterLatin", "InterSymbols", "InterLatinExt")
# The subsets' ranges; their files have every character in them (checked below when fontTools is available).
SYMBOLS = "U+2190-2193, U+2212, U+221E, U+2713"
LATIN_EXT = "U+0100-0148, U+014A-017F, U+0218-021B, U+2122"
# Left out of the full font's range on purpose: the private use area and the invisible U+FEFF (a BOM in a title
# would otherwise fetch 352 KB to draw nothing).
NOT_FETCHED = set(range(0xE000, 0xF900)) | {0xFEFF}
REGENERATE = (
    "pyftsubset app/static/fonts/InterVariable.woff2 --unicodes='<range>' --text='o-<>' "
    "--layout-features='kern,liga,calt,ccmp,locl,mark,mkmk,cv11,ss01,tnum,case,frac,pnum,lnum,sups,numr,dnom' "
    "--flavor=woff2 --name-IDs='*' --notdef-outline --output-file=app/static/fonts/InterSymbols.woff2"
)


def parse_range(text: str) -> set[int]:
    points: set[int] = set()
    for token in (t.strip() for t in text.split(",")):
        start, _, end = token.removeprefix("U+").removeprefix("u+").partition("-")
        if "?" in start:
            first, last = int(start.replace("?", "0"), 16), int(start.replace("?", "F"), 16)
        else:
            first, last = int(start, 16), int(end or start, 16)
        points.update(range(first, last + 1))
    return points


def faces(css: str | None = None) -> dict[str, set[int] | None]:
    """{font file stem: its unicode-range code points, or None for a face without one (it covers everything)}."""
    css = css if css is not None else (STATIC_DIR / "base.css").read_text(encoding="utf-8")
    found: dict[str, set[int] | None] = {}
    for block in re.findall(r"@font-face\s*\{(.*?)\}", css, re.S):
        if '"Inter"' not in block:
            continue
        name = re.search(r"fonts/(\w+)\.woff2", block)[1]
        declared = re.search(r"unicode-range:\s*([^;]+);", block)
        found[name] = parse_range(declared[1]) if declared else None
    return found


def _strip_comment_lines(lines: list[str]) -> list[tuple[int, str]]:
    """Lines minus whole-line JS/CSS comments (a trailing comment is kept: stricter, never looser)."""
    kept, in_block = [], False
    for number, line in enumerate(lines, 1):
        bare = line.strip()
        if in_block:
            in_block = "*/" not in bare
            continue
        if bare.startswith("//"):
            continue
        if bare.startswith("/*"):
            in_block = "*/" not in bare
            continue
        kept.append((number, line))
    return kept


def ui_characters() -> dict[str, str]:
    """Each non-ASCII character the UI source can render → its first "file:line"."""
    seen: dict[str, str] = {}

    def add(text: str, where: str) -> None:
        for ch in text:
            if ord(ch) > 0x7F:
                seen.setdefault(ch, where)

    for name in ("app.js", "boot.js"):
        for number, line in _strip_comment_lines((STATIC_DIR / name).read_text(encoding="utf-8").splitlines()):
            line = re.sub(r"\\u\{([0-9a-fA-F]+)\}|\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1] or m[2], 16)), line)
            add(line, f"{name}:{number}")
    for name in ("styles.css", "base.css"):
        text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), (STATIC_DIR / name).read_text(encoding="utf-8"),
                      flags=re.S)
        for number, line in enumerate(text.splitlines(), 1):
            line = re.sub(r"\\([0-9a-fA-F]{1,6}) ?", lambda m: chr(int(m[1], 16)), line)
            add(line, f"{name}:{number}")
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m[0].count("\n"), (STATIC_DIR / "index.html").read_text(encoding="utf-8"),
                  flags=re.S)
    for number, line in enumerate(text.splitlines(), 1):
        add(html.unescape(line), f"index.html:{number}")
    return seen


def test_every_character_the_ui_renders_is_in_latin_or_symbols_never_the_full_font() -> None:
    declared = faces()
    small = declared["InterLatin"] | declared["InterSymbols"]
    chars = ui_characters()
    assert "\u2212" in chars and "\u2713" in chars  # the scan sees the player clock and the CSS-escaped menu check
    missing = {f"U+{ord(ch):04X} {ch!r} ({where})" for ch, where in chars.items() if ord(ch) not in small}
    assert not missing, (
        f"Not in InterLatin/InterSymbols, so it fetches the 352 KB InterVariable.woff2: {sorted(missing)}. Add it to "
        f"InterSymbols: {REGENERATE} with the new range, then update its unicode-range in base.css and SYMBOLS here.")


def test_faces_cover_disjoint_ranges_and_the_full_font_has_a_range() -> None:
    declared = faces()
    assert set(declared) == set(FONTS)
    assert all(points is not None for points in declared.values()), "a face without unicode-range is fetched for anything"
    names = list(declared)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            overlap = declared[a] & declared[b]
            assert not overlap, f"{a} and {b} both cover {sorted(hex(p) for p in overlap)[:8]}"
    assert declared["InterSymbols"] == parse_range(SYMBOLS)
    assert declared["InterLatinExt"] == parse_range(LATIN_EXT)
    # The full font stays the fallback for scripts the subsets don't have.
    assert {0x0391, 0x0416, 0x1EA0} <= declared["InterVariable"]  # Greek, Cyrillic, Vietnamese


def test_the_idle_warm_up_loads_only_the_symbols_face() -> None:
    source = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    calls = re.findall(r'document\.fonts\?\.load\("1em Inter", "([^"]+)"\)', source)
    assert len(calls) == 1
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), calls[0])
    declared = faces()
    for ch in text:
        holders = [name for name, points in declared.items() if ord(ch) in points]
        assert holders == ["InterSymbols"], (ch, holders)


def test_ranges_match_the_font_files() -> None:
    ttlib = pytest.importorskip("fontTools.ttLib", reason="fontTools is not a project dependency")
    try:
        cmaps = {name: set(ttlib.TTFont(STATIC_DIR / f"fonts/{name}.woff2").getBestCmap()) for name in FONTS}
    except ImportError:  # woff2 needs the brotli module
        pytest.skip("reading woff2 needs brotli")
    declared = faces()
    # Each subset has every character of its range, plus a few ASCII letters outside it (Latin's, never used from
    # this file) that FreeType's autohinter needs to hint the glyphs as it does in the full font.
    for name in ("InterSymbols", "InterLatinExt"):
        assert declared[name] <= cmaps[name], name
        assert {chr(p) for p in cmaps[name] - declared[name]} <= set("THEZOCQSLUfijkdbhxzroescpqgjyo-<>"), name
    assert cmaps["InterLatin"] <= declared["InterLatin"]
    expected = cmaps["InterVariable"] - declared["InterLatin"] - cmaps["InterSymbols"] - cmaps["InterLatinExt"] - NOT_FETCHED
    assert declared["InterVariable"] == expected, "InterVariable's unicode-range in base.css is out of date"
    # Nothing a subset draws differs from the full font's set: the subsets were cut from it.
    assert cmaps["InterSymbols"] | cmaps["InterLatinExt"] <= cmaps["InterVariable"]
    for name in ("InterSymbols", "InterLatinExt"):
        axes = [axis.axisTag for axis in ttlib.TTFont(STATIC_DIR / f"fonts/{name}.woff2")["fvar"].axes]
        assert axes == ["opsz", "wght"], name  # still variable: one file for every weight the UI uses


def test_new_fonts_are_versioned_immutable_and_not_preloaded(client: TestClient) -> None:
    assets = Assets(STATIC_DIR)
    css = client.get(assets.url("base.css")).text
    for name in FONTS:
        url = assets.url(f"fonts/{name}.woff2")
        assert re.search(r"\?v=[a-f0-9]{20}$", url) and url in css
        response = client.get(url, headers={"Accept-Encoding": "gzip, br"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert response.headers["content-type"] == "font/woff2"
        assert "content-encoding" not in response.headers
        assert int(response.headers["content-length"]) == (STATIC_DIR / f"fonts/{name}.woff2").stat().st_size
    assert (STATIC_DIR / "fonts/InterSymbols.woff2").stat().st_size < 8_000
    assert (STATIC_DIR / "fonts/InterLatinExt.woff2").stat().st_size < 40_000
    # The first screen needs Latin only; the shell preloads that one font, at its versioned URL.
    shell = client.get("/").text
    preloads = re.findall(r'<link rel="preload" href="([^"]+)" as="font"', shell)
    assert preloads == [assets.url("fonts/InterLatin.woff2")]


def test_range_parser() -> None:
    assert parse_range("U+0041-0043, U+2212") == {0x41, 0x42, 0x43, 0x2212}
    assert parse_range("U+4??") == set(range(0x400, 0x500))
    assert faces('@font-face { font-family: "Inter"; src: url("/static/fonts/X.woff2"); }') == {"X": None}


def test_the_ui_scan_reads_escapes_and_skips_comments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("app.js", "boot.js", "styles.css", "base.css", "index.html"):
        (tmp_path / name).write_text("", encoding="utf-8")
    (tmp_path / "app.js").write_text('// a “comment” ★\nconst a = "\\u2192 x", b = "·"; // trailing ✓\n', encoding="utf-8")
    (tmp_path / "styles.css").write_text('/* ★ */\n.x::before { content: "\\2713"; }\n', encoding="utf-8")
    (tmp_path / "index.html").write_text("<!-- ★ -->\n<p>&#x2212;1 &hellip;</p>\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "STATIC_DIR", tmp_path)
    found = ui_characters()
    assert set(found) == {"\u2192", "·", "✓", "\u2212", "…"}
    assert found["\u2192"] == "app.js:2" and found["✓"] == "app.js:2"


# Inter is the only product face. System UI and code stacks must work offline too.
FONT_FILES = {f"{stem}.woff2" for stem in FONTS}
SANS = {
    "inter", "ui-sans-serif", "system-ui", "-apple-system", "segoe ui", "roboto", "helvetica neue",
    "arial", "lg smart ui", "samsungone", "sans-serif",
}
FAMILIES = SANS | {"ui-monospace", "sfmono-regular", "menlo", "consolas", "monospace"}


def check_type(text: str, *, families: set[str] = FAMILIES) -> None:
    """Check declarations, including inline styles, SVG attributes and both shared stack tokens."""
    text = html.unescape(re.sub(r"/\*.*?\*/|<!--.*?-->", "", text, flags=re.S))
    text = re.sub(r"""\bstyle\s*=\s*(["'])(.*?)\1""", r"{\2}", text, flags=re.I | re.S)
    text = re.sub(r"""\b(?:font-family|face)\s*=\s*(["'])(.*?)\1""", r"{font-family:\2}", text, flags=re.I | re.S)
    for prop, value in re.findall(r"(?<![\w-])(font(?:-family)?|--font|--display)\s*:\s*([^;}]+)", text, re.I):
        stack = value.lower().split("!")[0].strip()
        if stack == "inherit":
            continue
        if prop.lower() == "font":
            # Strip the shorthand up to and including size and optional line height.
            stack = re.sub(r"^.*?(?:\b[\d.]+(?:px|rem|em|%)|clamp\([^)]+\))(?:\s*/\s*[\d.]+)?\s+", "", stack)
        # Unknown variables must fail too. Check their declarations before allowing a new token here.
        stack = stack.replace("var(--font)", "system-ui").replace("var(--display, sans-serif)", "sans-serif")
        for name in stack.split(","):
            assert name.strip().strip("\"'") in families, f"Unexpected typeface in {prop}: {value}"
    for file in re.findall(r"[\w.-]+\.(?:woff2?|ttf|otf)\b", text, re.I):
        assert file in FONT_FILES, file


def check_script_type(text: str) -> None:
    """Check literal JS writes and the CSS embedded in templates, inline styles and HTML."""
    # Normalize assignments, object keys and setProperty/setAttribute calls into CSS declarations.
    # Keep the entire quoted stack, including commas and quotes around individual family names.
    write = re.compile(r"""
        (?<![\w-])(?:
            (?P<key>fontFamily|font|cssText)\s*[:=]
          | ["'`](?P<quoted>font-?family|font|style)["'`]\s*(?:\]\s*=|[:,])
          | (?P<call>fonts\??\.load|new\s+FontFace)\s*\(
        )\s*(?P<quote>["'`])(?P<value>(?:\\.|(?!(?P=quote))[^\\])*)(?P=quote)
    """, re.I | re.X)

    def declaration(match: re.Match) -> str:
        key = (match["key"] or match["quoted"] or match["call"]).lower()
        value = re.sub(r"""\\(["'`])""", r"\1", match["value"])
        if key in {"style", "csstext"}:
            return "{" + value + "}"
        prop = "font" if key == "font" or key.endswith(".load") else "font-family"
        return f"{{{prop}:{value}}}"

    check_type(write.sub(declaration, text), families=SANS)


def test_static_typography_is_inter_with_system_fallbacks() -> None:
    root = Path(__file__).resolve().parents[1]
    for folder in ("app/static", "apps/tv-web/www", "apps/tv-web/launcher", "apps/desktop/src/shell", "deployment/demo/site"):
        for path in (root / folder).rglob("*"):
            if path.suffix.lower() in {".woff2", ".woff", ".ttf", ".otf"}:
                assert path.name in FONT_FILES, path
            script = folder in {"app/static", "apps/tv-web/www"} and path.suffix.lower() == ".js"
            if not script and path.suffix.lower() not in {".css", ".html"}:
                continue
            try:
                check = check_script_type if script else check_type
                check(path.read_text(encoding="utf-8"))
            except AssertionError as exc:
                pytest.fail(f"{path.relative_to(root)}: {exc}")


@pytest.mark.parametrize("source", [
    '@font-face { font-family: "Unapproved"; }',
    'h1 { font: 750 2rem/1.08 Georgia, serif }',
    ':root { --font: Inter, Example, sans-serif; }',
    '<style>h2 {font-family:var(--other)}</style>',
    '<b style="font-family: Another">Title</b>',
    '<text font-family="serif">Title</text>',
    '<link rel="preload" as="font" href="/static/fonts/Other.woff2">',
])
def test_type_guard_rejects_other_faces(source: str) -> None:
    with pytest.raises(AssertionError):
        check_type(source)


@pytest.mark.parametrize("source", [
    'node.style.fontFamily = "Georgia";',
    """node.style['font-family'] = '"Other", sans-serif';""",
    """Object.assign(node.style, {fontFamily: 'Inter, Other', color: 'red'});""",
    """const styles = {"font-family": "Other"};""",
    """node.style.setProperty('font-family', 'Other');""",
    """node.setAttribute("style", "font-family:Other");""",
    'sheet.replaceSync(`.hero {font-family: "Inter", Other;}`);',
    'node.style.fontFamily = `${family}, sans-serif`;',
    'node.style.font = "700 2rem Other";',
    'document.fonts?.load("750 48px Other");',
    'new FontFace("Other", data);',
    'node.style.fontFamily = "monospace";',
])
def test_script_type_rejects_unapproved_families(source: str) -> None:
    with pytest.raises(AssertionError):
        check_script_type(source)


def test_script_type_accepts_inter_and_system_ui() -> None:
    check_script_type("""
        node.style.fontFamily = '"Inter", system-ui';
        node.style.setProperty("font-family", "Inter, sans-serif");
        Object.assign(node.style, {fontFamily: "Inter", color: "white"});
        sheet.replaceSync(`.name {font-family:inherit;}`);
        node.setAttribute("style", "font-family: Inter, system-ui");
        node.style.cssText = 'font-family: "Segoe UI", sans-serif';
        document.fonts.load("700 1em Inter");
    """)
