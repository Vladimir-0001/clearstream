"""Day 37 round 5 (the desk's security review of #512 r4, Minor 1): the opening engine's adopt answering no for sure
(409: another copy of the name is held; 404: gone) placed nothing, so its placement record goes; no answer (a 5xx) may
have adopted it, so the record stays. The layer is called directly (the press after it adds the same hash afresh)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.routers import torrents
from tests.test_d27_greedy import film  # noqa: F401 - film: a fixture
from tests.test_d28_greedy_engine import _layer, fake_qbit, make_client, opening  # noqa: F401 - fixtures
from tests.test_d37_r4_engine import _engine_warm


@pytest.mark.parametrize(("status", "kept"), [(409, False), (404, False), (503, True)])
def test_an_engine_adoption_refused_for_sure_holds_no_name(film, fake_qbit, opening, monkeypatch,  # noqa: F811
                                                           status: int, kept: bool) -> None:
    client = film.client
    _release, digest = _engine_warm(client, opening, fake_qbit.name)
    layer = _layer(client)
    (warm,) = [w for w in layer._warms.values() if w.info_hash == digest]
    route = opening._route

    def answer(method: str, path: str, body: dict[str, Any], files: list[bytes]) -> httpx.Response:
        if path == "/api/v2/clearstream/adopt":
            return httpx.Response(status, json={"detail": "another copy of the same name is held"})
        return route(method, path, body, files)

    monkeypatch.setattr(opening, "_route", answer)
    assert client.portal.call(layer._adopt, warm) is False
    assert (digest in torrents._placement(client.app.state.cs).placed) is kept
