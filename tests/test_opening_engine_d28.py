"""Day 28's engine fixes that need no libtorrent (docs/OPENING-ENGINE.md "Day 28"): tracker and DHT names kept
resolved on a schedule (``warm``), and alert log lines built without the torrent's name (``logs``). The double
hand-over is in test_opening_engine.py; the real engine's side of all three in test_opening_engine_lt.py."""

from __future__ import annotations

from types import SimpleNamespace

from opening_engine import logs, warm
from opening_engine.trackers import load


def test_the_names_kept_resolved_are_every_curated_tracker_and_dht_router_once():
    names = warm.hosts(["udp://a.example:1337/announce", "udp://a.example:80/announce", "http://b.example/announce"])
    assert names == ["a.example", "b.example", "dht.libtorrent.org", "router.utorrent.com", "dht.transmissionbt.com",
                     "router.silotis.us"]
    shipped = warm.hosts(load(None), ())
    assert len(shipped) == 10 and "tracker.opentrackr.org" in shipped
    assert warm.hosts([], ()) == []  # DHT off (the kit, the tests): no router names


def test_the_warmer_looks_every_name_up_each_round_and_not_in_between():
    asked: list[tuple[float, str]] = []
    now = [1000.0]

    def resolve(name: str) -> None:
        asked.append((now[0], name))
        if name == "dead.example":
            raise OSError("no such host")

    w = warm.Warmer(["a.example", "dead.example"], resolve)
    assert w.tick(now[0]) == ["dead.example"]  # the first round at once (an engine just started)
    now[0] += warm.WARM_EVERY - 1
    assert w.tick(now[0]) == [] and len(asked) == 2  # not yet
    now[0] += 1
    w.tick(now[0])
    assert [n for t, n in asked if t == now[0]] == ["a.example", "dead.example"]
    assert w.failed == {"dead.example": 2}
    assert warm.WARM_EVERY < 1200  # under libtorrent's resolver cache, so a lookup is never cold for long


def _error(value: int, text: str) -> SimpleNamespace:
    return SimpleNamespace(value=lambda: value, message=lambda: text)


class tracker_error_alert:  # libtorrent's own alert type name, which the line reports
    """A stand-in with libtorrent's attributes; ``message()`` starts with the name, as libtorrent's does."""

    def __init__(self, name: str) -> None:
        self.error = _error(110, "timed out")
        self.times_in_row = 1
        self._name = name

    def tracker_url(self) -> str:
        return "udp://tracker.example:1337/announce"

    def message(self) -> str:
        return f'{self._name} (udp://tracker.example:1337/announce)[192.168.1.1:6882] v1 timed out "" (1)'


def test_an_alert_line_never_carries_the_torrents_name():
    line = logs.describe(tracker_error_alert("Family.Film.2026.1080p"))
    assert "Family.Film" not in line
    assert line == 'tracker_error_alert tracker=udp://tracker.example:1337 error="timed out" fails=1'
    other = logs.describe(SimpleNamespace(message=lambda: "Family.Film.2026 piece finished"))
    assert other == "SimpleNamespace" and "Family" not in other  # anything else: its type alone


def test_a_tracker_line_never_holds_its_passkey() -> None:
    """Merge desk review: the alert line logged a private tracker's whole announce URL, its path the member's passkey.
    Only the scheme, host and port are logged."""
    from opening_engine import logs

    class Alert:
        def tracker_url(self) -> str:
            return "https://tracker.example:8443/announce/3f2a9c7b0d1e4f5a6b7c8d9e0f1a2b3c?passkey=abc"

    line = logs.describe(type("tracker_error_alert", (Alert,), {})())
    assert "tracker=https://tracker.example:8443" in line and "3f2a9c" not in line and "passkey" not in line
