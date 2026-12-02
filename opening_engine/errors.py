"""What the engine raises and the API maps to an HTTP status (no libtorrent import, so tests need none)."""


class VpnDown(Exception):
    """The kill switch is engaged: 503 {"error": "vpn_down"}."""


class Unknown(KeyError):
    """The engine holds no such torrent: 404."""


class NoMetadata(Exception):
    """A magnet's metadata isn't in yet: 409 {"error": "no_metadata"}."""


class Conflict(Exception):
    """Day 28 round 2: the engine won't do it to what is on disk (an adopt over files already there): 409
    {"error": "conflict"}."""
