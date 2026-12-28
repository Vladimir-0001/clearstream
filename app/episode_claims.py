"""One episode, one start: ready-ahead's next episode and smart Auto-get's nightly grab claim it here first.

Both check "already here or downloading?" (``watch.availability``), then search (up to two minutes), then add. Two
overlapping windows could each start the same episode, from two different copies (next-ready PR 2, the lead's 12-24
ask). So each claims the episode before it searches:

- a claim the other holds (searching right now, or added under ``HOLD`` seconds ago, longer than qBittorrent's
  one-second read cache) refuses it;
- ``since`` covers a check made earlier: smart Auto-get looks at a show once, then searches its episodes one by one,
  so it passes the time it looked and is refused an episode the other added after that.

In-process and in memory: the app runs one worker, and both services live in it. A restart forgets the claims, and
the downloads they guarded are then in qBittorrent for either check to see. Deliberately imports nothing from the
app, so the CI test map's import graph does not tie ready-ahead and smart Auto-get together.
"""

from __future__ import annotations

import time
from typing import Any

HOLD = 60.0  # seconds a claim outlives a successful add
KEEP = 6 * 3600.0  # seconds an add is remembered for ``since``: far longer than one look at a show

Key = tuple[str, int, int]  # (title id, season, episode)
FOREVER = float("inf")


def _claims(state: Any) -> dict[Key, tuple[str, float, float]]:
    """(owner, held until, added at) by episode; ``time.time()`` throughout, like the callers' ``since``."""
    claims = getattr(state, "_episode_claims", None)
    if claims is None:
        claims = {}
        state._episode_claims = claims
    return claims


def claim(state: Any, owner: str, title_id: str, season: int, episodes: list[int] | tuple[int, ...],
          since: float | None = None) -> bool:
    """Claim every episode for ``owner``, or none; the two owners are ready-ahead and smart. False when the other
    owner holds any of them, or added one at or after ``since``. Synchronous: the event loop runs one caller at a
    time."""
    claims, now = _claims(state), time.time()
    for e in episodes:
        c = claims.get((title_id, season, e))
        if c and c[0] != owner and (c[1] > now or (since is not None and c[2] >= since)):
            return False
    for e in episodes:
        c = claims.get((title_id, season, e))
        claims[(title_id, season, e)] = (owner, FOREVER, c[2] if c and c[0] == owner else -FOREVER)  # until ``release``
    return True


def release(state: Any, owner: str, title_id: str, season: int, episodes: list[int] | tuple[int, ...],
            added: bool) -> None:
    """End ``owner``'s claim: after an add it is held ``HOLD`` seconds more and remembered ``KEEP``; else gone."""
    claims, now = _claims(state), time.time()
    for e in episodes:
        k = (title_id, season, e)
        if (c := claims.get(k)) and c[0] == owner:
            if added:
                claims[k] = (owner, now + HOLD, now)
            elif c[2] > -FOREVER:
                claims[k] = (owner, 0.0, c[2])  # an earlier add is still remembered for ``since``
            else:
                del claims[k]
    for k in [k for k, c in claims.items() if c[1] <= now and c[2] < now - KEEP]:
        del claims[k]
