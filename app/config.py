"""Application settings loaded from environment variables (prefix ``CLEARSTREAM_``)."""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app import ffjail


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CLEARSTREAM_", env_file=None, extra="ignore", hide_input_in_errors=True  # never log secrets
    )

    # --- Paths (durable volumes) ---
    config_dir: Path = Path("/config")
    data_dir: Path = Path("/data")
    downloads_dir: Path = Path("/downloads")
    # Scratch space for on-the-fly HLS segments (a few hundred MB per active player). Defaults to
    # a folder under the data volume; point it at a roomy disk on a cramped system.
    cache_dir: Path | None = None
    hls_dir: Path | None = None
    # Resized catalog artwork (app/artwork.py, docs/ARTWORK.md). Defaults to DATA_DIR/cache/art, not CACHE_DIR:
    # on the NAS CACHE_DIR is the ntfs-3g drive, where one file step after an encode froze the app for 6 s.
    art_cache_dir: Path | None = None
    # The resume-point journal's folder (app/saves.py). Defaults to DATA_DIR, so each instance (production, the
    # nightly beta) has its own; never CACHE_DIR's NTFS, where appends wait for downloads and chmod is a no-op.
    saves_journal_dir: Path | None = None
    # Additional read-only media roots to index (comma separated in env).
    media_dirs: Annotated[list[Path], NoDecode] = Field(default_factory=list)
    # Choosing the drive for films on the set-up page (app/routers/drives.py, docs/SECURITY.md "The drive helper"):
    # the folder chosen drives appear under and the helper's socket, both from docker-compose.picker.yml.
    # ``films_drive`` is the drive that was chosen (``with_films_drive`` below), a library root of its own.
    drives_dir: Path | None = None
    drive_helper: Path | None = None
    films_drive: Path | None = None
    # Day 32 (docs/FREE-FILMS.md): public-domain and open-licence films that play straight from the Internet Archive
    # over HTTPS, so a fresh install with no library and no VPN has something to watch. Off by default (production
    # runs with the public-domain source off); Compose turns it on. They are fetched into ``free_dir`` (default
    # DATA_DIR/free-films), a library root of their own: the downloads folder is mounted read-only in the app.
    free_films: bool = False
    # A new install prints its set-up link to the container's log, for NAS app screens (docs/SECURITY.md "Day 31: the
    # set-up link in the log"). install.sh turns it off: its own link is shown in the terminal and ends after an hour.
    setup_link_in_log: bool = True
    # Legal hold (docs/SECURITY.md "Legal hold mode", app/legalhold.py): on, the app deletes no log or record on a
    # timer. app/legalhold.active() reads the same variable on each call (code without the settings at hand); this
    # field documents it and keeps the two parsings equal (tests/test_legal_hold.py).
    legal_hold: bool = False
    free_dir: Path | None = None
    # Day 39 (app/demo.py, docs/APP-STORE-DEMO.md): the public App Store review demo. True turns this server into the
    # demo: only the free films, every torrent/indexer/engine/connector path forced off below (_demo_locks), the
    # routes outside the demo's allowlist answer 404, and every outbound request is answered from ``demo_seed_dir``
    # (Cinemeta's details and artwork for the free films, saved at build time) or refused. Off by default; never on
    # in production.
    demo: bool = False
    demo_seed_dir: Path | None = None
    # Day 28 (app/language.py): the language an account starts in until its member picks one in Settings (a code).
    household_language: str = Field("en", pattern=r"^[a-z]{2}$")
    # Day 28 (app/subfinder.py, docs/PLAY-NOW.md "Day 28: finding subtitles"): an OpenSubtitles.com API key, and an
    # account for its downloads; empty: finding subtitles is off. Never logged (SecretStr); *_FILE as for the other
    # secrets (the environment shows in `docker inspect`).
    opensubtitles_api_key: SecretStr | None = None
    opensubtitles_api_key_file: Path | None = None
    opensubtitles_username: str = ""
    opensubtitles_password: SecretStr | None = None
    opensubtitles_password_file: Path | None = None
    # Day 35 (app/charts.py, docs/IDLE.md "The chart"): the country whose Apple TV movie chart the idle screen names.
    chart_country: str = Field("us", pattern=r"^[a-zA-Z]{2}$")
    # Day 36 (app/ratings.py, docs/PARENTAL.md): the country whose age ratings (US: PG-13, TV-MA) the server keeps and a
    # person's "Ratings allowed" is read against. US, GB, CA, AU, DE or FR; another code falls back to US, logged.
    ratings_country: str = Field("US", pattern=r"^[a-zA-Z]{2}$")
    # Day 29 (app/connectors.py, docs/CATALOG.md "Day 29: artwork connectors"): artwork services' keys. They only seed
    # the administrator's Settings → Connectors store on its first start; from then on the store is the truth.
    tmdb_api_key: SecretStr | None = None
    tmdb_api_key_file: Path | None = None
    fanarttv_api_key: SecretStr | None = None
    fanarttv_api_key_file: Path | None = None
    mediux_api_key: SecretStr | None = None
    mediux_api_key_file: Path | None = None
    # Titles the artwork sweep looks up before any other, as "movie/tt…" or "series/tt…" (comma separated): the kit
    # points it at the title a sandbox features (docs/CATALOG.md "Round 2: the sweep's first titles"). Set by whoever
    # runs the server, never by a member's request.
    art_sweep_first: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Authentication ---
    admin_username: str = "admin"
    # scrypt hash produced by `python -m app.cli hash-password`. Takes precedence over DB setup.
    admin_password_hash: SecretStr | None = None
    # Secrets from files instead of the environment (Compose `secrets:`, mounted under /run/secrets): the
    # environment shows in `docker inspect` (audit round 2). A *_FILE setting replaces the plain variable.
    admin_password_hash_file: Path | None = None
    session_ttl_hours: int = 12
    # TVs signed in with a device code (docs/DEVICE-SIGNIN.md): sliding, renewed on each use, revocable.
    device_session_days: int = Field(90, ge=1, le=400)
    # Hard cap on any session, however often it is used: app and TV sessions sign in again this long after
    # signing in (audit 2026-11-17: sliding sessions had no absolute lifetime).
    session_max_days: int = Field(180, ge=1, le=800)
    # Day 32 (docs/SECURITY.md "Day 32: remembered accounts"): a device remembers the accounts signed in on it, and
    # switching to one is a tap. The administrator's account is the exception: switching INTO it asks for its password
    # (as signing in always did), so a member's tap on a shared device never reaches administration. Off only for a
    # home where every device is trusted.
    switch_admin_asks_password: bool = True
    # Ask for the password again (within 10 min) before destructive administrator actions (app/stepup.py).
    # On since the web app's password prompt shipped (api() retries after reauthPrompt, web 08:57). Turn off only
    # with an older web client, where these actions would just fail for a session more than 10 minutes old.
    step_up_auth: bool = True
    cookie_secure: bool = False
    # Opt-in for a direct RFC1918 IP URL and an RFC1918 peer; HTTPS stays Secure.
    allow_http_lan_login: bool = False
    # Day 20, PT-67 (docs/SECURITY.md "Day 20: security"): the networks the direct (LAN) port answers, comma separated
    # (production: 192.168.1.0/24); every other client gets 403 there (app/serve.py), and only these clients get the LAN
    # exception above. Empty: the direct port answers everyone and the exception takes any RFC1918 client, as before.
    direct_allow: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Day 22, PT-77 (docs/SECURITY.md "Day 22: security"): host names the direct (LAN) port answers besides any IP
    # address, localhost, single-label and mDNS ``.local`` names, comma separated (e.g. ``nas.lan``).
    # Any other name gets 421 there (app/serve.py): a page that rebinds its own name to the NAS reaches nothing.
    lan_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    cookie_samesite: str = "strict"
    cookie_name: str = "cs_session"
    # The addresses this app is published at (comma separated, scheme://host[:port]). Sign-in accepts a browser's
    # Origin when it names the request's Host or one of these (PT-18, day 7 review): a proxy that rewrites Host
    # (cloudflared's httpHostHeader) would otherwise refuse every browser sign-in through it with 403. Only list
    # origins that serve nothing but this app; another port on the same host is another origin. Empty: Host only.
    # The public door is the Cloudflare tunnel (owner, 2026-11-28 ~06:00 UTC). No machine's own address is a default
    # (server move, 2026-12-25: the old default named the machine production left): production's Compose file lists
    # its tailnet route itself (CLEARSTREAM_PUBLIC_ORIGINS), like beta, the demo and every sandbox.
    public_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: [
        "https://clearstream.example.com",
    ])

    # --- qBittorrent Web API ---
    qbit_url: str = "http://qbittorrent:8080"
    qbit_username: str = "admin"
    qbit_password: SecretStr = SecretStr("")
    qbit_password_file: Path | None = None  # e.g. /run/secrets/clearstream_qbit_password; see docs/SECURITY.md
    qbit_timeout_seconds: float = 10.0
    qbit_save_path: str = "/downloads"
    qbit_category: str = "clearstream"
    # Release channels (docs/OPERATIONS.md "Release channels"): true refuses every qBittorrent change (add, pause,
    # resume, remove, priorities) with QbitReadOnly while reads still work. Beta doesn't set it.
    qbit_readonly: bool = False
    # Accounts named with this prefix (beta: "beta-", the agents' throwaway accounts) get that refusal for every change;
    # their reads, and everyone else's changes, work. Empty: nobody (production).
    qbit_readonly_accounts: str = ""
    # Beta's public-domain downloader (day 32, docs/BETA-DOWNLOADS.md): path of app/public_domain_list/list.json.
    # Set, every qBittorrent change from ANY account is refused unless it names a listed info-hash
    # (app/public_domain.py), the local index is replaced by that list, and the deadline engine is off. Beta's
    # overlay sets it; production never.
    public_domain_list: Path | None = None
    # false (beta): no qBittorrent change the app makes on its own (dead-magnet expiry, PT-60's removal, the kept-copy
    # sweep, ready-ahead, Follow, the stuck-piece restart). Beta's database is a nightly copy, so only production may.
    qbit_automation: bool = True
    # The opening engine (docs/TORRENT-ENGINES.md, docs/OPENING-ENGINE.md): true sends Play's adds to the deadline
    # engine on deadline_engine_socket while its health says the VPN is up; the engine hands each finished one to
    # qBittorrent. false (the default): qBittorrent alone, as before; nothing of app/engine.py runs.
    deadline_engine: bool = False
    deadline_engine_socket: str = "/run/engine/api.sock"  # from the host's /run/clearstream-engine (0770)
    deadline_engine_token: SecretStr = SecretStr("")
    deadline_engine_token_file: Path | None = None  # the 0600 token file mounted into both containers
    # Day 30 (docs/OPERATIONS.md "Health page: the host helper"): the host helper's socket and its token, both mounted
    # by the compose hunk in SECURITY.md "Day 30: the host helper". Without them Settings → Health is read-only.
    host_helper_socket: str = "/run/helper/helper.sock"
    host_helper_token: SecretStr | None = None
    host_helper_token_file: Path | None = None
    # The greedy layer (app/greedy.py, docs/GET-AND-PLAY.md "Day 27: the greedy layer"): true fetches the top copy's
    # opening when a title's Play lookup answers, and the next episode's while one plays, hidden until the press.
    # false (the default): nothing of app/greedy.py runs. greedy_warm_bytes caps each warm's opening download
    # (default 8 MiB = partial.MIN_START_BYTES; engine warms also fetch the 2-piece tail/moov guess and stop at 0 B/s).
    greedy: bool = False
    greedy_warm_bytes: int = Field(8 * 1024 * 1024, ge=0, le=512 * 1024 * 1024)
    # Day 27 (docs/GET-AND-PLAY.md "Day 27: racing copies from the press"): CLEARSTREAM_RACE=true lets a Get & play
    # race up to 2 more copies from the press (app/race.py). Off by default: off, nothing of the race runs at all.
    race: bool = False
    # Bugfinder #87 (docs/ANOTHER-COPY.md): a title's page offers another copy of a film already on the server, kept
    # beside the first (the caretaker leaves both). CLEARSTREAM_ANOTHER_COPY=false hides the offer and the record.
    another_copy: bool = True
    # The library probe-ahead (app/warmup.py: probes, keyframe indexes, credits). Beta: false, it would read the NAS
    # drive while the family streams, for a copy that is replaced every night.
    warmup_enabled: bool = True
    # Next-ready (docs/EPISODES.md "The next episode is ready"): an account's Smart Auto-get yes for a show also lets
    # binge-ahead fetch that show's next episode whole, and binge-ahead starts 3 minutes into the episode being
    # watched instead of at halfway. false (CLEARSTREAM_NEXT_READY=false): binge-ahead's own yes only, from halfway.
    next_ready: bool = True
    # #256 (docs/STREAMING.md "Automatic quality steps"): Auto may step a film down to 1080 or 720 on a line that
    # can't carry it, and back up when the line is good again. CLEARSTREAM_AUTO_STEPS=false: playback-info says
    # ``auto_steps: false`` and the player steps exactly as before (Lower only).
    auto_steps: bool = True
    skip_intro: bool = False  # opt-in cache and read API only (docs/INTRO-MATCH.md)
    # Day 41 (docs/PLAY-NOW.md): found subtitles checked against the episode's speech onsets, wrong ones withheld.
    # Off: day 30's fit only, exactly as before.
    subtitle_onset_fit: bool = True
    # docs/GET-AND-PLAY.md "Still only in cinemas": a film that opened in cinemas under 120 days ago with no digital
    # date anywhere has its WEB/BluRay-labelled copies pushed down (never hidden); Get & play asks before taking one.
    # CLEARSTREAM_CINEMA_ONLY=false: no marks, no words, exactly as before.
    cinema_only: bool = True
    # With skip_intro on: the slow pass over the library's seasons (docs/INTRO-MATCH.md); false = opened shows only
    skip_intro_library: bool = True
    # Cold search (docs/COLD-SEARCH.md): an episode's name in a caption finds its show. A background index of the
    # popular and library shows' episode names (sends Cinemeta show ids only, never search text); false = no index,
    # no build and no Episodes group.
    episode_search: bool = True

    # --- Search sources ---
    # Administrator allowlist: ONLY these source ids are loaded, whatever the source files contain. Day 32
    # (docs/SOURCES.md): the Internet Archive's public-domain films by default, so a fresh install has something to
    # grab; set it empty to load none (production does), or turn it off on Connections.
    providers_enabled: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["internet_archive"]
    )
    provider_timeout_seconds: float = 12.0
    linux_cache_seconds: int = 3600
    # Declarative JSON sources added by the administrator (bundled defaults live in app/sources/).
    sources_file_path: Path | None = None
    source_cache_max_entries: int = Field(256, ge=1, le=10_000)
    # Local index first (docs/LOCAL-INDEX.md): Bitmagnet's own Torznab endpoint on the Docker network. Release
    # lookups and typed searches ask it before any connected public source; those only top it up. Empty = off.
    # Bitmagnet shares Gluetun's VPN network namespace; it has no separate Docker DNS endpoint.
    local_index_url: str = "http://gluetun:3333/torznab/api"
    local_index_name: str = Field("Local index", min_length=1, max_length=100)
    # How long a first answer waits on the local index before the public sources start anyway (slow = fallback).
    local_index_budget_seconds: float = Field(2.0, ge=0.1, le=30)
    # Longest one local query may run: a cold Bitmagnet query can take 5-16 s, and its answer still lands late.
    local_index_timeout_seconds: float = Field(20.0, ge=1, le=120)
    # Indexers behind a connected aggregate that are this same index (matched by id or name, ignoring case).
    # They are skipped while the local index answers, so it is never asked twice.
    local_index_mirrors: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["bitmagnet"])

    # --- Storage controls ---
    min_free_bytes: int = 5 * 1024**3
    # Day 31 (app/healthnotes.py): under this free on the database's disk, Settings says so and the owner is alerted
    data_min_free_bytes: int = 1024**3
    max_torrent_file_bytes: int = 2 * 1024**2
    max_remote_torrent_bytes: int = 4 * 1024**2

    # --- Scrub thumbnails (docs/TRICKPLAY.md) ---
    trickplay_enabled: bool = True
    trickplay_sweep: bool = True  # also render files nobody opened yet, newest first, while the budget has room
    trickplay_budget_mb: int = Field(1024, ge=16, le=1_000_000)
    trickplay_path: Path | None = None  # default: CACHE_DIR/trickplay

    # --- Indexing ---
    index_interval_seconds: int = 900
    index_on_startup: bool = True

    # --- Rate limiting (docs/SECURITY.md) ---
    # Sign-in attempts per minute per client address (login, setup, TV code start).
    rate_limit_login_per_minute: int = 10
    # Requests per minute per session (per client address for requests without one).
    rate_limit_mutation_per_minute: int = 120
    rate_limit_read_per_minute: int = 600
    # Wrong passwords for one account from one address within the window before that address must wait ...
    login_failures_per_client: int = Field(5, ge=1, le=1000)
    # ... and from all addresses together before every address gets only one wrong try per window.
    login_failures_per_account: int = Field(20, ge=1, le=100_000)
    login_failure_window_minutes: int = Field(15, ge=1, le=1440)

    # --- HTTP hardening ---
    # Strict-Transport-Security max-age on HTTPS responses only (0 turns it off). See docs/SECURITY.md.
    hsts_max_age_seconds: int = Field(31_536_000, ge=0)

    # --- Logging ---
    log_level: str = "INFO"
    log_json: bool = True
    # Day 32: a scrubbed copy of the log also goes to a file that outlives the container (a deploy makes a new
    # container, and `docker logs` ends there): a new file each UTC day, 7 days kept (log_file_days), and at most
    # log_file_mb x (log_file_count + 1) on disk as a backstop (200 MB). Default: <data dir>/logs/app.log, 0600.
    # It holds client addresses and route templates for 7 days (up to 8) and no path, name, title, hash, media id or
    # session id (docs/SECURITY.md "Day 32: the persisted log"). CLEARSTREAM_LOG_TO_FILE=false turns it off.
    # docs/OPERATIONS.md "Persisted logs".
    log_to_file: bool = True
    # Day 39 (docs/OPERATIONS.md "Report a problem"): where Settings -> About -> Report a problem opens a new issue,
    # with the report filled in. A fork points it at its own tracker; blank hides the button.
    issues_url: str = Field("https://github.com/Vladimir-0001/clearstream/issues/new", pattern=r"^(https://\S+)?$")
    log_dir: Path | None = None  # blank: <data dir>/logs
    log_file_days: int = Field(7, ge=1, le=365)  # how long a day's file is kept: the age cap
    log_file_mb: int = Field(25, ge=1, le=1024)  # the size backstop: a file this big rotates before the day ends
    log_file_count: int = Field(7, ge=1, le=100)  # rotated files kept besides the current one (0 would never rotate)

    @field_validator("media_dirs", "providers_enabled", "local_index_mirrors", "public_origins", "art_sweep_first",
                     mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("public_origins")
    @classmethod
    def _origins(cls, value: list[str]) -> list[str]:
        """As a browser writes Origin: lower case, no path, no default port (https 443, http 80)."""
        out = []
        for entry in value:
            if "*" in entry:  # day 8 (pentest cycle 8, Info): a wildcard was kept as a literal that never matched
                raise ValueError("CLEARSTREAM_PUBLIC_ORIGINS takes no wildcards: list each origin in full")
            p = urlsplit(entry.strip().lower())
            if (p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password or p.query
                    or p.fragment or p.path not in {"", "/"}):
                raise ValueError("CLEARSTREAM_PUBLIC_ORIGINS lists origins: scheme://host[:port], nothing else")
            default = {"https": 443, "http": 80}[p.scheme]
            host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
            out.append(f"{p.scheme}://{host}" + ("" if p.port in (None, default) else f":{p.port}"))
        return out

    @field_validator("direct_allow", mode="before")
    @classmethod
    def _direct_allow(cls, value: object) -> object:
        """CLEARSTREAM_DIRECT_ALLOW: networks (``192.168.1.0/24``) or addresses, normalized; a typo stops start-up."""
        from ipaddress import ip_network

        parts = [p.strip() for p in value.split(",")] if isinstance(value, str) else list(value or [])  # type: ignore[call-overload]
        try:
            return [str(ip_network(p, strict=False)) for p in parts if p]
        except ValueError:
            raise ValueError("CLEARSTREAM_DIRECT_ALLOW lists networks such as 192.168.1.0/24, comma separated") from None

    @field_validator("lan_hosts", mode="before")
    @classmethod
    def _lan_hosts(cls, value: object) -> object:
        """CLEARSTREAM_LAN_HOSTS: host names, lower case, without a port or a trailing dot."""
        parts = [p.strip() for p in value.split(",")] if isinstance(value, str) else list(value or [])  # type: ignore[call-overload]
        return [p.lower().rstrip(".") for p in parts if p and p.rstrip(".")]

    @field_validator("local_index_url")
    @classmethod
    def _local_index_url(cls, value: str) -> str:
        value = value.strip()
        if value:
            p = urlsplit(value)
            if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password or p.query:
                raise ValueError("CLEARSTREAM_LOCAL_INDEX_URL must be a Torznab endpoint without credentials or query")
        return value

    @field_validator("sources_file_path", "art_cache_dir", "saves_journal_dir", "log_dir", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        # `CLEARSTREAM_SOURCES_FILE_PATH=` in .env means "use the default", not Path(".").
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("admin_password_hash_file", "qbit_password_file", "deadline_engine_token_file",
                     "opensubtitles_api_key_file", "opensubtitles_password_file", "tmdb_api_key_file",
                     "fanarttv_api_key_file", "mediux_api_key_file", "host_helper_token_file", mode="before")
    @classmethod
    def _blank_file_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _secrets_from_files(self) -> Settings:
        """Read *_FILE secrets (first line, surrounding whitespace dropped). An unreadable file stops start-up
        with its path, never its content, rather than starting without the secret."""
        for name in ("admin_password_hash", "qbit_password", "deadline_engine_token", "opensubtitles_api_key",
                     "opensubtitles_password", "tmdb_api_key", "fanarttv_api_key", "mediux_api_key",
                     "host_helper_token"):
            path: Path | None = getattr(self, f"{name}_file")
            if path is None or (name == "deadline_engine_token" and not self.deadline_engine):
                continue  # review: with the engine off its token file is never read (one set early can't stop start-up)
            try:
                value = path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                if name == "qbit_password" and path == self.qbit_password_default_file and not path.exists():
                    # Day 32 (#409 B1): the file Compose's init step keeps (app/volumes_init.py). An app recreated
                    # without that step (an update's `up --no-deps app`, an older compose) keeps the plain variable,
                    # as before; a file named by hand that's missing still stops start-up below.
                    logging.getLogger(__name__).warning(
                        "qBittorrent's password file isn't there yet: using CLEARSTREAM_QBIT_PASSWORD",
                        extra={"setting": "CLEARSTREAM_QBIT_PASSWORD_FILE", "path": str(path)})
                    continue
                if name.startswith(("opensubtitles_", "tmdb_", "fanarttv_", "mediux_", "host_helper_")):
                    # Day 28 round 2: an optional service. It stays off, said with the path only.
                    logging.getLogger(__name__).warning(
                        "an optional service's secret file can't be read: that service is off",
                        extra={"setting": f"CLEARSTREAM_{name.upper()}_FILE", "path": str(path)})
                    setattr(self, name, None)
                    continue
                raise ValueError(f"CLEARSTREAM_{name.upper()}_FILE: cannot read {path} ({exc.strerror})") from None
            if value:
                setattr(self, name, SecretStr(value))
            else:  # an empty file means "not set", like an empty variable
                setattr(self, name, None if name == "admin_password_hash" else SecretStr(""))
        return self

    @model_validator(mode="after")
    def _demo_locks(self) -> Settings:
        """Day 39 (docs/APP-STORE-DEMO.md): the demo never reaches a torrent client, an indexer, the opening engine or a
        keyed service, whatever its environment says; it shows the free films only. Fails closed: no seed, no start."""
        if not self.demo:
            return self
        if self.demo_seed_dir is None:
            raise ValueError("CLEARSTREAM_DEMO needs CLEARSTREAM_DEMO_SEED_DIR (scripts/demo/seed.py builds it)")
        self.free_films = True
        self.deadline_engine = self.race = self.greedy = self.qbit_automation = False
        self.warmup_enabled = self.trickplay_enabled = False
        self.providers_enabled = []
        self.local_index_url = ""
        self.public_domain_list = None
        self.qbit_url = "http://demo.invalid:9"  # the demo transport refuses it before any lookup
        # Its one password is long, random and kept from everybody but the reviewer. A stranger guessing at it must not
        # lock the reviewer out, so the account as a whole never locks; an address still does, and the door is slower.
        self.login_failures_per_client, self.login_failures_per_account = 20, 100_000
        for name in ("opensubtitles_api_key", "opensubtitles_password", "tmdb_api_key", "fanarttv_api_key",
                     "mediux_api_key", "host_helper_token"):
            setattr(self, name, None)
        return self

    @field_validator("cookie_samesite")
    @classmethod
    def _samesite(cls, value: str) -> str:
        value = value.lower()
        if value not in {"strict", "lax"}:
            raise ValueError("cookie_samesite must be 'strict' or 'lax'")
        return value

    @property
    def log_file_path(self) -> Path | None:
        """The persisted log file, or None when ``log_to_file`` is off."""
        return (self.log_dir or self.data_dir / "logs") / "app.log" if self.log_to_file else None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "clearstream.sqlite3"

    @property
    def hls_cache_dir(self) -> Path:
        # CLEARSTREAM_HLS_DIR: put stream segments somewhere fast (Compose mounts a RAM disk). Under CACHE_DIR
        # on the NAS's NTFS drive each converted stream wrote and re-read its segments through the same
        # single-threaded driver as the films (continuity tests, docs/CONTINUITY.md).
        return self.hls_dir or (self.cache_dir or self.data_dir / "cache") / "hls"

    @property
    def trickplay_dir(self) -> Path:
        return self.trickplay_path or (self.cache_dir or self.data_dir / "cache") / "trickplay"

    @property
    def sources_file(self) -> Path:
        return self.sources_file_path or self.config_dir / "sources.json"

    @property
    def qbit_password_default_file(self) -> Path:
        """Where Compose's init step keeps qBittorrent's password (docker-compose.yml's default for the file)."""
        return self.config_dir / "qbit-password"

    @property
    def bootstrap_token_path(self) -> Path:
        return self.config_dir / "bootstrap-token"

    @property
    def setup_link_path(self) -> Path:
        """The installer's set-up link (security.make_setup_link): its fingerprint and when it ends, never its key."""
        return self.config_dir / "setup-link"

    @property
    def free_root(self) -> Path:
        return self.free_dir or self.data_dir / "free-films"

    @property
    def media_roots(self) -> list[Path]:
        roots = [self.downloads_dir, *self.media_dirs, *([self.free_root] if self.free_films else []),
                 *([self.films_drive] if self.films_drive else [])]  # last: it comes later, and no index may move
        seen: list[Path] = []
        for root in roots:
            if root not in seen:
                seen.append(root)
        return seen


PLAIN_FOLDERS = (Path("/downloads"), "/downloads")
DRIVE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}")  # what install.sh's clean_name makes


def drive_choice_file(settings: Settings) -> Path:
    return settings.config_dir / "films-drive"


def with_films_drive(settings: Settings) -> Settings:
    """The settings with the drive chosen on the set-up page, if there is one: downloads go to its Static folder and
    the rest of it is a library folder, as docker-compose.drive.yml does for a drive chosen in the terminal. A downloads
    folder somebody set by hand wins over it."""
    if settings.drives_dir is None or not plain_folders(settings):
        return settings
    try:
        name = drive_choice_file(settings).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return settings
    if not DRIVE_NAME.fullmatch(name):
        return settings
    drive = settings.drives_dir / name
    return settings.model_copy(update={"downloads_dir": drive / "Static", "qbit_save_path": "/saves/Static",
                                       "films_drive": drive})


def plain_folders(settings: Settings) -> bool:
    """No drive chosen and no downloads folder set by hand: new films go where a new install keeps them."""
    return settings.films_drive is None and (settings.downloads_dir, settings.qbit_save_path) == PLAIN_FOLDERS


@lru_cache
def get_settings() -> Settings:
    settings = with_films_drive(Settings())
    ffjail.export_policy(settings)  # what every ffmpeg/ffprobe may read and write (docs/SECURITY.md "ffmpeg jail")
    return settings
