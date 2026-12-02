"""Continue watching lists a title only after a meaningful watch; short plays keep their resume point."""

from app.routers.playback import CONTINUE_AFTER


def test_short_plays_stay_out_of_continue_watching(authed):
    authed.app.state.cs.indexer.scan()
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")
    for position, listed in ((10, False), (CONTINUE_AFTER - 1, False), (CONTINUE_AFTER + 30, True)):
        assert authed.put(f"/api/playback/{item['id']}", json={"position": position, "duration": 5400}).status_code == 204
        rows = authed.get("/api/playback").json()
        assert bool(rows) is listed, position
        assert authed.get(f"/api/playback/{item['id']}").json()["position"] == position  # resume point kept


def test_home_and_library_agree_on_continue_watching(authed):
    """Home listed a title after 120 s and the Library after 5 s (audit 2026-11-17)."""
    authed.app.state.cs.indexer.scan()
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")

    def listed() -> tuple[bool, bool]:
        home = any(r["media"]["id"] == item["id"] for r in authed.get("/api/playback").json())
        groups = authed.get("/api/library", params={"status": "watching"}).json()["items"]
        library = any(g["resume"]["media"]["id"] == item["id"] for g in groups)
        return home, library

    for position, expected in ((60, False), (CONTINUE_AFTER + 30, True), (5300, False)):
        assert authed.put(f"/api/playback/{item['id']}", json={"position": position, "duration": 5400}).status_code == 204
        assert listed() == (expected, expected), position


def test_hiding_from_continue_watching_can_be_undone(authed):
    authed.app.state.cs.indexer.scan()
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")
    path = f"/api/playback/{item['id']}"
    assert authed.put(path, json={"position": CONTINUE_AFTER + 60, "duration": 5400}).status_code == 204
    assert authed.delete(path).status_code == 204
    assert authed.get("/api/playback").json() == []
    assert authed.get(path).json()["position"] == CONTINUE_AFTER + 60  # hidden, not forgotten: the copy says so
    assert authed.post(f"{path}/restore").status_code == 204
    assert [r["media"]["id"] for r in authed.get("/api/playback").json()] == [item["id"]]
