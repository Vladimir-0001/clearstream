"""The engine's own kill switch (docs/OPENING-ENGINE.md "VPN binding"). Pure apart from ``read_link``.

The engine runs in gluetun's network namespace, so gluetun's firewall already drops anything that isn't in the
tunnel. On top of that, libtorrent is bound to the tunnel's interface (listen and outgoing), and this watches it:
- While the interface is missing or has no IPv4 address, the session is paused. No peer, tracker or DHT traffic is
  sent, and new adds are refused (503 vpn_down).
- When it comes back, it must look up on two observations in a row. If gluetun built a new tunnel (a new ifindex),
  libtorrent is re-bound first, then resumed. That is qBittorrent's wedge after a tunnel restart (docs/OPERATIONS.md
  "qBittorrent watchdog"): it kept listening on a dead socket. Re-binding is done here, never by restarting gluetun.
"""

from __future__ import annotations

import fcntl
import socket
import struct
from dataclasses import dataclass
from pathlib import Path

SIOCGIFADDR = 0x8915
SETTLE = 2  # observations in a row the link must look up before the session resumes


@dataclass(frozen=True)
class Link:
    present: bool
    ifindex: int | None = None
    address: str | None = None

    @property
    def up(self) -> bool:
        return self.present and self.address is not None


def interface_address(name: str) -> str | None:
    """The interface's IPv4 address, or None (missing, or no address). No capability needed."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            packed = fcntl.ioctl(s.fileno(), SIOCGIFADDR, struct.pack("256s", name.encode()[:15]))
    except OSError:
        return None
    return socket.inet_ntoa(packed[20:24])


def read_link(name: str, sysfs: Path = Path("/sys/class/net")) -> Link:
    try:
        ifindex = int((sysfs / name / "ifindex").read_text().strip())
    except (OSError, ValueError):
        return Link(present=False)
    return Link(present=True, ifindex=ifindex, address=interface_address(name))


class KillSwitch:
    """Decides, from successive link observations, when to pause, re-bind and resume. Starts down."""

    def __init__(self) -> None:
        self.up = False
        self.ifindex: int | None = None  # the tunnel the session is bound to
        self._good = 0
        self.changes = 0  # tunnel changes seen (the health answer reports it)

    def observe(self, link: Link) -> list[str]:
        """The actions to take now, in order: "pause", "rebind", "resume"."""
        if not link.up:
            self._good = 0
            if self.up:
                self.up = False
                return ["pause"]
            return []
        if self.up:
            if link.ifindex != self.ifindex:  # a new tunnel without our seeing a gap: re-bind in place
                self.ifindex = link.ifindex
                self.changes += 1
                return ["rebind"]
            return []
        self._good += 1
        if self._good < SETTLE:
            return []
        actions = []
        if link.ifindex != self.ifindex:
            if self.ifindex is not None:
                self.changes += 1
            self.ifindex = link.ifindex
            actions.append("rebind")
        self.up = True
        return [*actions, "resume"]
