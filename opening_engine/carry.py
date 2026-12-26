"""What ``Engine.info()`` reports while a capped warm's peak is carried across an in-place adopt (docs/OPENING-ENGINE.md
"Riptide Neon v2 audit: dlspeed_carried"). No libtorrent here, so the formula is tested everywhere
(``tests/test_riptide_neon_audit.py::test_the_carry_formula_through_the_apps_fast_tier`` and its neighbours).

For WARM_SPEED_GRACE after the adopt, the engine reports the warm's peak (libtorrent's smoothed rate lags a swarm that
sends again by seconds, and the app's moderate tier would snap to 24 MiB on it). The peak is "dlspeed_carried", kept
out of the app's fast tier, until the swarm's own bytes say what it sends.

#511 follow-up (measured on the Jetson, docs/GET-AND-PLAY.md "Riptide Neon r4"): ``total_payload_download`` moves in
clusters, one every 0.5 s (libtorrent's tick), each spread over 10-80 ms of updates; the first cluster lands right at
the adopt and holds 0.26-1.0 MB that was already on its way (a burst, not a rate). So the engine notes each cluster as
it sees the counter move (``Ticks.note``, from its own tick, 0.1 s while an opening is gated, and from ``info()``), and
the rate is the bytes after the first sending cluster over the time from its start to the last one's (``Ticks.rate``):
the adopt's burst cluster is left out, so neither the burst nor a lead-in after it counts, and the first sending
cluster's own bytes (part of a tick) are left out too.

What ``reading`` reports during the grace, while libtorrent's own rate is under the peak:

- no rate yet (one cluster or none) or every peer choking us: the peak, carried (moderate tier, never fast);
- a rate under CARRY_SHARE of the peak: the peak, carried (a mixed swarm of choked seeds and one slow peer);
- a rate of at least CARRY_MATCH of the peak: the peak, current. The swarm sends what the warm did, within the
  0.5 s clusters' noise; reporting its own noisy rate would flip the fast tier from poll to poll;
- in between: that rate, current (r5: no longer raised to libtorrent's, which lags a swarm that falls).

r5 (docs/GET-AND-PLAY.md "Riptide r5"): one span after the burst was not evidence. A lump in the second cluster (a
choked seed's allowed-fast pieces, a remote first wave, a split burst) read as the peak, and spans timed by when the
engine saw them read fast at 1.0-1.6x the film's bitrate. So ``Ticks.rate`` now needs four sending clusters and is the
lowest of the last three spans and the whole run from the first sending cluster (three clusters were fooled by a remote
first wave over two ticks); the newest cluster is left out while it
is younger than CARRY_YOUNG (a read inside a tick's 10-80 ms spread sees only part of it); a counter still for
CARRY_STALL reads 0. After the grace, for CARRY_TRACK s from the adopt, ``after_grace`` keeps libtorrent's smoothed
rate (3-5 s behind the swarm) between the counter's lowest and highest recent rate: a swarm that falls loses the fast
tier within a poll, and one that catches up never dips under what it sends. A stalled counter reads 0 there too, also
before the three sending clusters the bounds need (the grace can end early, on libtorrent's own rate).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

WARM_SPEED_GRACE = 4.0  # s: carry the warm's recent active download rate across a capped adopt while peers stay live
CARRY_SHARE = 0.5  # a rate under this share of the peak stays carried (moderate, never fast)
CARRY_MATCH = 0.8  # a rate at least this share of the peak reports the peak itself as current
CARRY_CLUSTER_GAP = 0.2  # s: counter moves closer than this are one libtorrent tick's cluster (measured: 10-80 ms)
CARRY_BURST_WINDOW = 0.25  # s: a first cluster this soon after the adopt is its burst (measured: within 0.02 s)
CARRY_SPANS = 3  # the rate is the lowest of the last this many spans and the whole run (needs CARRY_SPANS + 1 clusters)
CARRY_YOUNG = 0.1  # s: the newest cluster is left out until this old (a read may land inside its 10-80 ms spread)
CARRY_STALL = 0.7  # s: a counter still this long reads 0 (libtorrent ticks every 0.5 s while a swarm sends)
CARRY_TRACK = 10.0  # s after the adopt: the counter is noted and ``after_grace`` bounds libtorrent's lagging rate
CARRY_CLUSTERS_LOGGED = 24  # the press's one log line keeps this many clusters


@dataclass
class Ticks:
    """The counter's clusters since the adopt: ``[start s, bytes at its last move, last move s]`` each; ``seen`` is
    the last read's time."""

    clusters: list[list[float]] = field(default_factory=list)
    seen: float = 0.0

    def note(self, since: float, got: int) -> None:
        """The payload since the adopt, ``got`` bytes, read ``since`` s after it."""
        self.seen = max(self.seen, since)
        if got <= 0 or (self.clusters and got <= self.clusters[-1][1]):
            return
        if self.clusters and since - self.clusters[-1][2] < CARRY_CLUSTER_GAP:
            self.clusters[-1][1:] = [got, since]
        else:
            self.clusters.append([since, got, since])

    def sending(self) -> list[list[float]]:
        """The sending clusters: not the adopt's burst (within CARRY_BURST_WINDOW), not one younger than CARRY_YOUNG."""
        cs = self.clusters[1:] if self.clusters and self.clusters[0][0] < CARRY_BURST_WINDOW else self.clusters
        if cs and self.seen - cs[-1][0] < CARRY_YOUNG:
            cs = cs[:-1]
        return cs

    def stalled(self) -> bool:
        """The counter has not moved for CARRY_STALL."""
        return bool(self.clusters) and self.seen - self.clusters[-1][2] > CARRY_STALL

    def rate(self) -> float | None:
        """Bytes/s the swarm sends, None before CARRY_SPANS + 1 sending clusters: the lowest of the last CARRY_SPANS
        spans and the whole run, each from one cluster's start to another's (the first sending cluster's own bytes left
        out); 0 on a stall. A lump or a first wave over one or two ticks makes at most two spans high, never three."""
        pts = self.sending()
        if len(pts) < CARRY_SPANS + 1:
            return None
        if self.stalled():
            return 0.0
        return min(_spans(pts)[-CARRY_SPANS:] + [_span(pts[0], pts[-1])])

    def line(self) -> str:
        """The clusters as one compact log line: ``start s:KiB`` each (cumulative bytes since the adopt)."""
        cs = self.clusters[:CARRY_CLUSTERS_LOGGED]
        more = len(self.clusters) - len(cs)
        return " ".join(f"{c[0]:.2f}:{int(c[1]) // 1024}" for c in cs) + (f" +{more}" if more else "")


def _span(a: list[float], b: list[float]) -> float:
    return (b[1] - a[1]) / max(b[0] - a[0], 1e-3)


def _spans(pts: list[list[float]]) -> list[float]:
    return [_span(a, b) for a, b in pairwise(pts)]


def reading(peak: int, rate: int, sent: float | None, all_choked: bool) -> tuple[int, bool]:
    """``(dlspeed, dlspeed_carried)`` during the grace: ``rate`` is libtorrent's own, ``sent`` is ``Ticks.rate()``."""
    if rate >= peak:
        return rate, False
    if all_choked or sent is None or sent < peak * CARRY_SHARE:
        return peak, True
    if sent >= peak * CARRY_MATCH:
        return peak, False
    return int(sent), False


def after_grace(rate: int, ticks: Ticks) -> int:
    """``dlspeed`` after the grace, within CARRY_TRACK: 0 on a stall (a counter that moved, then stood still longer than
    CARRY_STALL); otherwise libtorrent's smoothed ``rate`` kept between the counter's lowest recent rate (last two
    spans, whole run) and its highest (last two spans). Libtorrent's rate as-is before three sending clusters, unless
    stalled: CI 5624 crossed the grace on libtorrent's own rate after two sending clusters, then its counter stood still
    1.5 s while that lagging rate still read fast (docs/CI.md "Day 45 · A stall before three sending clusters")."""
    if ticks.stalled():
        return 0
    pts = ticks.sending()
    if len(pts) < 3:
        return rate
    spans = _spans(pts)[-2:]
    hi = max(spans)
    lo = min([*spans, _span(pts[0], pts[-1])])
    return int(min(max(rate, lo), hi))
