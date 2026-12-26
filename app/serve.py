"""Process entry point (Dockerfile CMD): uvicorn on the proxy port, plus an optional direct port for the LAN.

Forwarded headers (X-Forwarded-For/Proto) are honoured only on connections that arrive on the **proxy port**
(``PORT``, 8000) from an address in ``FORWARDED_ALLOW_IPS``. Compose publishes that port on 127.0.0.1, where only
the host's HTTPS proxies (Tailscale Serve/Funnel, cloudflared) connect. The optional **direct port**
(``CLEARSTREAM_DIRECT_PORT``, e.g. 8001, published on the LAN address for TVs) never honours them.

Why: Docker's userland proxy hands every connection to a published port to the container from the network
gateway, the same address the HTTPS proxies arrive from. With one listener published on 0.0.0.0, any process on
the host and any container that connected to the gateway's port arrived as "the trusted proxy" and could claim
any client address (live audit round 2: a forged address bypassed the sign-in guard). The listening port is the
one thing such a connection cannot fake: it is chosen by which host address it connected to.

Run: ``python -m app.serve`` (same environment as before: PORT, FORWARDED_ALLOW_IPS).
"""

from __future__ import annotations

import logging
import os
import re
import socket
from collections.abc import Sequence
from ipaddress import ip_address, ip_network
from typing import Any

import uvicorn
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from uvicorn.protocols.http.h11_impl import H11Protocol

from app import access
from app.middleware import DOOR_KEY, LISTENER_KEY

log = logging.getLogger(__name__)

# Day 28 (docs/OPERATIONS.md "The ways in"): 1.8 % of the public door's progress saves failed with cloudflared's "origin
# ... EOF". uvicorn closed a connection 5 s after its last response (``timeout_keep_alive``'s default), the saves come
# every 5 s, and cloudflared keeps idle origin connections for 90 s (``keepAliveTimeout``): a save reused a connection
# just as uvicorn closed it. Go retries such a GET by itself, never a PUT with a body, so only saves failed. The proxy
# port, which only the host's HTTPS proxies reach (cloudflared, Tailscale Serve: both pool for 90 s), now keeps an
# idle connection longer than they do. The LAN port keeps idle connections alive for 30 s so 6 s native-VOD fragments
# and 5 s progress saves reuse LAN TCP connections without per-fragment handshakes or 5 s FIN-races, while staying
# far below PROXY_KEEP_ALIVE.
PROXY_KEEP_ALIVE = 120
DIRECT_KEEP_ALIVE = 30


# Day 20, PT-67 (docs/SECURITY.md "Day 20: security"): the direct port answered every Docker network on the host (a
# container arrives as its bridge's gateway, an RFC1918 address) and every tailnet peer, over plain HTTP. With
# CLEARSTREAM_DIRECT_ALLOW set (production: the home LAN, 192.168.1.0/24), any other client gets 403 there, before the app.
DIRECT_REFUSED = b"This address answers only the local network. Use the HTTPS address."
_REFUSALS_LOGGED = 64  # distinct refused addresses logged per process: a scan must not fill the log

# Day 22, PT-77 (docs/SECURITY.md "Day 22: security"): the direct port served any Host name. A page on the internet that
# rebinds its own name to the NAS's LAN address talked to it same-origin from a family browser at home (inside
# CLEARSTREAM_DIRECT_ALLOW): sign-in guessing and device codes from a home address, the poll's token readable by the
# page. It now answers only names no public DNS can hand out: any IP address (the Samsung TV's http://192.168.1.12:8002, by
# whatever address DHCP gives the NAS), localhost, single-label and mDNS ``.local`` names, and CLEARSTREAM_LAN_HOSTS.
# Anything else gets 421 (Misdirected Request), before the app. No Host at all (HTTP/1.0) names nothing to rebind.
WRONG_HOST = b"This address answers only its own local names. Use the HTTPS address."

# Day 23, PT-80 (docs/SECURITY.md "Day 23: security"): a Host with a stray bracket (``[::1]x``, ``[``, ``a[b``) made
# Starlette's request.url raise: an unauthenticated 500 and two 6 KB tracebacks each, unlimited. A Host must be
# ``name[:digits]`` or ``[IPv6][:digits]``; anything else gets 400 on both ports, before the app, and writes no line.
BAD_HOST = b"Bad Host header."
_HOST_FORM = re.compile(r"(?:\[(?P<literal>[^\[\]]*)\]|[^\[\]:]*)(?::[0-9]*)?")


def well_formed_host(value: str) -> bool:
    """Whether a Host header is ``name[:digits]`` or ``[IPv6][:digits]`` (brackets only around a whole IPv6 address)."""
    form = _HOST_FORM.fullmatch(value.strip())
    if form is None:
        return False
    if form["literal"] is None:
        return True
    try:
        return ip_address(form["literal"]).version == 6
    except ValueError:
        return False


def host_name(value: str) -> str:
    """A Host header's name: lower case, without its port or a trailing dot; an IPv6 literal without brackets."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else value
    name, _, port = value.rpartition(":")
    return (name if name and port.isdigit() else value).rstrip(".")


def _own_name(name: str, configured: frozenset[str]) -> bool:
    try:
        ip_address(name)
        return True
    except ValueError:
        pass
    return bool(name) and (name in configured or "." not in name or name.endswith((".local", ".localhost")))


def door(proxy: bool, host: str | None) -> str:
    """Day 28: the way in, for the access line only: "lan" (the direct port), and on the proxy port by its Host
    "tailnet" (``*.ts.net``, Tailscale Serve), "local" (an address, localhost or no Host: the host's own probes) or
    "cloudflare" (any other name: only the tunnel hands the proxy port a public name). A tailnet peer can write
    another Host, so it decides nothing but this field."""
    if not proxy:
        return "lan"
    name = host_name(host or "")
    if name.endswith(".ts.net"):
        return "tailnet"
    return "local" if not name or _own_name(name, frozenset()) else "cloudflare"


def listener_protocol(proxy_port: int) -> type[H11Protocol]:
    """uvicorn's h11 protocol (what "auto" picks: the image has no httptools), keeping an idle connection
    PROXY_KEEP_ALIVE seconds on ``proxy_port`` and DIRECT_KEEP_ALIVE on any other (day 28)."""

    class ListenerKeepAlive(H11Protocol):
        def connection_made(self, transport: Any) -> None:
            super().connection_made(transport)
            proxied = bool(self.server) and self.server[1] == proxy_port
            self.timeout_keep_alive = PROXY_KEEP_ALIVE if proxied else DIRECT_KEEP_ALIVE

    return ListenerKeepAlive


class ProxyPortOnly:
    """Apply uvicorn's ProxyHeadersMiddleware only to requests that came in on ``proxy_port``; on any other port (the
    direct port) answer only clients in ``allow`` (networks; empty: everyone) and, with ``hosts`` (day 22, PT-77;
    None: no check), only the LAN port's own names (``_own_name``). On both ports, only a well-formed Host (day 23)."""

    def __init__(self, app: Any, *, trusted: str | list[str], proxy_port: int, allow: Sequence[str] = (),
                 hosts: Sequence[str] | None = None) -> None:
        self.app = app
        self.proxied = ProxyHeadersMiddleware(app, trusted_hosts=trusted)
        self.proxy_port = proxy_port
        self.allow = tuple(ip_network(net, strict=False) for net in allow)
        self.hosts = None if hosts is None else frozenset(host_name(h) for h in hosts)
        self.refused: set[str] = set()

    def _named(self, scope: Any) -> bool:
        if self.hosts is None:
            return True
        given = [v for k, v in scope.get("headers") or [] if k == b"host"]
        if len(given) > 1:
            return False
        return not given or _own_name(host_name(given[0].decode("latin-1")), self.hosts)

    def _allowed(self, scope: Any) -> bool:
        client = scope.get("client")
        try:
            address = ip_address(client[0]) if client else None
        except ValueError:
            address = None
        if address is not None and any(address in net for net in self.allow):
            return True
        host = str(client[0]) if client else "?"
        if host not in self.refused and len(self.refused) < _REFUSALS_LOGGED:
            self.refused.add(host)
            log.warning("direct port refused a client outside CLEARSTREAM_DIRECT_ALLOW", extra={"client": host[:64]})
        return False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        web = scope["type"] in ("http", "websocket")
        server = scope.get("server") if web else None
        proxy = bool(server and len(server) > 1 and server[1] == self.proxy_port)
        if web:
            # Day 21, PT-70: which listener it came in on, for middleware.lan_http (the Host header is the client's).
            scope[LISTENER_KEY] = "proxy" if proxy else "direct"
            given = next((v for k, v in scope.get("headers") or [] if k == b"host"), None)
            scope[DOOR_KEY] = door(proxy, given.decode("latin-1") if given is not None else None)  # day 28
        if web and not proxy and self.allow and not self._allowed(scope):
            await _refuse(scope, send, 403, DIRECT_REFUSED)
        elif web and not proxy and not self._named(scope):  # day 22, PT-77
            await _refuse(scope, send, 421, WRONG_HOST)
        elif web and not all(well_formed_host(v.decode("latin-1")) for k, v in scope.get("headers") or []
                             if k == b"host"):  # day 23, PT-80: on both ports
            await _refuse(scope, send, 400, BAD_HOST)
        elif proxy:
            if web:  # day 31: the ways in visits arrive by, for "set up outside Clearstream" (app/access.py)
                access.saw(scope[DOOR_KEY], next((v.decode("latin-1") for k, v in scope.get("headers") or []
                                                  if k == b"host"), ""))
            await self.proxied(scope, receive, send)
        else:
            await self.app(scope, receive, send)


async def _refuse(scope: Any, send: Any, status: int, body: bytes) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def _trusted() -> list[str]:
    value = os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1")
    hosts = [part.strip() for part in value.split(",") if part.strip()]
    if "*" in hosts:
        raise SystemExit("FORWARDED_ALLOW_IPS must list the proxy's addresses, never *")
    return hosts


def build() -> ProxyPortOnly:
    """The uvicorn factory: the app, with forwarded headers scoped to the proxy port."""
    from app.config import get_settings
    from app.main import app_factory

    settings = get_settings()
    return ProxyPortOnly(app_factory(), trusted=_trusted(), proxy_port=int(os.environ.get("PORT", "8000")),
                         allow=settings.direct_allow,  # CLEARSTREAM_DIRECT_ALLOW (day 20, PT-67)
                         hosts=settings.lan_hosts)  # CLEARSTREAM_LAN_HOSTS (day 22, PT-77), with the built-in names


def _listen(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", port))  # noqa: S104 - inside the container; Compose decides what is published
    sock.set_inheritable(True)
    return sock


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    direct = os.environ.get("CLEARSTREAM_DIRECT_PORT", "").strip()
    config = uvicorn.Config("app.serve:build", factory=True, host="0.0.0.0", port=port,  # noqa: S104
                            proxy_headers=False, server_header=False,
                            http=listener_protocol(port), timeout_keep_alive=DIRECT_KEEP_ALIVE)  # day 28
    sockets = [_listen(port)]
    if direct:
        if int(direct) == port:
            raise SystemExit("CLEARSTREAM_DIRECT_PORT must differ from PORT")
        sockets.append(_listen(int(direct)))
    uvicorn.Server(config).run(sockets=sockets)


if __name__ == "__main__":
    main()
