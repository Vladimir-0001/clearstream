"""Settings → Connectors: the ways in and the VPN (day 31; app/access.py, docs/CONNECTORS.md).

Every route is the administrator's (members get 403, and their page never loads connectors.js). Changes need the CSRF
token. Answers never carry a secret: only whether each is set. The activity log says what was done, never a value.
"""

from __future__ import annotations

import asyncio
import time
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import access, health
from app.attribution import record_done
from app.deps import AdminCsrfDep, AdminDep, StateDep

router = APIRouter(prefix="/api/admin/access", tags=["admin"])
FIX_WAIT = 6.0  # a helper action is answered once accepted; it runs on after the answer
Secret = Annotated[str, Field(max_length=access.MAX_SECRET)]


class CloudflareChange(BaseModel):
    token: Secret | None = None  # "" or null forgets it


class TailscaleChange(BaseModel):
    authkey: Secret | None = None  # null: unchanged; "": forget it
    public: bool | None = None  # Funnel (anyone with the link) instead of Serve (the tailnet only)


class VpnChange(BaseModel):
    provider: str = Field(default="", max_length=40)
    type: str = Field(default="", max_length=12)
    fields: dict[str, Secret] = Field(default_factory=dict, max_length=5)
    countries: str = Field(default="", max_length=200)
    forward: bool = False
    ports: str = Field(default="", max_length=40)
    wireguard_conf: str | None = Field(default=None, max_length=access.MAX_CONF)


class Apply(BaseModel):
    confirm: bool = False  # someone is watching and the administrator pressed "Switch anyway"


def _files(state: Any) -> access.Access:
    return access.of(state)


async def _answer(state: Any, **extra: Any) -> dict[str, Any]:
    return {**await access.view(state), **extra}


class Refused(Exception):
    """The helper answered no (its caps, busy, a failed action): said in its own words, nothing was written."""


async def _ask(state: Any, action: str) -> dict[str, Any] | None:
    """The helper's answer to ``action`` when it took it ({"ok": True, ...}); None when it acts on no Compose file here
    (``not_configured``, #378 S4) or there is no helper; Refused when it said no."""
    answer = await access.helper(state.settings, action, FIX_WAIT)
    if answer is None or answer.get("error") in ("unknown action", access.NOT_CONFIGURED_CODE):
        return None
    if not answer.get("ok"):
        raise Refused(str(answer.get("words") or "The host helper couldn’t do that right now."))
    return answer


def _job(action: str, answer: dict[str, Any]) -> dict[str, Any]:
    """The state.json field that remembers the press's job id (#377's contract: "accepted" with a "job"), so the card
    follows that job. None clears an older one (a helper without job ids: the card falls back to last_action)."""
    ident = answer.get("job")
    return {access.JOB_KEYS[action]: ident if isinstance(ident, str) and access.JOB_ID.match(ident) else None}


async def _card(state: Any, name: str) -> dict[str, Any]:
    return next(c for c in (await access.view(state))["cards"] if c["name"] == name)


async def _door(state: Any, session: Any, name: str, action: str, **taken: Any) -> dict[str, Any]:
    """Connect or Disconnect a sidecar. The card must offer it (#378 S7: never a second tunnel beside one set up
    outside, never one Clearstream can't see). State is written only once the helper took it (S3); a helper with no
    Compose file here answers with the command to run by hand (only ever for a door the card knows is off)."""
    if action.split("-")[0] not in (await _card(state, name))["actions"]:
        raise HTTPException(409, "Clearstream didn’t set this up, or can’t see it from here, so it leaves it alone.")
    try:
        answer = await _ask(state, action)
    except Refused as exc:
        raise HTTPException(409, str(exc)) from None
    if answer is None:
        return await _answer(state, manual=access.MANUAL[action], done=False)
    await asyncio.to_thread(_files(state).note, **taken, **_job(action, answer))
    await asyncio.to_thread(record_done, state.db, session.username, f"access.{action}", name, None)
    return await _answer(state, done=True)


@router.get("")
async def access_view(state: StateDep, _: AdminDep) -> dict[str, Any]:
    """Each card's state and what is set (never a value), and the VPN providers gluetun knows."""
    providers = [{"id": pid, "label": p.label, "types": list(p.types), "forwarding": p.forwarding,
                  "fields": {"wireguard": list(p.wg_fields), "openvpn": ["user", "password"]}}
                 for pid, p in access.PROVIDERS.items()]
    return await _answer(state, providers=providers, labels=access.FIELD_LABELS)


@router.get("/health")
async def access_health(state: StateDep, _: AdminDep) -> dict[str, Any]:
    """The cards as Health page rows (Settings → Health, the self-healing team's page)."""
    return {"rows": access.health_rows(await access.view(state))}


# --- Cloudflare Tunnel ------------------------------------------------------------------------------------------
@router.put("/cloudflare")
async def cloudflare_change(change: CloudflareChange, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Replace or clear the token. Replaced while Clearstream's tunnel runs: the helper recreates it with the new
    token (connect-cloudflare uses --force-recreate; #378 B1). Cleared while it runs: Disconnect first."""
    files = _files(state)
    running = "disconnect" in (await _card(state, "cloudflare"))["actions"]
    if not change.token and running:
        raise HTTPException(409, "Disconnect the tunnel first, then clear its token.")
    try:
        await asyncio.to_thread(files.set_cloudflare, change.token)
    except access.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    await asyncio.to_thread(record_done, state.db, session.username, "access.cloudflare",
                            "cloudflare", "token set" if change.token else "token cleared")
    if change.token and running:
        try:
            if (answer := await _ask(state, "connect-cloudflare")) is not None:
                await asyncio.to_thread(files.note, cloudflare_on=True, cloudflare_at=time.time(),
                                        **_job("connect-cloudflare", answer))
                return await _answer(state, done=True)
        except Refused as exc:
            raise HTTPException(409, f"The new token is saved, but the tunnel still runs the old one: {exc}") from None
        return await _answer(state, manual=access.MANUAL["connect-cloudflare"] + " --force-recreate", done=False)
    return await _answer(state)


@router.post("/cloudflare/connect")
async def cloudflare_connect(state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    if not await asyncio.to_thread(_files(state).has, access.CF_TOKEN):
        raise HTTPException(409, "Paste the tunnel token first.")
    return await _door(state, session, "cloudflare", "connect-cloudflare", cloudflare_on=True,
                       cloudflare_at=time.time())


@router.post("/cloudflare/disconnect")
async def cloudflare_disconnect(state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    return await _door(state, session, "cloudflare", "disconnect-cloudflare", cloudflare_on=False)


# --- Tailscale ----------------------------------------------------------------------------------------------------
@router.put("/tailscale")
async def tailscale_change(change: TailscaleChange, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    files = _files(state)
    try:
        await asyncio.to_thread(files.set_tailscale, change.authkey, change.public)
    except access.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    said = [] if change.authkey is None else ["auth key " + ("set" if change.authkey else "cleared")]
    said += [] if change.public is None else ["open to anyone (Funnel)" if change.public else "tailnet only"]
    await asyncio.to_thread(record_done, state.db, session.username, "access.tailscale", "tailscale",
                            ", ".join(said) or None)
    return await _answer(state)


@router.post("/tailscale/connect")
async def tailscale_connect(state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    files = _files(state)
    if not await asyncio.to_thread(files.has, access.TS_KEY):
        raise HTTPException(409, "Paste a Tailscale auth key first.")
    await asyncio.to_thread(files.set_tailscale, None, None)  # the serve file exists before the sidecar starts
    return await _door(state, session, "tailscale", "connect-tailscale", tailscale_on=True, tailscale_at=time.time())


@router.post("/tailscale/disconnect")
async def tailscale_disconnect(state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    return await _door(state, session, "tailscale", "disconnect-tailscale", tailscale_on=False)


# --- bring your own VPN ------------------------------------------------------------------------------------------
@router.put("/vpn")
async def vpn_change(change: VpnChange, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Check and save a set-up for Test. The VPN in use changes only on Apply."""
    try:
        config = access.vpn_config(change.model_dump())
        await asyncio.to_thread(_files(state).save_vpn, config)
    except access.Invalid as exc:
        raise HTTPException(422, str(exc)) from None
    await asyncio.to_thread(record_done, state.db, session.username, "access.vpn", "vpn",
                            f"saved for a test: {config['provider']} {config['type']}")
    return await _answer(state)


@router.post("/vpn/test")
async def vpn_test(state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Start a throwaway test tunnel from the saved set-up. Only with the helper (it runs it beside the live VPN), and
    never with the live VPN's own key, whoever set that one up (#378 S2). Nothing is written before the helper takes
    it (S3): the result comes back through its access-status."""
    files = _files(state)
    st = await asyncio.to_thread(files.state)
    if not st.get("vpn_candidate"):
        raise HTTPException(409, "Save a VPN set-up first.")
    card = await _card(state, "vpn")
    if card["same_key"]:
        raise HTTPException(409, "This key is the one your VPN uses now. Testing it would drop that tunnel; use "
                                 "another device key from your provider.")
    if not card["can_test"]:
        if card.get("off") and not card.get("outside"):  # as Apply's: an outside VPN keeps its own reason (desk)
            raise HTTPException(409, card["off"])
        raise HTTPException(409, "Testing needs the host helper on this server (docs/CONNECTORS.md).")
    if time.time() - float(st.get("vpn_test_at") or 0) < access.TEST_EVERY:
        return await _answer(state, done=True)
    try:
        answer = await _ask(state, "test-vpn")
    except Refused as exc:
        raise HTTPException(409, str(exc)) from None
    if answer is None:
        raise HTTPException(409, "Testing needs the host helper on this server (docs/CONNECTORS.md).")
    await asyncio.to_thread(files.note, vpn_test_at=time.time(), **_job("test-vpn", answer))
    await asyncio.to_thread(record_done, state.db, session.username, "access.test-vpn", "vpn", None)
    return await _answer(state, done=True)


def _watching(state: Any) -> int:
    """Presence only, never who or what (rules card 9): accounts whose player saved progress in the last minute."""
    with state.db.connect() as conn:
        return int(conn.execute("SELECT COUNT(DISTINCT username) FROM user_playback WHERE updated_at > ?",
                                (time.time() - health.WATCHING_SECONDS,)).fetchone()[0])


# #386 re-review S-1: one Switch at a time. Two presses (a double click, two tabs) could both pass the vpn_pending check
# across its awaits; the second's "before" would be the first's new files, and the first's refusal would write the old
# files under a gluetun the second recreated from the new ones. One lock per app (the re-check's N-2: never bound to
# another app's event loop).
def _switch_lock(state: Any) -> asyncio.Lock:
    found = getattr(state, "_switch_lock", None)
    if found is None:
        found = state._switch_lock = asyncio.Lock()
    return found


@router.post("/vpn/apply")
async def vpn_apply(change: Apply, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Make the saved set-up the VPN in use. Restarting the VPN pauses downloads and Get & play for a minute or two,
    so with someone watching it first answers how many, and acts only on ``confirm``."""
    async with _switch_lock(state):
        return await _vpn_apply(change, state, session)


async def _vpn_apply(change: Apply, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    files = _files(state)
    st = await asyncio.to_thread(files.state)
    if not st.get("vpn_candidate"):
        raise HTTPException(409, "Save a VPN set-up first.")
    card = await _card(state, "vpn")
    if (await asyncio.to_thread(files.state)).get("vpn_pending"):
        # #386 B1: the last Switch isn't settled; a second would keep ITS files as "the set-up that worked before".
        raise HTTPException(409, "The last VPN switch is still being checked. Try again in a few minutes.")
    if not card["can_switch"]:
        # #378 S1: an outside VPN (production's: created from another compose file), or one Clearstream can't see,
        # is never switched, and no command to recreate it is offered.
        if card.get("off") and not card.get("outside"):  # #528 r2 follow-up 1: the helper's VPN switch is off
            raise HTTPException(409, card["off"])
        raise HTTPException(409, "This VPN was set up outside Clearstream, or can’t be checked from here, so "
                                 "Clearstream won’t switch it.")
    if not card["switch_ready"]:  # #378 re-review 6: only a passing test of the set-up as saved now
        raise HTTPException(409, "Test this set-up first: Switch goes ahead only after it passed.")
    watching = await asyncio.to_thread(_watching, state)
    if watching and not change.confirm:
        who = "1 person is watching" if watching == 1 else f"{watching} people are watching"
        return await _answer(state, confirm=f"{who}. {access.SWITCH_RESTARTS}")
    # #386 re-review S-2, written ahead: the previous files and the pending switch are on disk before the new files
    # are, so an app killed at any step after this leaves a switch access.settle_switch finishes (by gluetun's
    # creation time, after SWITCH_LOST), never new live files with no record of the old ones.
    before = await asyncio.to_thread(files.live_vpn)
    await asyncio.to_thread(files.keep_previous, before)
    await asyncio.to_thread(files.note, vpn_pending=st.get("vpn_candidate"), vpn_switch_at=time.time(),
                            vpn_switch_result=None, vpn_promoted=False,
                            **{access.JOB_KEYS["apply-vpn"]: None})  # not the last switch's job


    async def undo() -> None:  # not taken: the live files go back as they were (S3), and nothing stays pending
        await asyncio.to_thread(files.note, vpn_promoted=False)  # first: a kill mid-undo is never "kept"
        await asyncio.to_thread(files.restore_vpn, before)
        await asyncio.to_thread(files.forget_previous)
        await asyncio.to_thread(files.note, vpn_pending=None, vpn_switch_at=None)

    try:
        await asyncio.to_thread(files.promote_vpn)
    except access.Invalid as exc:
        await undo()
        raise HTTPException(409, str(exc)) from None
    # Once the new files are in place, before the helper can act: a gluetun created after this read them
    # (access.settle_switch compares its creation time, #386 B1).
    pressed = time.time()
    await asyncio.to_thread(files.note, vpn_switch_at=pressed, vpn_promoted=True)  # the new files are whole
    try:
        answer = await _ask(state, "apply-vpn")
    except Refused as exc:
        answer, refused = None, str(exc)
    else:
        refused = "Switching needs the host helper on this server."
    if answer is None:
        await undo()
        raise HTTPException(409, refused)
    # Taken, not done: the new set-up becomes vpn_live only when the helper says the switch worked
    # (access.settle_switch, #378 re-review 3, #386 B1); until then the previous files are kept to put back.
    await asyncio.to_thread(files.note, **_job("apply-vpn", answer))
    await asyncio.to_thread(record_done, state.db, session.username, "access.apply-vpn", "vpn", None)
    return await _answer(state, done=True)
