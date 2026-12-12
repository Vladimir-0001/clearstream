"""Round 13 (docs/PLAY-NOW.md "Round 13: a typo still finds the library copy"): a search a letter off, its article
left out or an accent missing found the catalog's title but not the family's own copy, so it looked as if the NAS
didn't have it. The library's search (``/api/library?q=``) and the box's "In your library" group now read names as
the catalog's search does."""

from __future__ import annotations

import pytest

from app.entertainment import name_has, near_name
from app.titleindex import TitleIndex
from tests.test_d24_suggest import _title
try:
    from tests.test_library import seed_show
except ImportError:  # public export: private test tooling, see private_only.txt
    seed_show = None


@pytest.mark.parametrize(("typed", "name"), [
    ("matrx", "The Matrix"), ("the matirx", "The Matrix"), ("shogun", "Shōgun"), ("amelie", "Amélie"),
    ("breaking bda", "Breaking Bad"), ("the offcie", "The Office"), ("sucession", "Succession"), ("larkspr", "Larkspur"),
])
def test_r13_a_typo_finds_the_name(typed: str, name: str) -> None:
    assert near_name(typed, name)


@pytest.mark.parametrize(("typed", "name"), [
    ("harry", "Larkspur"), ("lost", "Last"), ("star trek", "Star Wars"), ("zqxjvwpk", "Larkspur"), ("bq", "Larkspur"),
])
def test_r13_a_different_name_is_not_a_typo(typed: str, name: str) -> None:
    assert not near_name(typed, name)


def test_r13_name_has_reads_accents_the_article_and_punctuation() -> None:
    assert name_has("shogun", "Shōgun") and name_has("the matrix", "Matrix") and name_has("spiderman", "Spider-Man")
    assert not name_has("matrx", "The Matrix")


def test_r13_the_library_search_forgives_a_typo_only_when_nothing_holds_the_name(authed, media_root) -> None:
    seed_show(authed, media_root)  # "Example", three files
    total = lambda q: authed.get("/api/library", params={"q": q}).json()["total"]  # noqa: E731
    assert total("Example") == 1
    assert total("Exmaple") == 1, "before: 0, the family's own copy missing for a swapped pair of letters"
    assert total("exampel") == 1
    assert total("éxample") == 1, "before: 0, an accent typed"
    assert total("Xylophone") == 0, "nothing near: nothing"


def test_r13_the_box_offers_your_own_copy_a_typo_away() -> None:
    index = TitleIndex(None)
    index.library([_title("tt0133093", "The Matrix", "1999")])
    assert [e.title for e in index.suggest("matrix")["library"]] == ["The Matrix"]
    assert [e.title for e in index.suggest("the matirx")["library"]] == ["The Matrix"], "before: no library row"
    assert index.suggest("harry")["library"] == []


def test_r13_each_download_names_the_title_it_belongs_to(authed, fake_qbit) -> None:
    """Round 13 (docs/DOWNLOADS.md "Round 13: one row per title"): the server says which title a download belongs to
    (its words), so Downloads lays a season's episodes, or a film grabbed twice, out as one row."""
    from tests.test_downloads_round2 import put, rows

    put(fake_qbit, "1" * 40, name="Larkspur.S01E01.720p.WEB")
    put(fake_qbit, "2" * 40, name="Larkspur.S01E02.1080p.WEB")
    put(fake_qbit, "3" * 40, name="Larkspur.1x03.720p")
    put(fake_qbit, "4" * 40, name="The.General.1926.1080p")
    found = rows(authed)
    assert [found[c * 40]["title"] for c in "123"] == ["Larkspur · S1 E1", "Larkspur · S1 E2", "Larkspur · S1 E3"]
    assert {found[c * 40]["group"] for c in "123"} == {"Larkspur"}
    assert found["4" * 40]["group"] == found["4" * 40]["title"] == "The General (1926)"
