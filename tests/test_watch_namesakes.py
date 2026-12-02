"""The namesake verdict is kept per title (round 4, docs/GET-AND-PLAY.md "Round 4").

``ReleaseFinder._ambiguous`` searched the catalog and read every same-name title's details on each first lookup
of a title: up to 1.5 s for "Hollowmere" or "Arrival". The verdict is now kept for a day per (kind, id), but never
when a failure decided it."""

from __future__ import annotations

import asyncio

import pytest

from app import watch
from app.entertainment import Title
from app.providers import ProviderError
from app.watch import ReleaseFinder

HOLLOWMERE = Title(id="tt8100007", kind="movie", title="Hollowmere", year="2019", popularity=50.0)


class Catalog:
    """Cinemeta stand-in: "Hollowmere" has a notable namesake (1982) and an obscure one."""

    def __init__(self) -> None:
        self.browses = 0
        self.details = 0
        self.browse_fails = False
        self.detail_fails: set[str] = set()
        self.page_errors: list[str] = []
        self.popularity = {"tt8100008": 10.0, "tt9999999": 0.0}

    async def browse(self, kind, query, genre, skip, sort="default", disambiguate=False, respell=True,
                     account=None):  # EntertainmentCatalog.browse's signature
        self.browses += 1
        if self.browse_fails:
            raise ProviderError("Movie catalog is unavailable")
        return {"items": [{"id": HOLLOWMERE.id, "title": "Hollowmere", "year": "2019"},
                          {"id": "tt8100008", "title": "Hollowmere", "year": "1982"},
                          {"id": "tt9999999", "title": "Hollowmere", "year": "2004"}], "errors": self.page_errors}

    async def detail(self, kind, identity, account=None):
        self.details += 1
        if identity in self.detail_fails:
            raise ProviderError("timed out")
        return Title(id=identity, kind=kind, title="Hollowmere", year="1982", popularity=self.popularity[identity])


def _finder() -> tuple[ReleaseFinder, Catalog]:
    finder = ReleaseFinder.__new__(ReleaseFinder)  # only the catalog is needed
    finder.catalog = catalog = Catalog()
    return finder, catalog


def test_a_namesake_verdict_is_kept_for_a_day(monkeypatch) -> None:
    finder, catalog = _finder()
    assert asyncio.run(finder._ambiguous(HOLLOWMERE)) is True
    assert (catalog.browses, catalog.details) == (1, 2)
    assert asyncio.run(finder._ambiguous(HOLLOWMERE)) is True  # the second lookup asks nothing
    assert (catalog.browses, catalog.details) == (1, 2)
    unique = Title(id="tt8100012", kind="movie", title="Skälvan", year="1922")
    assert asyncio.run(finder._ambiguous(unique)) is False  # a clean "no namesake" is kept too
    assert asyncio.run(finder._ambiguous(unique)) is False and catalog.browses == 2
    series = HOLLOWMERE.model_copy(update={"kind": "series"})
    asyncio.run(finder._ambiguous(series))
    assert catalog.browses == 3  # kept per (kind, id)
    real = watch.time.time
    monkeypatch.setattr(watch.time, "time", lambda: real() + watch.NAMESAKE_SECONDS + 1)
    assert asyncio.run(finder._ambiguous(HOLLOWMERE)) is True and catalog.browses == 4  # a day later: asked again


@pytest.mark.parametrize("failure", ["browse", "detail", "partial page"])
def test_a_verdict_a_failure_decided_is_never_kept(failure: str) -> None:
    finder, catalog = _finder()
    if failure == "browse":
        catalog.browse_fails = True  # lenient this once (False)
        expected = False
    elif failure == "detail":
        catalog.popularity["tt8100008"] = 0.0  # no notable namesake known...
        catalog.detail_fails = {"tt9999999"}  # ...and one unknown: strict this once (True)
        expected = True
    else:
        catalog.page_errors = ["Some titles could not be loaded. Try again shortly."]
        catalog.popularity["tt8100008"] = 0.0
        expected = False
    assert asyncio.run(finder._ambiguous(HOLLOWMERE)) is expected
    assert asyncio.run(finder._ambiguous(HOLLOWMERE)) is expected
    assert catalog.browses == 2  # asked again: not kept
    # Once the catalog answers in full, that verdict is kept.
    catalog.browse_fails, catalog.detail_fails, catalog.page_errors = False, set(), []
    asyncio.run(finder._ambiguous(HOLLOWMERE))
    asyncio.run(finder._ambiguous(HOLLOWMERE))
    assert catalog.browses == 3


def test_a_known_notable_namesake_is_kept_even_when_another_one_failed() -> None:
    finder, catalog = _finder()
    catalog.detail_fails = {"tt9999999"}  # the obscure one fails; the notable one already decides
    assert asyncio.run(finder._ambiguous(HOLLOWMERE)) is True
    assert asyncio.run(finder._ambiguous(HOLLOWMERE)) is True and catalog.browses == 1
