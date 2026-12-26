"""Offline Play and Follow regression checks on two independent sets of synthetic listings.

Run from clearstream-nas with PYTHONPATH=. The earlier generator collapsed
identical names. The expanded one counts each position in the product.
Both sets happen to contain 20,320 unsuitable listings.
"""

import argparse
from collections import Counter
from itertools import product

from app.follow import pick_release
from app.providers.base import SearchResult
from app.releases import Match, Target, build_release, group, match_release
from app.routers.entertainment import play_order


def original_rows():
    film = "Example Film"
    s = film + " 2026 1080p "
    gaps = (" | ", " / ", ", ", " · ", " : ", " — ", " and ", " ")
    brackets = ("[]", "［］", "()", "【】")
    for gap, b, feat in product(gaps, brackets, ("HI", "SDH", "CC", "Forced")):

        def box(x, pair=b):
            return pair[0] + x + pair[1]

        e = box("ENG")
        g = box("GER")
        ef = box("ENG " + feat)
        gf = box("GER " + feat)
        for dub, subs, reverse in product(
            ("AAC 2.0 / Dubbed ITA", "ITA Dubbed", "Audio: ITA", "[ITA AAC 2.0]"),
            (
                f"{e} {gf} Subs",
                f"{ef} Subs: {g} Subs",
                f"Subtitles: {gf}, {e} / Audio: AAC 2.0, AC3 5.1",
                f"Subtitles: {ef} and {g}",
                f"{e} {feat} Subs / {g} Subs",
                f"Subtitles: GER and ENG {feat} — AAC 2.0",
                f"Subtitles: {g} / {e} {feat}",
                f"{gf} {e} Subs — AAC 2.0",
                f"{e} Subs, {g} {feat} Subs",
                f"Subs: {g}, {e} {feat} / Audio: AAC 2.0, AC3 5.1",
                f"{e} {feat} / {g} {feat} Subs",
                f"Subtitles: GER {feat}, ENG {feat}",
            ),
            (0, 1),
        ):
            yield film, s + gap.join((subs, dub) if reverse else (dub, subs)), "Italian"
        for burn in ["Burnt-In", "Burnt‑In"]:
            for tag in (
                f"{burn} {box(feat)} Subtitles",
                f"{burn} {ef} Subtitles",
                box(f"{burn} English {feat} Subtitles"),
                f"{burn} {e} {box(feat)} Subtitles",
            ):
                yield film, s + "Dubbed ITA" + gap + tag, "burnITA"
            yield film, film + " " + box(f"{burn} English {feat} Subtitles") + gap + "2026 1080p", "burn"
        for desc in ("Audio: ENG, ITA", "Dual Audio ENG ITA", "ITA ENG AC3 5.1", "[ENG AAC] [ITA AAC]"):
            yield film, s + desc + gap + f"Subtitles: {gf}", "dual"
    for reg, gap, b, year in product(
        ["(US)", "( US )", "[ US ]", "（US）", "【US】", "US"],
        (" · ", " / ", " — ", ": ", ", ", " | ", " "),
        brackets,
        ["1990", "(1990)", "[1990]"],
    ):
        for field in ("Subtitles: ENG", "Audio: ENG", "AAC 2.0", "ENG SDH", "Subtitles: GER and ENG"):
            yield film, f"{film} {reg}{gap}{b[0]}{field}{b[1]} {year} 1080p", "year"

    for title, gap, field, yr in product(
        [
            "Example (Part One)",
            "Example [Side A]",
            "Example Film!",
            "Example Film?",
            "Example Film",
            "Example Film (Deluxe)",
        ],
        [" ", " · ", " — "],
        ["[Audio: ENG]", "[Subtitles: ENG]", "[ENG SDH]", "[AAC 2.0]"],
        ["1990", "(1990)"],
    ):
        yield title, title + gap + field + " " + yr + " 1080p", "year"
    for dub, gap, sub in product(
        [
            "ITA Dubbed",
            "Dubbed ITA",
            "Audio: ITA",
            "AAC Dubbed ITA",
            "[ITA Dubbed]",
            "[ITA AAC]",
            "[Audio: ITA]",
            "[ITA]",
            "ITA AAC 2.0",
        ],
        [" ", " / ", " | ", ", ", " — ", " · ", " and ", ": "],
        [
            "Subtitles: [ENG]",
            "Subtitles: [ENG] [GER]",
            "Subtitles: ENG / GER",
            "Subtitles: ENG, GER / Audio: AAC 2.0, AC3 5.1",
            "Subtitles: ENG [GER SDH]",
            "Subtitles: ENG [GER] Forced",
            "Subtitles: [ENG] / [GER] SDH",
            "Subtitles: [ENG] / [GER] CC",
            "Subtitles: ENG [HI], GER [SDH]",
            "Subtitles: [GER] SDH, [ENG]",
            "[ENG] Subs: [GER] Subs: [SPA] Subs",
            "GER Subs, ENG Subs",
            "[ENG] [GER] Subs, [SPA] Subs",
            "[ENG] [GER] Subs / [SPA] Subs",
            "[ENG,GER] Subs, [SPA] Subs",
            "[ENG] [GER] CC, [SPA] Subs",
            "[ENG] and [GER SDH] Subs",
            "[ENG] and [GER] Subs",
            "[ENG] and [GER] SDH Subs",
            "[ENG] Forced Subs, [GER] CC",
            "ENG SDH, GER CC",
            "Subtitles: ENG, GER and SPA",
            "Subtitles: GER, ENG / Audio: AAC",
            "Subtitles: [GER] [ENG] [AAC 2.0]",
            "[ENG] [GER] [SPA] Subs",
            "[ENG] [GER] Subs - AAC",
            "[ENG] / [GER] Subs",
            "ENG Subs / GER Subs",
            "Subs: ENG, Subs: GER",
            "Subs: GER, Subs: ENG",
            "Subs: [GER] / Subs: [ENG]",
            "[ENG] Subs and [GER] Subs",
            "[ENG CC] [GER] Subs, [SPA] Subs",
            "[ENG] Subs / [GER] [SDH]",
            "Subtitles: GER, ENG — Audio: AAC 2.0",
            "Subtitles: ENG, GER — Audio: AAC 2.0",
            "English (US) SDH",
            "[ENG] (US) Subs",
            "ENG Forced Only Subs",
            "English (US) Subtitles",
            "[ENG-US] Subs",
            "Subtitles: GER (DE), ENG (US)",
            "Subtitles: GER (DE) and ENG (US)",
        ],
    ):
        if dub == "[ITA]":
            continue
        for fields in [(dub, sub), (sub, dub)]:
            yield film, s + gap.join(fields), "Italian"
    for p, lang, header in product(
        ["Burnt-In", "Burnt‑In", "Burnt In", "Hard"],
        [
            "[English SDH]",
            "[English HI]",
            "[English (US)]",
            "English (US)",
            "English (US) SDH",
            "[ENG-US]",
            "[Forced]",
            "[HI]",
            "[English] [SDH]",
            "English Closed",
        ],
        ["Subtitles", "Subs", "Captions"],
    ):
        yield film, s + f"{p} {lang} {header}", "burn"
    for p, dub in product(
        [
            "Subtitles: ENG",
            "Subtitles: [GER]",
            "Subtitles: GER, ENG",
            "Subtitles: [ENG SDH]",
            "Subtitles: [GER] [ENG]",
            "[ENG] Subs",
            "[GER] [ENG] Subs",
            "ENG HI Subs",
            "[English HI] Subs, [GER] Subs",
        ],
        [
            "Audio: ENG, ITA",
            "Audio: ITA, ENG",
            "Dual Audio ENG ITA",
            "ITA ENG AC3 5.1",
            "ITA Dubbed [ENG AAC]",
            "[ITA] [ENG]",
            "[Audio: ITA / ENG]",
            "ENG ITA Dual Audio",
        ],
    ):
        for gap in (" ", " / ", " | ", ", ", " — "):
            for pair in [(p, dub), (dub, p)]:
                yield film, s + gap.join(pair), "dual"
    for audio, subs, join, rev in product(
        ["Audio: ENG", "[Audio: ENG]", "[ENG AAC]", "ENG AC3 5.1"],
        [
            "Subtitles: [ENG], [GER]",
            "Subtitles: [GER], [ENG]",
            "Subtitles: [ENG SDH], [GER]",
            "Subtitles: [GER], [SPA]",
            "[Subtitles: ENG, GER]",
            "Subtitles: ENG, GER",
            "Subtitles: [ENG] and [GER]",
            "Subtitles: [ENG] / [GER]",
        ],
        [" | ", " — ", ", "],
        (True, False),
    ):
        name = film + " 2026 1080p " + join.join((subs, audio) if rev else (audio, subs))
        yield film, name, "english"


def original():
    unique = {(title, name): kind for title, name, kind in original_rows()}
    for (title, name), kind in unique.items():
        yield title, name, kind


def expanded():
    t = "Show A"
    gaps = [" ", " / ", " | ", ", ", " — ", "; ", " · "]
    tracks = [
        "Dubbed ITA",
        "ITA Dubbed",
        "[ITA AAC]",
        "Audio: ITA",
        "[ITA]",
        "AAC Dubbed ITA",
        "[Audio: ITA]",
        "ITA AAC 2.0",
    ]
    tails = ["", " AAC 2.0", " / AC3", " [AAC 2.0]", " | Audio: AAC 2.0, AC3 5.1"]
    for title, field, gap, pre in product(
        [
            "Show A!",
            "Show A?",
            "Show A (Part One)",
            "Show A [Side B]",
            "Show A！",
            "Show A？",
            "Show A ( II )",
            "Show A [ II ]",
        ],
        ["[Audio: ENG]", "[Subs: ENG]", "[Subtitles: ENG and GER]", "[AAC 2.0]", "【Subtitles: ENG】"],
        gaps[:5],
        ["", "(US) ", "[US] ", "(US) · ", "（US） "],
    ):
        yield title, f"{title} {pre}{field}{gap}1990 1080p", "year"
    repeated = [
        "Subs: ENG, Subs: GER",
        "Subs: GER, Subs: ENG",
        "Subs: ENG / Captions: GER",
        "Subtitles: [ENG], Subs: [GER]",
        "Subs: GER and ENG, Subs: SPA",
    ]
    for tr, s, g, tail in product(tracks, repeated, gaps[:6], tails):
        yield t, f"{t} 2019 1080p {tr}{g}{s}{tail}", "dub"
    for tr, s, g, tail in product(
        tracks,
        [
            *repeated,
            "Subs: ENG",
            "[ENG] Subs, [GER] Subs",
            "Subtitles: [GER] SDH, [ENG]",
            "Subtitles: ENG, GER",
            "[ENG SDH] [GER] Subs",
        ],
        gaps[:6],
        tails,
    ):
        yield t, f"{t} 2019 1080p {s}{g}{tr}{tail}", "dub"
    for tr, lang, cap, g, rev in product(
        tracks,
        [
            "ENG (US)",
            "English (UK)",
            "ENG (CA)",
            "English (AU)",
            "[ENG-US]",
            "[ENG] (US)",
            "ENG Forced Only",
            "[English] Forced Only",
            "ENG-US",
            "ENG (GB)",
            "[English (US)]",
            "ENG (US) Forced Only",
        ],
        [
            "{} Subs",
            "{} Subtitles",
            "{} Captions",
            "Subtitles: {}",
            "Subs: {}",
            "Subs: GER, {}",
            "Subs: {}, GER",
            "{} SDH Subs",
            "{} HI Subs",
            "{} CC Subs",
        ],
        gaps[:6],
        range(2),
    ):
        pair = [tr, cap.format(lang)]
        yield t, f"{t} 2019 1080p " + g.join(pair[::-1] if rev else pair), "dub"
    for tag, lang, hd, style in product(
        ["Burnt-In", "Burnt‑In", "Burnt In", "Burned-In", "Hard", "Burnt.In"],
        [
            "[HI]",
            "[SDH]",
            "[CC]",
            "[Forced]",
            "English (US)",
            "[ENG-US]",
            "English",
            "ENG Forced Only",
            "[English HI]",
            "ENG (US)",
        ],
        ["Subs", "Captions", "Subtitles", "Subtitle", "Caption"],
        ["{}", "[{}]"],
    ):
        yield t, f"{t} 2019 1080p " + style.format(f"{tag} {lang} {hd}"), "burn"
    for region, cap, wrap, gap in product(
        ["", "(US) ", "( US ) ", "(US) · ", "[US] • ", "（ US ） "],
        [
            "Subtitles: GER and ENG",
            "ENG and GER Subs",
            "Captions: SPA and ENG",
            "Subs: GER and ENG and SPA",
            "Subtitles: GER and ENG SDH",
        ],
        ["[{}]", "【{}】", "({})", "[{}] [AAC 2.0]"],
        gaps[:5],
    ):
        yield t, f"{t} {region}{wrap.format(cap)}{gap}1990 1080p", "year"
    for tr, s, g, tail, rev in product(
        ["AAC Dubbed ITA", "DDP5.1 Dubbed ITA", "Audio: ITA", "[ITA AAC]", "ITA Dubbed"],
        [
            "[ENG] Subs",
            "Subs: ENG",
            "Subs: ENG, GER",
            "Subtitles: GER and ENG",
            "Subtitles: [ENG SDH]",
            "[ENG SDH] Subs",
            "[GER] [ENG] Subs",
            "[ENG/GER] Subs",
            "Subtitles: ENG, GER / Audio: AAC 2.0, AC3 5.1",
            "[ENG HI] [GER] Subs",
        ],
        gaps[:6],
        tails,
        range(2),
    ):
        yield t, f"{t} 2019 1080p " + g.join([s, tr] if rev else [tr, s]) + tail, "dub"
    for track, sub, g, rev in product(
        [
            "ITA ENG AC3 5.1",
            "ENG ITA Dual Audio",
            "Dual Audio ENG ITA",
            "[ITA] [ENG]",
            "[Audio: ITA / ENG]",
            "Audio: ITA / ENG",
            "Audio: ENG, ITA",
            "[ITA AAC] [ENG AAC]",
            "ITA Dubbed [ENG AAC]",
            "Audio: ITA, ENG",
            "[Audio: ENG] [Audio: ITA]",
        ],
        [
            "[ENG] Subs",
            "[GER] [ENG] Subs",
            "ENG HI Subs",
            "[English HI] Subs, [GER] Subs",
            "Subtitles: ENG",
            "Subtitles: [GER]",
            "Subs: GER, Subs: SPA",
            "[GER] Subs",
        ],
        gaps,
        range(2),
    ):
        fields = g.join([sub, track] if rev else [track, sub])
        # This generated bilingual candidate is also produced with the
        # opposite expectation in the original 2,016-case pytest. Score
        # both interpretations and insist on manual selection.
        kind = "conflict" if fields == "[ITA] " + "[ENG] [GER] Subs" else "dual"
        yield t, f"{t} 2019 1080p " + fields, kind
    for track, sub, g, rev in product(
        ["Audio: ENG", "[Audio: ENG]", "[ENG AAC]", "ENG AC3 5.1"],
        [
            "Subtitles: [ENG], [GER]",
            "Subtitles: [GER] and [ENG]",
            "Subtitles: [GER], [SPA]",
            "Subtitles: [GER SDH] [SPA]",
            "Subs: [ENG] and [GER]",
            "Subtitles: [GER], [ENG], [SPA]",
        ],
        gaps[:4],
        range(2),
    ):
        yield t, f"{t} 2019 1080p " + g.join([sub, track] if rev else [track, sub]), "english"
    for s, g in product(
        [
            "Subtitles: ENG",
            "Subs: [GER]",
            "Subtitles: GER and ENG",
            "Subtitles: [GER SDH]",
            "Subtitles: [ENG HI]",
            "Subtitles: SPA, GER",
            "Captions: ENG",
            "Subtitles: [ENG]",
        ],
        gaps[:6],
    ):
        yield t, f"{t} 2019 1080p {s}{g}[ITA] [ENG]", "ambiguous"


def listing(target, name, seeds):
    match = match_release(name, target, imdb_id=target.imdb_id)
    if not isinstance(match, Match):
        raise ValueError(f"Unexpected rejection of {name!r}: {match.category}")
    row = SearchResult(
        id=str(seeds),
        provider="test",
        provider_name="test",
        title=name,
        license_name="test",
        license_caveat="test",
        torrent_url="fixture",
        seeders=seeds,
        size_bytes=2**30,
    )
    return build_release(row, match)


def check(label, rows, year):
    counts = Counter()
    failures = Counter()
    examples = {}
    clean = {}
    for title, name, kind in rows:
        target = Target("movie", "tt0000001", title, year, "United States")
        if title not in clean:
            clean[title] = listing(target, f"{title} {year} 1080p WEB-DL H264 AC3", 12)
        marked = listing(target, name, 100)
        allowed = kind in {"dual", "english", "ambiguous"}
        category = kind if allowed or kind == "conflict" else "unsuitable"
        counts[category] += 1
        if kind == "conflict":
            print(name, "bilingual control expects automatic, caption control requires manual")
            counts["dual"] += 1
        if kind == "dual" and "Italian" not in marked["languages"]:
            counts["Italian label omitted"] += 1
        for reverse in (False, True):
            candidate, plain = marked.copy(), clean[title].copy()
            pair = [plain, candidate] if reverse else [candidate, plain]
            found = {"choices": group(pair, country=target.country, language="English", prefer="seeders"), "packs": []}
            play = play_order(found)
            follow = pick_release(found, "1080", None, country=target.country)
            if allowed:
                ok = bool(play) and play[0] == candidate and follow == candidate and candidate["english"]
            else:
                ok = play == [plain] and follow == plain
            if not ok:
                failures[category] += 1
                examples.setdefault(category, name)
                break
    expected = {
        "unsuitable": 20320,
        "dual": 1232,
        "english": 192,
        "ambiguous": 48 if label == "expanded" else 0,
        "conflict": int(label == "expanded"),
    }
    for key, total in expected.items():
        if counts[key] != total:
            raise ValueError(f"{label} {key}: expected {total}, got {counts[key]}")
    print(label, dict(counts), "selection failures", dict(failures), "examples", examples)
    return sum(failures.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", choices=("original", "expanded", "both"), default="both")
    choice = parser.parse_args().matrix
    failed = 0
    if choice != "expanded":
        failed += check("original", original(), "2026")
    if choice != "original":
        failed += check("expanded", expanded(), "2019")
    raise SystemExit(int(bool(failed)))
