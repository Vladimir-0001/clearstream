"""Administrator account management and per-account insights.

The library is shared by every account. These endpoints show who added which downloads, who is
watching what, and let the administrator create, disable, reset or remove member accounts."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from functools import partial
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field

from app import connectors, family, playeronly, ratings, smartget, titleindex
from app.attribution import record, record_done, retire_owner
from app.deps import AdminCsrfDep, AdminDep, StateDep
from app.display import display_title
from app.qbit import QbitError
from app.routers.auth import DISK_BUSY, DISK_BUSY_RETRY_SECONDS
from app.routers.playback import forget_name as _forget_name
from app.routers.torrents import invalidate_downloads_view
from app.security import MIN_PASSWORD_LENGTH, display_client
from app.security import _busy as _locked
from app.stepup import RecentAuthDep, require_recent_auth

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["admin"])
INFO_HASH = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")
# What the player-only page's activity list shows (app/playeronly.py): people, sign-ins and accounts, by name, so an
# action added later stays out until it's added here.
PEOPLE_ACTIONS = ("create-account", "reset-password", "disable-account", "enable-account", "sign-out-account",
                  "delete-account", "login-slowed", "ratings-pin-slowed", "signed-in-on", "admin-password-changed",
                  "set-ratings", "set-ratings-pin", "clear-ratings-pin")
Username = Annotated[str, Path(min_length=1, max_length=128)]


class NewAccount(BaseModel):
    username: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._@-]+$")
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=1024)


class AccountChange(BaseModel):
    disabled: bool | None = None
    password: str | None = Field(default=None, min_length=MIN_PASSWORD_LENGTH, max_length=1024)
    # Day 36 (docs/PARENTAL.md): "Ratings allowed", set by the administrator only (this route is theirs): "kids",
    # "older", "teens" or "all". A member can't reach it, so nobody can lift their own limit.
    ratings: Literal["kids", "older", "teens", "all"] | None = None


def _per_user(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any]:
    return {row[0]: row for row in conn.execute(sql, params)}


@router.get("/accounts")
async def accounts(state: StateDep, _: AdminDep) -> dict[str, Any]:
    admin = state.settings.admin_username
    now = time.time()
    store = playeronly.asked()  # the player-only page counts no downloads
    try:
        torrents = {} if store else {str(t.get("hash", "")).lower(): t for t in await state.qbit.torrents()}
        errors: list[str] = []
    except QbitError:
        torrents, errors = {}, ["Download status is unavailable; sizes may be incomplete."]

    def load() -> tuple[Any, ...]:  # off the event loop: a stalled disk must not freeze every request
        with state.db.connect() as conn:
            members = conn.execute(
                "SELECT username, disabled FROM users ORDER BY username COLLATE NOCASE").fetchall()
            activity = _per_user(conn, "SELECT username, created_at, last_login_at, last_seen_at, login_count "
                                       "FROM account_activity")
            sessions = _per_user(
                conn, "SELECT username, COUNT(*) FROM sessions WHERE expires_at > ? GROUP BY username", (now,))
            saved = _per_user(conn, "SELECT username, COUNT(*) FROM user_watchlist GROUP BY username")
            watching = _per_user(
                conn,
                "SELECT username, SUM(position > 5 AND position < duration * 0.95), "
                # Day-16 review: ``duration > 0``. Hide on a next-episode card stores a hidden point at 0 of 0
                # (playback.dismiss), which ``0 >= 0 * 0.95`` counted as a title finished.
                "SUM(duration > 0 AND position >= duration * 0.95), SUM(position), MAX(updated_at) "
                "FROM user_playback GROUP BY username",
            )
            submissions = [] if store else conn.execute(
                "SELECT username, lower(info_hash) AS hash FROM submissions WHERE username IS NOT NULL"
            ).fetchall()
            unattributed = 0 if store else conn.execute(
                "SELECT COUNT(*) FROM submissions WHERE username IS NULL").fetchone()[0]
        return members, activity, sessions, saved, watching, submissions, unattributed

    members, activity, sessions, saved, watching, submissions, unattributed = await asyncio.to_thread(load)
    downloads: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, str]] = set()
    for row in submissions:
        if (row["username"], row["hash"]) in seen:
            continue
        seen.add((row["username"], row["hash"]))
        entry = downloads.setdefault(row["username"], {"count": 0, "active": 0, "size": 0})
        entry["count"] += 1
        torrent = torrents.get(row["hash"] or "")
        if torrent:
            entry["active"] += 1
            entry["size"] += int(torrent.get("size", 0) or 0)

    def account(username: str, role: str, disabled: bool) -> dict[str, Any]:
        a, w = activity.get(username), watching.get(username)
        return {
            "username": username,
            "role": role,
            "disabled": disabled,
            "created_at": a["created_at"] if a else None,
            "last_login_at": a["last_login_at"] if a else None,
            "last_seen_at": a["last_seen_at"] if a else None,
            "logins": a["login_count"] if a else 0,
            "sessions": sessions[username][1] if username in sessions else 0,
            "watchlist": saved[username][1] if username in saved else 0,
            "in_progress": (w[1] or 0) if w else 0,
            "finished": (w[2] or 0) if w else 0,
            "watched_seconds": round(w[3] or 0) if w else 0,
            "last_watched_at": w[4] if w else None,
            "downloads": downloads.get(username, {"count": 0, "active": 0, "size": 0}),
            "ratings": "all" if role == "admin" else ratings.level_of(state, username),
        }

    return {
        "accounts": [account(admin, "admin", False)]
        + [account(m["username"], "member", bool(m["disabled"])) for m in members],
        "unattributed_downloads": unattributed,
        "errors": errors,
        "ratings_pin": ratings.pin_set(state),  # day 36: whether a PIN opens a member's tile on a restricted device
        "ratings_source": connectors.of(state).ready("tmdb"),  # day 36: no TMDB, no ratings: a limit then hides all
    }


@router.get("/accounts/{username}")
async def account_detail(username: Username, state: StateDep, _: AdminDep) -> dict[str, Any]:
    def load() -> tuple[Any, ...]:
        with state.db.connect() as conn:
            known = username == state.settings.admin_username or conn.execute(
                "SELECT 1 FROM users WHERE username=?", (username,)).fetchone()
            downloads = conn.execute(
                "SELECT created_at, kind, lower(info_hash) AS hash, name, provider FROM submissions "
                "WHERE username=? ORDER BY id DESC LIMIT 100", (username,)).fetchall()
            watching = conn.execute(
                "SELECT media.id, media.title, media.rel_path, media.kind, p.position, p.duration, p.updated_at "
                # Day-16 review: not a Hide's 0:00 point on a next episode never played (``playback.dismiss``:
                # stamped 0, which Watching listed as watched in 1970).
                "FROM user_playback p JOIN media ON media.id=p.media_id WHERE p.username=? "
                "AND NOT (p.hidden = 1 AND p.updated_at = 0 AND p.position = 0) "
                "ORDER BY p.updated_at DESC LIMIT 30",
                (username,)).fetchall()
            saved = conn.execute(
                "SELECT title_id, kind, json_extract(payload, '$.title') AS title, added_at FROM user_watchlist "
                "WHERE username=? ORDER BY added_at DESC LIMIT 100", (username,)).fetchall()
        return known, downloads, watching, saved

    known, downloads, watching, saved = await asyncio.to_thread(load)
    if not known and not downloads:
        raise HTTPException(404, "No such account")
    if playeronly.asked():
        downloads = []
    try:
        torrents = {} if not downloads else {str(t.get("hash", "")).lower(): t for t in await state.qbit.torrents()}
    except QbitError:
        torrents = {}
    return {
        "username": username,
        "downloads": [
            {**dict(d), "title": readable_release(d["name"]) if d["name"] else "", "in_client": d["hash"] in torrents,
             "progress": float(torrents[d["hash"]].get("progress", 0)) if d["hash"] in torrents else None,
             "size": int(torrents[d["hash"]].get("size", 0) or 0) if d["hash"] in torrents else None}
            for d in downloads
        ],
        "watching": await _watching_titles(state, watching),
        "watchlist": [dict(s) for s in saved],
    }


WATCHING_NAME_BUDGET = 3.0  # seconds for catalog names; whatever isn't known by then keeps its file's name


async def _watching_titles(state: Any, rows: list[Any]) -> list[dict[str, Any]]:
    """Account details, Watching: names each file as the title sheet does: the catalog title (and episode)
    when the catalog knows it, else ``display_title`` of the file name, never a raw file name."""
    from app.display import describe

    items = [dict(w) | {"title": display_title(PurePosixPath(w["rel_path"]).name) or w["title"]} for w in rows]
    if not items:
        return items
    try:
        described = await asyncio.wait_for(
            asyncio.gather(*(describe(state, w) for w in rows), return_exceptions=True), WATCHING_NAME_BUDGET)
    except asyncio.TimeoutError:
        described = []
    for item, d in zip(items, described, strict=False):
        if isinstance(d, dict) and d.get("title_id"):
            item["title"] = " · ".join(p for p in (d["title"], d.get("subtitle") or "") if p)
    for item in items:
        item.pop("kind", None)
    return items


def readable_release(name: str) -> str:
    """A release name as a person would say it. The same words as Downloads and Account details: one rule,
    ``display_title`` (round-2 audit: one item had three names, "Larkspur 2018 S01-S04" read "Season 1")."""
    return display_title(name)


@router.get("/activity")
def activity(
    state: StateDep, _: AdminDep, limit: int = Query(60, ge=1, le=500), offset: int = Query(0, ge=0, le=100_000)
) -> list[dict[str, Any]]:
    """Recent accountable actions: downloads added and removed, account changes, newest first (``offset`` pages
    back). ``title`` is what to show: a release as a readable title, a bare info hash as the download's name."""
    if playeronly.asked():
        with state.db.connect() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT created_at, username, action, target, detail FROM audit "
                "WHERE action IN (SELECT value FROM json_each(?)) ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (json.dumps(PEOPLE_ACTIONS), limit, offset))]
        return [r | {"username": r["username"] or None, "automatic": False,
                     "title": display_client(r["target"]) if r["action"] == "signed-in-on" and r["detail"] == "app"
                     else r["target"] or ""} for r in rows]
    with state.db.connect() as conn:
        # Ready-ahead fetches are automatic, not the account's doing (round-2 audit: 14 of 60 entries credited
        # "admin"), and Play joining a download someone already has adds nothing, so it isn't logged at all.
        rows = conn.execute(
            "SELECT created_at, COALESCE(username, '') AS username, "
            "CASE kind WHEN 'ready-ahead' THEN 'ready-ahead-added' ELSE 'add-download' END AS action, "
            "COALESCE(name, info_hash, '') AS target, COALESCE(lower(info_hash), provider) AS detail "
            "FROM submissions WHERE kind != 'joined' "
            "UNION ALL SELECT created_at, username, action, target, detail FROM audit "
            "ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        rows = _fold_ready_ahead([dict(r) for r in rows])
        hashes = sorted({r["target"].lower() for r in rows if INFO_HASH.fullmatch(r["target"] or "")})
        names = dict(conn.execute(
            f"SELECT lower(info_hash), name FROM submissions WHERE name IS NOT NULL "  # noqa: S608 - placeholders only
            f"AND lower(info_hash) IN ({','.join('?' * len(hashes))})", hashes).fetchall()) if hashes else {}

    def title(row: Any) -> str:
        action, target = row["action"], row["target"] or ""
        if action == "signed-in-on" and row["detail"] == "app":
            return display_client(target)
        if INFO_HASH.fullmatch(target):
            known = names.get(target.lower())
            return readable_release(known) if known else ""  # never show a bare hash
        if action == "remove-source" and target.startswith("catalog_"):
            return ""  # older entries kept only the source's id
        return readable_release(target) if action.endswith("-download") or action.startswith("ready-ahead-") else target

    return [r | {"username": r["username"] or None, "title": title(r),
                 "automatic": r["action"].startswith("ready-ahead-") or r["username"] == "follow"} for r in rows]


def _fold_ready_ahead(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A ready-ahead opening fetched and later cleared is one event, not two: the clear-up (newer) becomes
    "ready-ahead-cycled" and its add is dropped. Pairs split across pages stay as two entries."""
    cleared = {str(r["detail"]).lower(): r for r in rows if r["action"] == "ready-ahead-removed" and r["detail"]}
    kept = []
    for r in rows:
        partner = cleared.get(str(r["detail"]).lower()) if r["action"] == "ready-ahead-added" else None
        if partner is not None and partner["created_at"] >= r["created_at"]:
            partner["action"] = "ready-ahead-cycled"
            continue
        kept.append(r)
    return kept


def _disk_busy(what: str) -> HTTPException:
    """Day 41, PT-111 (docs/SECURITY.md "Day 41: a queued save belongs to one account's lifetime"): another writer held
    the database past the busy wait, and nothing changed. The retryable 503 with the disk-busy words, as playback's,
    in place of a 500 from the escaped error."""
    log.warning("%s not saved: the database stayed busy", what)
    return HTTPException(503, DISK_BUSY, headers={"Retry-After": str(DISK_BUSY_RETRY_SECONDS)})


def _after(what: str, step: Any) -> None:
    """Day 41, PT-111: a follow-up of an account change that already committed. A busy database leaves it to the
    next pass (account creation retires a deleted name's downloads again), never a failure of the change itself."""
    try:
        step()
    except sqlite3.OperationalError as exc:
        if not _locked(exc):
            raise
        log.warning("%s: a follow-up wasn't saved (the database stayed busy)", what)


@router.post("/accounts", status_code=201)
def create_account(body: NewAccount, state: StateDep, session: AdminCsrfDep) -> dict[str, str]:
    try:
        # Day 41 round 6: create_user retires the name's records (attribution.retire_owner) itself, once the removed
        # account of that name has no request running (docs/SECURITY.md "Day 41 round 6"). Round 7: and forgets what
        # memory holds for the name before the account exists, not after: an administrator's level set a moment after
        # it existed was saved, then forgotten here, and the account read as unrestricted until a restart.
        state.auth.create_user(body.username, body.password, forget=partial(_forget_name, state))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except sqlite3.OperationalError as exc:
        if not _locked(exc):
            raise
        raise _disk_busy("account creation") from exc
    invalidate_downloads_view()  # a name deleted before deletes retired it: start with nothing
    _after("account creation", partial(record, state.db, session.username, "create-account", body.username))
    return {"username": body.username}


def _not_admin(state: StateDep, username: str) -> None:
    if state.auth.is_admin(username):
        raise HTTPException(422, "The administrator account is managed with CLEARSTREAM_ADMIN_PASSWORD_HASH")


@router.patch("/accounts/{username}", status_code=204, response_class=Response)
def change_account(
    username: Username, body: AccountChange, request: Request, state: StateDep, session: AdminCsrfDep
) -> Response:
    _not_admin(state, username)
    if body.password is not None or body.ratings is not None:
        require_recent_auth(request, state, session)  # a password reset needs the admin's own password (stepup.py)
    try:
        if body.password is not None:
            state.auth.set_password(username, body.password)
            titleindex.forget(state, username)  # day 24: its sessions ended, its searched titles go too
            record(state.db, session.username, "reset-password", username)
        if body.disabled is not None:
            state.auth.set_disabled(username, body.disabled)
            if body.disabled:
                titleindex.forget(state, username)  # day 24: as the reset above
            record(state.db, session.username, "disable-account" if body.disabled else "enable-account", username)
        if body.ratings is not None:
            if not state.auth.account_exists(username):
                raise LookupError("No such account")
            try:
                ratings.set_level(state, username, body.ratings)
            except sqlite3.Error as exc:  # round 4 review: a busy database saved nothing; a 4xx's words are shown
                log.warning("ratings level not saved (busy database)")
                raise HTTPException(409, "Couldn’t save that just now. Try again.") from exc
            from app.routers.media import end_forbidden  # late: the media router is a hub

            end_forbidden(state, username)  # PR A (F2): what the new level forbids stops now, link and all
            record(state.db, session.username, "set-ratings", username, body.ratings)  # the level, not a title
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(status_code=204)


class RatingsPin(BaseModel):
    pin: str | None = Field(default=None, max_length=8)  # six to eight digits (review M2); None clears it


@router.put("/ratings-pin", status_code=204, response_class=Response)
def set_ratings_pin(body: RatingsPin, request: Request, state: StateDep, session: AdminCsrfDep) -> Response:
    """Day 36 (docs/PARENTAL.md "The lock"): the household PIN that opens a member's tile on a device where someone with
    a ratings level is (the administrator's password still opens every tile; the PIN never opens the administrator's).
    Setting or clearing it asks for the administrator's own password (stepup.py), as a password reset does."""
    require_recent_auth(request, state, session)
    try:
        ratings.set_pin(state, body.pin or None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if state.login_guard is not None:  # round 3: saving the PIN again ends a pause from wrong PINs at once
        state.login_guard.clear(ratings.PIN_GUARD)
    record(state.db, session.username, "set-ratings-pin" if body.pin else "clear-ratings-pin", "")
    return Response(status_code=204)


@router.post("/accounts/{username}/sign-out", status_code=204, response_class=Response)
def sign_out(username: Username, state: StateDep, session: AdminCsrfDep) -> Response:
    _not_admin(state, username)
    titleindex.forget(state, username)  # day 24: its own searched titles leave the search box
    if state.auth.destroy_user_sessions(username):
        record(state.db, session.username, "sign-out-account", username)
    return Response(status_code=204)


@router.delete("/accounts/{username}", status_code=204, response_class=Response)
def delete_account(username: Username, state: StateDep, session: RecentAuthDep) -> Response:
    _not_admin(state, username)
    try:
        # Day 41 round 8: what memory holds for the name (Continue reads, searched titles, the level) goes inside the
        # removal, while the name is still held as being removed: after it, a create waiting for the name could have
        # made it again and had its level set, and this forget cleared that level from memory.
        state.auth.delete_user(username, forget=partial(_forget_name, state))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except sqlite3.OperationalError as exc:  # day 41, PT-111: rolled back whole; the account is still there
        if not _locked(exc):
            raise
        raise _disk_busy("account removal") from exc
    # Their downloads stay on record as "Removed account", and a new account with the same name doesn't
    # inherit the right to pause or remove them (round-2 security audit). Busy: create_account retires them first.
    # Safe after the hold: ``retire_owner`` changes nothing while an account of the name exists.
    _after("account removal", partial(retire_owner, state.db, username))
    invalidate_downloads_view()
    _after("account removal", partial(record, state.db, session.username, "delete-account", username))
    return Response(status_code=204)


# ---- Day 29: Settings → Connectors (app/connectors.py; docs/SECURITY.md "Day 29: connectors") ----------------------
ConnectorName = Annotated[str, Path(pattern=f"^({'|'.join(connectors.SPECS)})$")]
SecretValue = Annotated[str, Field(max_length=connectors.MAX_VALUE)]


class ConnectorChange(BaseModel):
    enabled: bool | None = None
    fields: dict[str, SecretValue | None] = Field(default_factory=dict, max_length=4)  # "" or null clears a field


def _connector_store(state: Any) -> connectors.Store:
    return connectors.of(state)


@router.get("/connectors")
async def list_connectors(state: StateDep, _: AdminDep) -> dict[str, Any]:
    """Each connector's switch and whether its fields are set: never a value (a key's last four characters only)."""
    store = await asyncio.to_thread(_connector_store, state)
    return {"connectors": store.view()}


@router.put("/connectors/{name}")
async def change_connector(name: ConnectorName, change: ConnectorChange, state: StateDep,
                           session: AdminCsrfDep) -> dict[str, Any]:
    """Turn a connector on or off, and replace or clear its secrets (write-only: the answer never holds them)."""
    store = await asyncio.to_thread(_connector_store, state)

    def write() -> None:
        store.update(name, change.enabled, change.fields)
        said = [] if change.enabled is None else ["on" if change.enabled else "off"]
        said += [f"{field} {'set' if value else 'cleared'}" for field, value in sorted(change.fields.items())]
        record_done(state.db, session.username, "connector.change", name, ", ".join(said) or None)

    try:
        await asyncio.to_thread(write)
    except ValueError as exc:
        raise HTTPException(422, "That connector has no such field") from exc
    return {"connectors": store.view()}


@router.post("/connectors/{name}/test")
async def test_connector(name: ConnectorName, state: StateDep, _: AdminCsrfDep) -> dict[str, Any]:
    """One call to the service with the stored key, from the server: OK or the kind of error."""
    store = await asyncio.to_thread(_connector_store, state)
    return await connectors.test(state, name, store)


class FamilyChange(BaseModel):
    show_adult: bool


FAMILY_WORDS = ("Torrent indexes list a lot of adult releases. Static leaves them out of every search, every "
                "version list and Get & play. Turn this on to see them in Sources search as an administrator. Members "
                "never see them, whatever this says.")


@router.get("/family")
async def family_setting(state: StateDep, _: AdminDep) -> dict[str, Any]:
    """docs/FAMILY-SAFE.md: the administrator's "Show adult results" (off unless turned on) and its words."""
    return {"show_adult": await asyncio.to_thread(family.show_adult, state.db), "words": FAMILY_WORDS}


@router.put("/family")
async def change_family(change: FamilyChange, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Turn "Show adult results" on or off (administrator only, CSRF). Members never see adult results either way."""

    def write() -> None:
        state.db.set_setting(family.SETTING, "1" if change.show_adult else "0")
        record_done(state.db, session.username, "family.show_adult", "on" if change.show_adult else "off", None)

    await asyncio.to_thread(write)
    return {"show_adult": change.show_adult, "words": FAMILY_WORDS}


class SmartGetChange(BaseModel):
    enabled: bool
    per_night: int = Field(6, ge=0, le=20)


@router.get("/smart-get")
async def smart_get_setting(state: StateDep, _: AdminDep) -> dict[str, Any]:
    """docs/FOLLOW-SHOWS.md "Smart Auto-get": the household switch (on) and the grabs an account may get a night."""
    return await asyncio.to_thread(smartget.service(state).config)


@router.put("/smart-get")
async def change_smart_get(change: SmartGetChange, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Turn smart Auto-get on or off for everyone and set its nightly cap (administrator only, CSRF)."""

    def write() -> dict[str, Any]:
        cfg = smartget.service(state).set_config(change.enabled, change.per_night)
        record_done(state.db, session.username, "smartget.change", "on" if cfg["enabled"] else "off",
                    f"{cfg['per_night']} a night")
        return cfg

    return await asyncio.to_thread(write)
