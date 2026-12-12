"""Day 34 (docs/STREAMING.md "Day 34: search in 2 s"): a typed search answers SEARCH_GRACE after the first indexer
with results instead of waiting for the slowest (1337x held every search to 14-20 s), and the slow indexer's answer is
kept for the same search again, per member (PT-88b). One typed search per person; one late answer per indexer."""

from __future__ import annotations

import asyncio
import contextlib
import time

import httpx

import app.providers.catalog as catalog
from app.providers.catalog import ASKING, CatalogConfig, CatalogProvider

URL = "http://index.example/api/v2.0/indexers/all/results/torznab"


def indexers_xml(names: list[tuple[str, str]]) -> str:
    body = "".join(
        f'<indexer id="{mid}" configured="true"><title>{title}</title>'
        f'<caps><searching><search available="yes" supportedParams="q"/></searching></caps></indexer>'
        for mid, title in names
    )
    return f"<indexers>{body}</indexers>"


def feed(*items: tuple[str, int, str]) -> str:
    body = "".join(
        f'<item><title>{name}</title><guid>{name}</guid><torznab:attr name="seeders" value="{seeders}"/>'
        f'<torznab:attr name="infohash" value="{infohash}"/></item>'
        for name, seeders, infohash in items
    )
    return f'<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{body}</channel></rss>'


class Upstream:
    """Event-gated fake Torznab aggregate: fast answers at once; slow members wait on per-query/shared Events."""

    def __init__(
        self,
        *,
        fast_empty: bool = False,
        members: list[tuple[str, str]] | None = None,
        slow_ids: set[str] | None = None,
    ) -> None:
        self.fast_empty = fast_empty
        self.members = members or [("fast", "Fast"), ("slow", "Slow")]
        self.slow_ids = slow_ids if slow_ids is not None else {"slow"}
        self.asked: list[tuple[str, str]] = []
        self.finished: list[tuple[str, str]] = []
        self.cut: list[tuple[str, str]] = []
        self._release: dict[tuple[str, str], asyncio.Event] = {}
        self._started: dict[tuple[str, str], asyncio.Event] = {}
        self._done: dict[tuple[str, str], asyncio.Event] = {}

    def release_event(self, member: str, q: str) -> asyncio.Event:
        return self._release.setdefault((member, q), asyncio.Event())

    def started_event(self, member: str, q: str) -> asyncio.Event:
        return self._started.setdefault((member, q), asyncio.Event())

    def done_event(self, member: str, q: str) -> asyncio.Event:
        return self._done.setdefault((member, q), asyncio.Event())

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.params.get("t") == "indexers":
            return httpx.Response(200, text=indexers_xml(self.members))
        member = request.url.path.split("/indexers/")[1].split("/")[0]
        q = request.url.params.get("q") or ""
        self.asked.append((member, q))
        self.started_event(member, q).set()
        if member in self.slow_ids:
            try:
                await self.release_event(member, q).wait()
            except asyncio.CancelledError:
                self.cut.append((member, q))
                self.done_event(member, q).set()
                raise
            self.finished.append((member, q))
            self.done_event(member, q).set()
            idx = [m for m, _ in self.members].index(member)
            return httpx.Response(200, text=feed((f"{q} {member} copy", 50 + idx, f"{idx:02x}" * 20)))
        self.finished.append((member, q))
        self.done_event(member, q).set()
        return httpx.Response(200, text=feed() if self.fast_empty else feed((f"{q} fast copy", 10, "a" * 40)))


def fast_settings(monkeypatch, grace: float = 0.05, cap: float = 5.0) -> None:
    monkeypatch.setattr(catalog, "SEARCH_GRACE", grace, raising=False)
    monkeypatch.setattr(catalog, "SEARCH_SECONDS", cap)


async def timed(provider: CatalogProvider, q: str):
    started = time.monotonic()
    page = await provider.search(q, media_type=None, page=1, page_size=24)
    return page, time.monotonic() - started


def test_search_answers_a_grace_after_the_first_results_and_keeps_the_slow_answer(monkeypatch) -> None:
    fast_settings(monkeypatch)
    upstream = Upstream()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            first, first_s = await timed(provider, "sintel")
            upstream.release_event("slow", "sintel").set()
            await asyncio.wait_for(upstream.done_event("slow", "sintel").wait(), 5.0)
            again, again_s = await timed(provider, "sintel")
            await provider.close()
            return first, first_s, again, again_s

    first, first_s, again, again_s = asyncio.run(run())
    assert first_s < 1.0, first_s  # returned at grace while slow was still gated
    assert [r.title for r in first.results] == ["sintel fast copy"]
    assert first.notes == ["Slow is slower to answer; searching again in a minute includes what it finds."]
    assert again_s < 0.2, again_s
    assert [r.title for r in again.results] == ["sintel slow copy", "sintel fast copy"]  # most seeded first
    assert again.notes == []
    assert upstream.asked.count(("slow", "sintel")) == 1  # the same search again took the kept answer
    assert upstream.cut == []


def test_search_with_nothing_found_yet_waits_for_the_slow_indexer(monkeypatch) -> None:
    fast_settings(monkeypatch, grace=0.0)
    upstream = Upstream(fast_empty=True)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            task = asyncio.ensure_future(provider.search("charade", media_type=None, page=1, page_size=24))
            await asyncio.wait_for(upstream.started_event("slow", "charade").wait(), 5.0)
            await asyncio.wait_for(upstream.done_event("fast", "charade").wait(), 5.0)
            for _ in range(5):
                await asyncio.sleep(0)  # yield past grace=0.0: empty fast answer must NOT cut off slow
            assert not task.done(), "an empty first answer is no reason to stop looking"
            upstream.release_event("slow", "charade").set()
            page = await asyncio.wait_for(task, 5.0)
            await provider.close()
            return page

    page = asyncio.run(run())
    assert [r.title for r in page.results] == ["charade slow copy"] and page.notes == []


def test_only_one_late_answer_per_indexer_runs_on(monkeypatch) -> None:
    """A burst of different searches must not queue a slow indexer's fetches at the aggregate (lead, day 34)."""
    fast_settings(monkeypatch)
    upstream = Upstream()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            ASKING.set("alice")
            first, _ = await timed(provider, "nosferatu")
            ASKING.set("bob")
            second, _ = await timed(provider, "metropolis")
            await asyncio.wait_for(upstream.done_event("slow", "metropolis").wait(), 5.0)
            upstream.release_event("slow", "nosferatu").set()
            await asyncio.wait_for(upstream.done_event("slow", "nosferatu").wait(), 5.0)
            await provider.close()
            return first, second

    first, second = asyncio.run(run())
    assert first.notes == ["Slow is slower to answer; searching again in a minute includes what it finds."]
    assert second.notes == ["1 of 2 indexers didn’t answer in time; results from the others are shown."]
    assert upstream.cut == [("slow", "metropolis")]
    assert ("slow", "nosferatu") in upstream.finished


def test_a_new_search_by_the_same_person_stops_the_previous_one(monkeypatch) -> None:
    fast_settings(monkeypatch)
    upstream = Upstream(fast_empty=True)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            ASKING.set("alice")
            earlier = asyncio.ensure_future(provider.search("the kid", media_type=None, page=1, page_size=24))
            await asyncio.wait_for(upstream.started_event("slow", "the kid").wait(), 5.0)
            later_task = asyncio.ensure_future(provider.search("safety last", media_type=None, page=1, page_size=24))
            await asyncio.wait_for(upstream.done_event("slow", "the kid").wait(), 5.0)
            await asyncio.wait_for(upstream.started_event("slow", "safety last").wait(), 5.0)
            upstream.release_event("slow", "safety last").set()
            later = await asyncio.wait_for(later_task, 5.0)
            await asyncio.gather(earlier, return_exceptions=True)
            await provider.close()
            return later

    later = asyncio.run(run())
    assert ("slow", "the kid") in upstream.cut  # the person moved on: their earlier query stopped
    assert [r.title for r in later.results] == ["safety last slow copy"]


def test_a_new_search_by_the_same_person_stops_their_previous_late_fetch(monkeypatch) -> None:
    """Moving on to a new search cancels even a late background fetch from that same person, freeing the slot."""
    fast_settings(monkeypatch)
    upstream = Upstream()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            ASKING.set("alice")
            first, _ = await timed(provider, "nosferatu")
            second, _ = await timed(provider, "metropolis")
            await asyncio.wait_for(upstream.done_event("slow", "nosferatu").wait(), 5.0)
            upstream.release_event("slow", "metropolis").set()
            await asyncio.wait_for(upstream.done_event("slow", "metropolis").wait(), 5.0)
            await provider.close()
            return first, second

    first, second = asyncio.run(run())
    assert first.notes == ["Slow is slower to answer; searching again in a minute includes what it finds."]
    assert second.notes == ["Slow is slower to answer; searching again in a minute includes what it finds."]
    assert ("slow", "nosferatu") in upstream.cut
    assert ("slow", "metropolis") in upstream.finished


def test_b_identical_search_never_takes_a_s_late_answer(monkeypatch) -> None:
    """PT-88b: a member's kept answers are its own; another member's same search asks the indexer itself and
    never evicts A's kept answer even with LATE_MEMBER shrunk to one search (2 indexers)."""
    fast_settings(monkeypatch)
    monkeypatch.setattr(catalog, "LATE_MEMBER", 2, raising=False)
    upstream = Upstream()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            ASKING.set("alice")
            await timed(provider, "his girl friday")
            upstream.release_event("slow", "his girl friday").set()
            await asyncio.wait_for(upstream.done_event("slow", "his girl friday").wait(), 5.0)
            # Reset gates for bob's independent fetch
            upstream.release_event("slow", "his girl friday").clear()
            upstream.done_event("slow", "his girl friday").clear()
            ASKING.set("bob")
            page_b, _ = await timed(provider, "his girl friday")
            upstream.release_event("slow", "his girl friday").set()
            await asyncio.wait_for(upstream.done_event("slow", "his girl friday").wait(), 5.0)
            ASKING.set("alice")
            page_a, a_s = await timed(provider, "his girl friday")
            await provider.close()
            return page_b, page_a, a_s

    page_b, page_a, a_s = asyncio.run(run())
    assert upstream.asked.count(("slow", "his girl friday")) == 2
    assert [r.title for r in page_b.results] == ["his girl friday fast copy"]  # B's own search, not A's kept answer
    assert a_s < 0.2 and "his girl friday slow copy" in [r.title for r in page_a.results]  # B never evicted A's answer


def test_caller_cancel_mid_wait_cancels_non_kept_tasks(monkeypatch) -> None:
    """#480 review bug 1: cancelling _search_members mid-wait cancels pending non-kept tasks instead of leaking them."""
    fast_settings(monkeypatch)
    upstream = Upstream(fast_empty=True)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            ASKING.set("alice")
            task = asyncio.ensure_future(provider.search("midwait", media_type=None, page=1, page_size=24))
            await asyncio.wait_for(upstream.started_event("slow", "midwait").wait(), 5.0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await asyncio.wait_for(upstream.done_event("slow", "midwait").wait(), 5.0)
            return list(provider._typed)

    remaining = asyncio.run(run())
    assert ("slow", "midwait") in upstream.cut
    assert all(k[1] != "slow" for k in remaining)


def test_close_drains_running_late_tasks(monkeypatch) -> None:
    """#480 review bug 1: CatalogProvider.close() cancels and drains detached late background tasks before shutdown."""
    fast_settings(monkeypatch)
    upstream = Upstream()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            ASKING.set("alice")
            await timed(provider, "draining")
            assert len(provider._typed) == 2
            await provider.close()
            await asyncio.wait_for(upstream.done_event("slow", "draining").wait(), 5.0)
            return len(provider._typed)

    assert asyncio.run(run()) == 0
    assert ("slow", "draining") in upstream.cut


def test_trim_typed_never_evicts_running_tasks_when_members_exceed_late_member(monkeypatch) -> None:
    """#480 review bug 2: an aggregate with more members than LATE_MEMBER must not evict still-running tasks."""
    fast_settings(monkeypatch)
    monkeypatch.setattr(catalog, "LATE_MEMBER", 2, raising=False)
    members = [("m1", "M1"), ("m2", "M2"), ("m3", "M3"), ("m4", "M4")]
    upstream = Upstream(members=members, slow_ids={"m1", "m2", "m3", "m4"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            ASKING.set("alice")
            task = asyncio.ensure_future(provider.search("wide", media_type=None, page=1, page_size=24))
            for mid, _ in members:
                await asyncio.wait_for(upstream.started_event(mid, "wide").wait(), 5.0)
            tracked_while_running = len(provider._typed)
            for mid, _ in members:
                upstream.release_event(mid, "wide").set()
            page = await asyncio.wait_for(task, 5.0)
            await provider.close()
            return tracked_while_running, page

    tracked_while_running, page = asyncio.run(run())
    assert tracked_while_running == 4, "running tasks must not be evicted mid-loop when len(members) > LATE_MEMBER"
    assert len(page.results) == 4
