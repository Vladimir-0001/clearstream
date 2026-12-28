"""#130 (docs/PLAY-NOW.md "#130: a name spelled as it sounds"): a child typed a show the way it sounds and the title,
ready in the library, never showed: a misspelling more than a letter off ("blooey" for a name spelled "bluey") is no
typo to ``typo_of``. The box's "In your library" group and the Library's search now also find a library title that
sounds like what was typed, but never above a title that has exactly the name typed. Names here are made up."""

from __future__ import annotations

import pytest

from app import entertainment, titleindex
from app.entertainment import near_name, sounds_like, typo_of
from app.titleindex import TitleIndex
from tests.test_d24_suggest import _title


@pytest.mark.parametrize(("typed", "name"), [
    ("gluey", "Glooey"), ("glooee", "Glooey"), ("fantom nite", "The Phantom Knight"), ("fone booth", "Phone Booth"),
    ("2 fast", "Two Fast"), ("seven", "7"), ("nineteen eighty four", "1984"), ("kwik silver", "Quick Silver"),
    ("rite of passage", "Write of Passage"),
])
def test_130_a_name_spelled_as_it_sounds_is_found(typed: str, name: str) -> None:
    assert sounds_like(typed, name)


def test_130_before_no_typo_reached_it() -> None:
    """Fails before: the misspelling is more than a letter off and under NEAR_NAME alike."""
    assert not near_name("gluey", "Glooey") and not typo_of("gluey", "Glooey")


@pytest.mark.parametrize(("typed", "name"), [
    ("harry", "Larkspur"), ("lost", "Last"), ("star trek", "Star Wars"), ("glu", "Glooey"), ("gluey dog", "Glooey"),
    ("hall", "Hill"), ("the cat", "The Cot"), ("fantom", "Fathom"), ("zqxjvwpk", "Larkspur"),
])
def test_130_a_different_name_does_not_sound_like_it(typed: str, name: str) -> None:
    """A one-word name sounds the same or not at all; a short query, another word count or another first sound: no."""
    assert not sounds_like(typed, name)


def test_130_the_box_offers_your_own_copy_as_it_sounds() -> None:
    index = TitleIndex(None)
    index.library([_title("tt0000101", "Glooey", "2018", "series")])
    assert [e.title for e in index.suggest("gluey")["library"]] == ["Glooey"], "before: no library row"
    assert [e.title for e in index.suggest("glooey")["library"]] == ["Glooey"]
    assert index.suggest("harry")["library"] == []


def test_130_the_search_is_kept_nowhere() -> None:
    """Only titles' spoken forms are cached across requests; what was typed is read once per search and dropped."""
    index = TitleIndex(None)
    index.library([_title("tt0000101", "Glooey", "2018", "series")])
    entertainment._title_aloud.cache_clear()
    index.suggest("gluey")
    index.suggest("kwik silver fone booth")
    assert entertainment._title_aloud.cache_info().currsize == 1, "the one library title, no search"


def test_130_a_title_named_exactly_as_typed_keeps_the_top() -> None:
    """A catalog title with exactly the typed name: no sound-alike of a library title goes above it."""
    index = TitleIndex(None)
    index.library([_title("tt0000101", "Glooey", "2018", "series")])
    index.learn([_title("tt0000102", "Gluey", "2020", "movie", popularity=1)])
    found = index.suggest("gluey")
    assert found["library"] == [] and [e.title for e in found["movie"]] == ["Gluey"]
    assert index.names("Gluey") and index.names("gluey") and not index.names("gluee")


def test_130_a_typo_still_comes_first_from_the_old_path() -> None:
    """Round 13's typo fallback is unchanged, even when a catalog title has the typed name."""
    index = TitleIndex(None)
    index.library([_title("tt0133093", "The Matrix", "1999")])
    index.learn([_title("tt0000103", "Matirx", "2020")])
    assert [e.title for e in index.suggest("the matirx")["library"]] == ["The Matrix"]


def _own(client, media_root, name: str):
    (media_root / name).write_bytes(b"video")
    state = client.app.state.cs
    state.indexer.scan()
    return state


def _total(client, q: str, **params: str) -> int:
    return client.get("/api/library", params={"q": q, **params}).json()["total"]


def test_130_the_library_search_finds_a_name_as_it_sounds_unless_a_title_has_it(authed, media_root) -> None:
    state = _own(authed, media_root, "Glooey.2018.1080p.mkv")
    page = {"catalog": "1"}  # the search page's library group (app.js librarySearchPath)
    assert _total(authed, "Glooey", **page) == 1
    assert _total(authed, "gluey", **page) == 1, "before: 0, the family's own copy missing for a name typed as it sounds"
    assert _total(authed, "harry", **page) == 0, "nothing near: nothing"
    titleindex.of(state).learn([_title("tt0000102", "Gluey", "2020", popularity=1)])
    assert _total(authed, "gluey", **page) == 0, "a known title named exactly so: the library group would go above it"


def test_130_the_library_tab_and_quick_play_always_find_it(authed, media_root) -> None:
    """Review round 1: only the search page lists catalog rows. The Library tab (no flag) and Quick Play (typing=1)
    show only the library, so a Browse page that taught the index "Gluey" must not hide the family's Glooey there."""
    state = _own(authed, media_root, "Glooey.2018.1080p.mkv")
    assert _total(authed, "Glooey") == 1  # the app starts its index on its loop (learn needs one)
    titleindex.of(state).learn([_title("tt0000102", "Gluey", "2020", popularity=1)])
    assert _total(authed, "gluey") == 1, "the Library tab: fails on 910866581 (0)"
    assert _total(authed, "gluey", typing="1", page_size="48") == 1, "Quick Play: fails on 910866581 (0)"
    assert _total(authed, "gluey", catalog="1") == 0, "the search page still holds it back"


def test_130_a_title_corrected_during_the_build_keeps_the_library_tabs_answer(authed, media_root, monkeypatch) -> None:
    """Review round 2: a title corrected while the Library tab's answer is built builds it again (``collection`` called
    directly). That retry must keep the request's own ``catalog`` (none here), not FastAPI's ``Query(False)`` default,
    which is truthy and held the family's Glooey back behind a Browse page's "Gluey"."""
    from app import titlepick
    from app.routers import playback

    state = _own(authed, media_root, "Glooey.2018.1080p.mkv")
    assert _total(authed, "Glooey") == 1  # the app starts its index on its loop (learn needs one)
    titleindex.of(state).learn([_title("tt0000102", "Gluey", "2020", popularity=1)])
    real = playback.still_account
    retries: list[int] = []

    async def corrected_meanwhile(*args, **kwargs):  # the last check before the build is kept: a title changed
        if not retries:
            retries.append(titlepick.generation())
            monkeypatch.setattr(titlepick, "_state", titlepick._State(generation=titlepick.generation() + 1))
        return await real(*args, **kwargs)

    monkeypatch.setattr(playback, "still_account", corrected_meanwhile)
    assert _total(authed, "gluey") == 1, "the Library tab after a retry: fails on c2cbefc09 (0)"
    assert retries, "the build was not retried"
    retries.clear()
    assert _total(authed, "gluey", catalog="1") == 0, "the search page's retry still holds it back"
    assert retries


def test_130_a_title_a_person_cannot_see_holds_nothing_back() -> None:
    """Review round 1: an R-rated "Gluey" a kid never sees must not hide the kid's own Glooey (``keep``, as owns)."""
    index = TitleIndex(None)
    index.library([_title("tt0000101", "Glooey", "2018", "series")])
    index.learn([_title("tt0000102", "Gluey", "2020", "movie", popularity=1)])
    kid = lambda identity: identity != "tt0000102"  # noqa: E731
    assert index.names("gluey") and index.names("gluey", keep=lambda _identity: True)
    assert not index.names("gluey", keep=kid), "fails on 910866581: names took no keep"


def test_130_the_search_page_passes_the_persons_keep(authed, media_root, monkeypatch) -> None:
    """The route asks ``names`` with the person's ``keep`` (ratings.keeper), and only on the search page's request.
    Ratings are stood in for (a restricted person whose keeper hides Gluey); tests/test_ratings_* cover real levels."""
    from app import ratings

    state = _own(authed, media_root, "Glooey.2018.1080p.mkv")
    assert _total(authed, "Glooey") == 1  # the app starts its index on its loop (learn needs one)
    titleindex.of(state).learn([_title("tt0000102", "Gluey", "2020", popularity=1)])
    hide = lambda identity: identity != "tt0000102"  # noqa: E731
    asked: list[object] = []
    names = TitleIndex.names

    def spy(self, query, keep=None):
        asked.append(keep)
        return names(self, query, keep)
    monkeypatch.setattr(TitleIndex, "names", spy)
    monkeypatch.setattr(ratings, "restricted", lambda *_args: True)
    monkeypatch.setattr(ratings, "keeper", lambda *_args: hide)
    monkeypatch.setattr(ratings, "allowed", lambda *_args: True)
    _total(authed, "gluey")
    _total(authed, "gluey", typing="1")
    assert asked == [], "the Library tab and Quick Play never hold a sound-alike back"
    _total(authed, "gluey", catalog="1")
    assert asked == [hide], "the search page asks with the person's keep (fails on 910866581: no keep)"


@pytest.mark.parametrize(("typed", "name"), [
    ("Слово", "Привет"), ("Λόγος", "Γεια"), ("שלום", "תודה"), ("七人の侍", "東京物語"), ("____", "Привет"),
    ("Привет друг", "Слово мир"), ("odds", "Łódź"),
])
def test_130_a_word_without_latin_letters_sounds_like_no_other(typed: str, name: str) -> None:
    """Fails before the review fix: such a word has no sound (""), and "" matched every other such one-word name. A
    word with a letter folding leaves outside a-z ("łodz") is read the same way (#962 round 1: it sounded like "odds")."""
    assert not sounds_like(typed, name)


def test_130_a_non_latin_search_finds_no_unrelated_library_title(authed, media_root) -> None:
    """The review's route: a household's one-word Cyrillic title, an unrelated Cyrillic word searched."""
    _own(authed, media_root, "Привет.2018.1080p.mkv")
    total = lambda q: authed.get("/api/library", params={"q": q}).json()["total"]  # noqa: E731
    assert total("Привет") == 1
    assert total("Слово") == 0, "before the fix: 1"
    index = TitleIndex(None)
    index.library([_title("tt0000104", "Привет", "2018")])
    assert index.suggest("Слово")["library"] == [], "before the fix: the unrelated title under In your library"
