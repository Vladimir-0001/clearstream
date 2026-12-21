"""The persona kit's data and rules: who is using the site, how fast, on what network, and where it may run.

Day 32 (docs/PERSONA-KIT.md). The owner: "the gap in the bugs I find vs you is your not actually using the site as if
you were a normal person". Short scripted taps on fakes miss what a person finds by watching for real, over time. A
persona is a person's habits (pace, mistakes, patience, network); a recipe is what that person does in a sitting.
Pure data and checks, stdlib only, so tests can pin every rule without a browser.
"""

from __future__ import annotations

import random
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sandbox"))
import kit_targets as targets

# Where a persona may run. Beta (its own loopback port, or the tailnet door) and sandboxes, never production: a person
# at human pace for 15 minutes is a real load, and the family's accounts and library are not ours to press on.
BETA_HOST = "nas.example.ts.net"
BETA_PORT = 21339
PRODUCTION_HOSTS = ("example.com",)


def check_target(url: str) -> str:
    """Return ``url`` (no trailing slash) when a persona may use it, else raise ValueError with why. Only beta (its
    tailnet door, or its own loopback port) and a sandbox's own port: the other loopback ports, production's
    ``127.0.0.1:8000`` first among them, are refused (``targets.loopback_kind``)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in PRODUCTION_HOSTS or (parts.scheme == "https" and host.endswith("example.com")):
        raise ValueError(f"{url}: that is production. Personas run on beta or a sandbox (docs/PERSONA-KIT.md)")
    if parts.path not in ("", "/") or parts.query or parts.username:
        raise ValueError(f"{url}: give the site's address only (scheme, host, port)")
    if host in ("127.0.0.1", "localhost") and parts.scheme == "http" and parts.port:
        if targets.loopback_kind(parts.port) is None:
            raise ValueError(f"{url}: port {parts.port} is neither beta's ({targets.BETA_LOOPBACK_PORT}) nor a "
                             "sandbox's (sandbox.sh status). Production's own doors are never a persona's target")
        return f"http://{host}:{parts.port}"
    if host == BETA_HOST and parts.scheme == "https" and (parts.port or 443) == BETA_PORT:
        return f"https://{host}:{BETA_PORT}"
    raise ValueError(f"{url}: use http://127.0.0.1:PORT (a sandbox, or beta's own port) or https://{BETA_HOST}:{BETA_PORT}")


def target_kind(base: str) -> str:
    """``"beta"`` or ``"sandbox"`` for a ``check_target`` result."""
    parts = urlsplit(base)
    if parts.hostname == BETA_HOST:
        return "beta"
    return targets.loopback_kind(parts.port or 0) or "sandbox"


def check_account(name: str, kind: str) -> str:
    """A throwaway account only: ``beta-userN`` on beta, ``sbx-*`` in a sandbox. Never a family name, ``admin`` or a
    bare ``member`` (those words are file names for a state file, not who is signed in)."""
    if not targets.account_ok(name, kind):
        want = "beta-user1..3" if kind == "beta" else "a sandbox's sbx-admin, sbx-member or sbx-NAME"
        raise ValueError(f"account {name!r}: on {kind} personas use {want}")
    return name


# ----- the network a person is on (Chrome DevTools Network.emulateNetworkConditions: latency ms, kbit/s)
NETWORKS: dict[str, dict[str, float | bool]] = {
    "home": {},  # as it is
    "wifi_bad": {"latency": 350, "down_kbps": 1800, "up_kbps": 600},  # a far room, a busy router
    "mobile_slow": {"latency": 600, "down_kbps": 700, "up_kbps": 300},  # one bar of signal
    "offline": {"offline": True},
}


def cdp_conditions(name: str) -> dict[str, float | bool]:
    """The ``Network.emulateNetworkConditions`` arguments for a named network (bytes per second; -1: no limit)."""
    n = NETWORKS[name]
    return {
        "offline": bool(n.get("offline", False)),
        "latency": float(n.get("latency", 0)),
        "downloadThroughput": float(n.get("down_kbps", 0)) * 125 if n.get("down_kbps") else -1.0,
        "uploadThroughput": float(n.get("up_kbps", 0)) * 125 if n.get("up_kbps") else -1.0,
    }


# ----- the browser a person has. A mobile Chrome user agent, not an iPhone one: Chrome on an iPhone user agent takes
# the Safari-only paths and invents bugs a real iPhone never shows (day 29 chrome-debug; the iPhone is
# iosshot.py's job).
PROFILES: dict[str, dict] = {
    "desktop": {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1},
    "phone": {
        "viewport": {"width": 390, "height": 844}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True,
        "user_agent": "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/{v} Mobile Safari/537.36",
    },
}


@dataclass(frozen=True)
class Persona:
    name: str
    story: str
    profile: str                         # PROFILES key
    network: str                         # NETWORKS key, applied for the whole sitting
    think: tuple[float, float]           # seconds a person looks before the next action (min, max)
    type_ms: tuple[int, int]             # per key while typing
    jitter_px: int                       # how far from a control's centre the finger lands
    double_tap: float                    # chance a press is made twice (a nervous or hasty hand)
    patience_s: float                    # how long they wait on a spinner before they give up and do something else
    reads: bool = True                   # whether they read what a status message says (the words matter to them)


PERSONAS: dict[str, Persona] = {
    "owner": Persona(
        "owner", "Presses everything, notices what is off, on a phone and then on a desktop.",
        "phone", "home", (0.6, 1.8), (60, 140), 6, 0.05, 20.0),
    "parent": Persona(
        "parent", "Not technical, wants one film, types the title as remembered, waits a while, then asks for help.",
        "phone", "home", (2.0, 5.0), (180, 420), 12, 0.02, 45.0),
    "kid": Persona(
        "kid", "Impatient: taps twice, backs out at once, reopens, scrubs wildly, gives up after seconds.",
        "phone", "home", (0.15, 0.6), (40, 90), 14, 0.35, 6.0, reads=False),
    "badwifi": Persona(
        "badwifi", "A far room: slow, laggy Wi-Fi and a connection that drops for a minute.",
        "phone", "wifi_bad", (1.2, 3.0), (100, 260), 8, 0.1, 60.0),
}

# What each persona does in a sitting. (session, options): sessions.py has a function of each name. ``scale`` of a run
# shortens the long waits (a smoke run at 0.1); a real run is 1.0.
RECIPES: dict[str, list[tuple[str, dict]]] = {
    "owner": [
        ("press_everything", {"max_clicks": 60}),
        ("watch", {"minutes": 6}),
        ("subtitles", {}),
        ("pause_leave", {"away_s": 45}),
        ("episode_end", {}),
        ("continue_watching", {}),
    ],
    "parent": [
        ("search_like_a_parent", {"query": "cast away"}),
        ("getplay_wait", {"minutes": 3}),
        ("watch", {"minutes": 12}),
        ("pause_leave", {"away_s": 120}),
        ("continue_watching", {}),
    ],
    "kid": [
        ("mash_play", {"rounds": 4}),
        ("scrub_wild", {"times": 8}),
        ("episode_end", {}),
        ("press_everything", {"max_clicks": 40}),
    ],
    "badwifi": [
        ("watch", {"minutes": 8}),
        ("network_drop", {"seconds": 45}),
        ("getplay_wait", {"minutes": 3}),
        ("continue_watching", {}),
    ],
}

# Words an engineer uses and a person does not. A status line with one of them is a finding (day 32: "your NAS",
# "kbit/s" in the connection messages).
JARGON = ("kbit", "kbps", "mbit", "qbittorrent", "torrent", "seeders", "peers", "magnet", "hls", "fragment",
          "transcod", "ffmpeg", "http ", "5xx", "502", "503", "timeout", "gluetun", "vpn", "bitmagnet", "indexer")
# "your NAS" is the product's own word on most screens, so it is only a finding where a person is waiting or has lost
# the connection and wants plain words (day 32 real-person team: "your NAS" in the connection messages).
WAITING_JARGON = ("nas", "server")
STUCK_WORDS = ("asking your sources", "getting file details", "looking for", "preparing", "finding")

# Controls a person pressing everything must leave alone: they destroy something or sign the account out.
DANGEROUS = re.compile(
    r"\b(sign out|log ?out|someone else|switch (user|account|profile)|not you|delete|remove|erase|clear|reset|forget|"
    r"revoke|cancel download|stop download|pause all|empty|wipe|ban|disable|deactivate|uninstall|restart|"
    r"shut ?down|purge|unlink|disconnect)\b", re.I)


# The films beta's downloader takes (app/public_domain_list/list.json: public domain or openly licensed). With
# ``--allow-download`` Get & play looks for one of these; the app itself refuses any other add (docs/BETA-DOWNLOADS.md).
PUBLIC_DOMAIN_TITLES = ("Big Buck Bunny", "Elephants Dream", "A Trip to the Moon")

# A press that starts a download. A persona leaves these alone unless the run says ``--allow-download`` (beta's
# public-domain downloader, or a sandbox whose downloads are fake or allow-listed, docs/REAL-DOWNLOAD-TEST.md):
# nothing here may fetch a copyrighted file, and beta's accounts get 422 on everything but the listed films.
GET_PLAY = r"\bget(?:\s*&\s*|\s+and\s+)play\b"
DOWNLOADY = re.compile(GET_PLAY + r"|\bdownload|\brequest\b|\badd to (the )?(nas|library)|i have the right", re.I)


def is_download(label: str) -> bool:
    return bool(DOWNLOADY.search(label or ""))


def jargon_in(text: str, waiting: bool = False) -> list[str]:
    """The engineer words in a message a person would read (``waiting``: on a waiting or connection message)."""
    low = re.sub(r"[^a-z0-9&]+", " ", f" {text.lower()} ")
    words = JARGON + (WAITING_JARGON if waiting else ())
    # long words match as stems ("transcod" in "transcoding"); short ones only as whole words ("nas" is not "banana")
    return [w.strip() for w in words if (w.strip() in low if len(w.strip()) >= 6 else f" {w.strip()} " in low)]


def is_dangerous(label: str) -> bool:
    return bool(DANGEROUS.search(label or ""))


def think_seconds(p: Persona, rng: random.Random, scale: float = 1.0) -> float:
    lo, hi = p.think
    return round(rng.uniform(lo, hi) * scale, 3)


def key_delay_ms(p: Persona, rng: random.Random) -> int:
    return rng.randint(*p.type_ms)


def tap_point(p: Persona, rng: random.Random, box: dict) -> tuple[float, float]:
    """Where the finger lands on a control: near its centre, never off the control."""
    j = p.jitter_px
    x = box["x"] + box["width"] / 2 + rng.uniform(-j, j)
    y = box["y"] + box["height"] / 2 + rng.uniform(-j, j)
    return (min(max(x, box["x"] + 1), box["x"] + box["width"] - 1),
            min(max(y, box["y"] + 1), box["y"] + box["height"] - 1))


def recipe_for(persona: str, only: list[str] | None = None) -> list[tuple[str, dict]]:
    steps = RECIPES[persona]
    if only:
        steps = [s for s in steps if s[0] in only]
    return steps
