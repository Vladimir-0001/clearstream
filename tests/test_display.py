"""Library files are shown by their catalog title and episode, not their file names."""

from __future__ import annotations

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from tests.conftest import Upstream

SITA = {"id": "tt1172203", "imdb_id": "tt1172203", "type": "movie", "name": "Sita Sings the Blues",
        "releaseInfo": "2008", "background": "https://images.metahub.space/background/medium/tt1172203/img"}
LARKSPUR = {"id": "tt8100002", "imdb_id": "tt8100002", "type": "series", "name": "Larkspur", "releaseInfo": "2018–2023",
         "videos": [{"season": 1, "episode": 1, "title": "Part One: First Light"},
                    {"season": 1, "episode": 2, "title": "Part Two: Hold On"}]}
SKALVAN = {"id": "tt8100012", "imdb_id": "tt8100012", "type": "movie", "name": "Skälvan", "releaseInfo": "1929"}


def catalog(upstream: Upstream) -> None:
    def search(kind: str, query: str, metas: list[dict[str, object]]) -> None:
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={query}.json"] = (
            lambda r: httpx.Response(200, json={"metas": metas}))

    for kind, meta in (("movie", SITA), ("series", LARKSPUR), ("movie", SKALVAN)):
        upstream.routes[f"v3-cinemeta.strem.io/meta/{kind}/{meta['id']}.json"] = (
            lambda r, meta=meta: httpx.Response(200, json={"meta": meta}))
    search("movie", "Sita Sings the Blues", [SITA])
    search("series", "Larkspur", [LARKSPUR])
    # Skälvan's file says 1922; the catalog lists the 1929 re-release and a year-less stub.
    search("movie", "Skalvan", [SKALVAN, {"id": "tt8100013", "imdb_id": "tt8100013", "type": "movie", "name": "Skälvan"}])


def ids_by_name(authed: TestClient) -> dict[str, int]:
    return {Path(m["rel_path"]).name: m["id"] for m in authed.get("/api/media", params={"page_size": 100}).json()["items"]}


def test_player_and_continue_watching_use_catalog_names(authed: TestClient, upstream: Upstream, media_root: Path) -> None:
    catalog(upstream)
    (media_root / "Larkspur").mkdir()
    (media_root / "Larkspur" / "Larkspur.S01E02.720p.WEB.H264-GROUP.mkv").write_bytes(b"\x00" * 64)
    (media_root / "Skalvan (1922) Criterion (1080p BluRay x265 10bit Reelsmith).mkv").write_bytes(b"\x00" * 64)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    ids = ids_by_name(authed)

    sita = authed.get(f"/api/media/{ids['Sita.Sings.the.Blues.mp4']}/display").json()
    assert (sita["title"], sita["subtitle"], sita["title_id"]) == ("Sita Sings the Blues", "2008", "tt1172203")
    assert sita["backdrop"].startswith("https://images.metahub.space/")

    larkspur = authed.get(f"/api/media/{ids['Larkspur.S01E02.720p.WEB.H264-GROUP.mkv']}/display").json()
    assert (larkspur["title"], larkspur["subtitle"]) == ("Larkspur", "S1 E2 · Part Two: Hold On")  # day 15: one form
    assert (larkspur["season"], larkspur["episode"], larkspur["title_id"]) == (1, 2, larkspur["title_id"]) and larkspur["title_id"]

    skalvan = authed.get(f"/api/media/{ids['Skalvan (1922) Criterion (1080p BluRay x265 10bit Reelsmith).mkv']}/display").json()
    assert (skalvan["title"], skalvan["subtitle"]) == ("Skälvan", "1922")

    media_id = ids["Larkspur.S01E02.720p.WEB.H264-GROUP.mkv"]
    assert authed.put(f"/api/playback/{media_id}", json={"position": 300, "duration": 1800}).status_code in (200, 204)
    resume = authed.get("/api/playback").json()
    assert resume[0]["display"]["title"] == "Larkspur" and resume[0]["display"]["subtitle"].startswith("S1 E2")


def test_unknown_files_keep_a_cleaned_name(authed: TestClient, media_root: Path) -> None:
    (media_root / "Some.Home.Video.2019.1080p.x264-GRP.mkv").write_bytes(b"\x00" * 64)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    media_id = ids_by_name(authed)["Some.Home.Video.2019.1080p.x264-GRP.mkv"]
    shown = authed.get(f"/api/media/{media_id}/display").json()
    assert (shown["title"], shown["subtitle"], shown["title_id"]) == ("Some Home Video", "2019", None)
