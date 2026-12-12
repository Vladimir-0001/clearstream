"""Day 34 (docs/IDLE.md): the idle screen's slides. One server answer for every screen that has an idle mode.

The sources are Cinemeta's popular lists (Browse), the account's recommendation slate, its Continue watching and its
My List. The tests pin what the owner will see (the label of each slide and its order), what must never show (an
adult title, a title with no wide art, another account's picks) and that a slow or failed source costs only its own
slides.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import idle, recommend
from app.entertainment import Title
from tests.test_accounts import create, member

ART = "https://images.metahub.space/background/medium/{}/img"
TINT = "112233-445566-778899-aabbcc"


def card(identity: str, name: str, kind: str = "movie", **extra: Any) -> dict[str, Any]:
    return {"id": identity, "kind": kind, "title": name, "year": "2024", "genres": ["Drama"], "backdrop": ART.format(identity),
            "poster": None, "logo": None, "tint": TINT, "description": "A story.", "rating": "7.0", "adult": False, **extra}


def page(*cards: dict[str, Any]) -> dict[str, Any]:
    return {"items": list(cards), "has_more": False}


class Wired:
    """The four sources, replaced by the test's own answers."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, client: TestClient) -> None:
        self.state = client.app.state.cs  # type: ignore[attr-defined]
        self.pages: dict[str, dict[str, Any]] = {"movie": page(), "series": page()}
        self.slate: dict[str, Any] = {"hero": None, "for_you": [], "explore": [], "personalized": True}
        self.watching: list[Any] = []
        self.sheets: dict[str, dict[str, Any]] = {}
        self.asked: list[tuple[str, str]] = []
        monkeypatch.setattr(self.state.entertainment, "browse", self.browse)
        monkeypatch.setattr(self.state.entertainment, "detail", self.detail)
        monkeypatch.setattr(recommend, "recommendations", self.recommendations)
        from app.routers import playback
        monkeypatch.setattr(playback, "_watching", self.continue_watching)

    async def browse(self, kind: str, genre: str, query: str, skip: int, account: str | None = None) -> dict[str, Any]:
        self.asked.append(("browse", kind))
        return self.pages[kind]

    async def detail(self, kind: str, identity: str, account: str | None = None) -> Title:
        self.asked.append(("detail", identity))
        if identity not in self.sheets:
            raise RuntimeError("no such sheet")
        return Title(**self.sheets[identity])

    async def recommendations(self, state: Any, username: str) -> dict[str, Any]:
        self.asked.append(("slate", username))
        return self.slate

    async def continue_watching(self, state: Any, username: str) -> tuple[list[Any], None]:
        self.asked.append(("continue", username))
        return self.watching, None

    def keep(self, username: str, *cards: dict[str, Any]) -> None:
        with self.state.db.connect() as conn:
            for n, c in enumerate(cards):
                conn.execute("INSERT INTO user_watchlist(username,title_id,kind,payload,added_at) VALUES(?,?,?,?,?)",
                             (username, c["id"], c["kind"], json.dumps(c), time.time() + n))


def watched(identity: str, kind: str = "movie", position: float = 600, duration: float = 6000, words: str = "") -> Any:
    return SimpleNamespace(display={"title_id": identity, "kind": kind}, position=position, duration=duration,
                           up_next={"words": words} if words else None)


def ask(client: TestClient) -> list[dict[str, Any]]:
    answer = client.get("/api/entertainment/idle")
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "private, no-store"
    return answer.json()["slides"]


def labels(slides: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(s["id"], s["label"]) for s in slides]


def test_every_source_has_its_label_and_the_order_rotates(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    wired = Wired(monkeypatch, authed)
    wired.pages["movie"] = page(card("tt1111111", "Film One"), card("tt2222222", "Film Two"))
    wired.pages["series"] = page(card("tt3333333", "Show One", "series"))
    wired.slate = {"hero": None, "for_you": [card("tt4444444", "Pick One"), card("tt5555555", "Pick Two")], "personalized": True}
    wired.keep("admin", card("tt6666666", "Saved One"))
    wired.sheets["tt7777777"] = card("tt7777777", "Half Watched")
    wired.watching = [watched("tt7777777", position=3000, duration=6000)]
    out = ask(authed)
    assert labels(out) == [
        ("tt7777777", "Pick up where you left off"), ("tt1111111", "#1 popular film"), ("tt4444444", "Recommended for you"),
        ("tt6666666", "On your list"), ("tt3333333", "#1 popular show"), ("tt2222222", "#2 popular film"), ("tt5555555", "Recommended for you")]
    assert [s["why"] for s in out[:5]] == ["continue", "popular", "recommended", "list", "popular"]
    assert out[0]["line"] == "50 min left"
    assert all(s["backdrop"].startswith("https://images.metahub.space/") for s in out)  # no new host
    assert out[1]["tint"] == TINT  # the poster's own four colours travel with the slide


def test_a_generic_slate_is_not_called_recommended_for_you(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    wired = Wired(monkeypatch, authed)
    wired.slate = {"hero": card("tt9999999", "Hero"), "for_you": [card("tt4444444", "Pick")], "personalized": False}
    assert labels(ask(authed)) == [("tt9999999", "Worth a look"), ("tt4444444", "Worth a look")]


def test_the_next_episode_says_what_it_is(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    wired = Wired(monkeypatch, authed)
    wired.sheets["tt7777777"] = card("tt7777777", "A Show", "series")
    wired.watching = [watched("tt7777777", "series", words="Season 2, episode 4")]
    out = ask(authed)
    assert (out[0]["label"], out[0]["line"]) == ("Up next", "Season 2, episode 4")
    wired.watching = [watched("tt7777777", position=5990, duration=6000)]
    assert ask(authed)[0]["line"] == "Less than a minute left"


def test_no_adult_title_and_nothing_without_wide_art_is_ever_a_slide(authed: TestClient,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    wired = Wired(monkeypatch, authed)
    wired.pages["movie"] = page(card("tt1111111", "Adult", adult=True), card("tt2222222", "No Art", backdrop=None), card("tt3333333", "Fine"))
    wired.slate = {"for_you": [card("tt4444444", "Adult Pick", adult=True)], "personalized": True}
    wired.keep("admin", card("tt5555555", "Adult Saved", adult=True))
    wired.sheets["tt6666666"] = card("tt6666666", "Adult Watched", adult=True)
    wired.sheets["tt7777777"] = card("tt7777777", "Fine Watched")
    wired.watching = [watched("tt6666666"), watched("tt7777777"), watched("tt8888888")]  # tt8: its sheet can't be had: not known safe
    out = ask(authed)
    assert [s["id"] for s in out] == ["tt7777777", "tt3333333"]


def test_a_sheet_that_says_adult_drops_a_popular_slide_and_gives_the_rest_their_logo(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    wired = Wired(monkeypatch, authed)
    wired.pages["movie"] = page(card("tt1111111", "Lists Say Fine"), card("tt2222222", "Has A Logo"))
    wired.sheets["tt1111111"] = card("tt1111111", "Lists Say Fine", adult=True)
    wired.sheets["tt2222222"] = card("tt2222222", "Has A Logo", logo="https://assets.fanart.tv/fanart/tt2222222/logo.png")
    out = ask(authed)
    assert [s["id"] for s in out] == ["tt2222222"] and out[0]["logo"].endswith("tt2222222/logo.png")


def test_a_bad_tint_never_reaches_the_screen() -> None:
    assert idle._slide(card("tt1111111", "X", tint="not-a-tint"), "popular", "L")["tint"] == ""  # type: ignore[index]
    assert idle._slide(card("tt1111111", "X", tint="red; background: url(//evil)"), "popular", "L")["tint"] == ""  # type: ignore[index]


def test_a_failed_or_slow_source_leaves_only_its_own_slides(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    wired = Wired(monkeypatch, authed)
    wired.pages["movie"] = page(card("tt1111111", "Film One"))
    wired.pages["series"] = page(card("tt3333333", "Show One", "series"))

    async def broken(state: Any, username: str, *, refresh: bool = False) -> dict[str, Any]:
        raise RuntimeError("upstream down")

    monkeypatch.setattr(recommend, "recommendations", broken)
    monkeypatch.setattr(idle, "WAIT", 1)
    from app.routers import playback

    async def slow(state: Any, username: str, reuse: float = 0.0) -> tuple[list[Any], None]:
        import asyncio
        await asyncio.sleep(4)
        return [], None

    monkeypatch.setattr(playback, "_watching", slow)
    started = time.monotonic()
    assert labels(ask(authed)) == [("tt1111111", "#1 popular film"), ("tt3333333", "#1 popular show")]
    assert round((time.monotonic() - started) * 1000) < 3_000  # the slow read cost its wait (1 s), not its whole 4 s


def test_an_account_sees_only_its_own_picks(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    wired = Wired(monkeypatch, authed)
    create(authed, "rowan")
    wired.keep("admin", card("tt6666666", "Admins Own"))
    wired.keep("rowan", card("tt7777777", "Brothers Own"))
    assert [s["id"] for s in ask(authed) if s["why"] == "list"] == ["tt6666666"]
    rowan = member(authed)
    assert [s["id"] for s in ask(rowan) if s["why"] == "list"] == ["tt7777777"]
    assert ("slate", "rowan") in wired.asked and ("continue", "rowan") in wired.asked  # asked by ITS name


def test_signed_out_gets_nothing(client: TestClient) -> None:
    assert client.get("/api/entertainment/idle").status_code in (401, 403)


def test_interleave_never_repeats_a_title_and_stops_at_the_cap() -> None:
    a = [{"id": f"a{i}"} for i in range(8)]
    b = [{"id": "a0"}, *({"id": f"b{i}"} for i in range(8))]
    out = idle.interleave([a, [], b])
    assert len(out) == idle.MAX_SLIDES and len({s["id"] for s in out}) == len(out)
    assert [s["id"] for s in out[:4]] == ["a0", "b0", "a1", "b1"]
