"""The title sheet is serialized and gzipped once per catalog version of the title (round-2 perf audit)."""

from __future__ import annotations

import gzip
import json
import time

import httpx
from fastapi.testclient import TestClient

from app.entertainment import Title

SERIES = "tt0903747"


def big_series(upstream) -> None:
    videos = [{"season": s, "episode": e, "title": f"Episode {e}", "released": "2008-01-20T00:00:00.000Z",
               "overview": "A chemistry teacher " * 60} for s in range(1, 9) for e in range(1, 61)]
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{SERIES}.json"] = lambda _r: httpx.Response(
        200, json={"meta": {"id": SERIES, "imdb_id": SERIES, "name": "Breaking Bad", "type": "series",
                            "year": "2008-2013", "videos": videos}})


def test_title_sheet_bytes_are_reused_until_the_title_changes(authed: TestClient, upstream, monkeypatch) -> None:
    big_series(upstream)
    dumps: list[int] = []
    original = Title.model_dump_json

    def counting(self, *args, **kwargs):
        dumps.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Title, "model_dump_json", counting)
    url = f"/api/entertainment/title/series/{SERIES}"
    timings = []
    bodies = []
    for _ in range(5):
        started = time.perf_counter()
        response = authed.get(url, headers={"Accept-Encoding": "gzip"})
        timings.append(time.perf_counter() - started)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.headers["content-encoding"] == "gzip"
        bodies.append(response.content)  # httpx has already gunzipped it
        if len(timings) == 2:
            # The catalog hands out a freshly parsed Title on the fetch and on the first read of its new cache
            # row; from then on it is the same object, so nothing is serialized again.
            dumps.clear()
    assert dumps == []
    body = json.loads(bodies[0])
    assert all(b == bodies[0] for b in bodies)
    assert body["id"] == SERIES and len(body["episodes"]) == 480
    assert len(bodies[0]) > 400_000  # the size class the audit measured (648 KB)
    # Same JSON FastAPI's response_model produced before.
    assert body == Title.model_validate(body).model_dump(mode="json")
    plain = authed.get(url, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.content == bodies[0]
    assert dumps == []
    print(f"title sheet {len(bodies[0])} B: first {timings[0]*1000:.1f} ms, then {min(timings[2:])*1000:.1f} ms")


def test_a_changed_title_is_serialized_again(authed: TestClient, upstream) -> None:
    big_series(upstream)
    url = f"/api/entertainment/title/series/{SERIES}"
    first = authed.get(url).json()
    state = authed.app.state.cs
    bodies = state._title_bodies["admin"]  # the admin's own serialized sheets (PT-88)
    bodies[("series", SERIES)][0] = object()  # as if the catalog had refetched the title
    bodies[("series", SERIES)][1] = b'{"stale": true}'
    assert authed.get(url).json() == first
    gz = bodies[("series", SERIES)][2]
    assert gz is not None and json.loads(gzip.decompress(gz)) == first
