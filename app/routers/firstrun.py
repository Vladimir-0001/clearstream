"""Day 31: the first-run setup (docs/SETUP.md "The first-run setup"). A stranger goes from ``docker compose up`` to
watching without a terminal or an administrator.

The bootstrap setup (``/api/auth/setup``) makes the first administrator and turns ``firstrun_pending`` on; every
identity answer then says ``firstrun`` to that administrator (``auth._choices_of``), and the web app opens the guide
(app/static/firstrun.js, loaded only then). An install that already had its administrator never has the setting, so it
never sees the guide, unless its administrator asks for it again from Settings (``/again``). Done or skipped, it is off.

The guide reads everything from here, in words: the library folders as the library scan last saw them, the download
client, the VPN and outside access (app/access.py's cards, as the Health page has them), and the optional keys
(app/connectors.py) with what goes without each. It changes nothing but its own setting (no library folder: the
review of #394); the VPN, outside access and keys are set on their own cards in Settings → Connectors, which it links
to. Day 32 (docs/SOURCES.md): "Where films come from" lists the sources as Connections does; keeping the
public-domain source, adding an indexer or a magnet list go through Connections' own routes, never through here. So
does choosing the drive for films, which the library page offers while nothing is downloaded (app/routers/drives.py).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter

from app import access, connectors, freefilms, grab
from app.deps import AdminCsrfDep, AdminDep, StateDep
from app.routers.drives import offered

router = APIRouter(prefix="/api/firstrun", tags=["firstrun"])
PENDING = "firstrun_pending"

# What goes without each optional key, in the guide's words (app/connectors.py SPECS names).
WITHOUT = {
    "tmdb": "Without it, titles keep the catalog's posters; some have no backdrop, logo or episode pictures.",
    "fanarttv": "Without it, fewer titles show their logo.",
    "mediux": "Without it, no community poster sets.",
    "opensubtitles": "Without it, a film with no subtitles of its own can't find them online.",
}


# The guide's pages, in order: its words (the web lays them out; docs/SETUP.md "The first-run setup").
STEPS = [
    {"id": "account", "title": "Welcome to Static",
     "text": "You're the administrator: you add the people who watch here and look after the library. First, the "
             "language films, shows and subtitles start in."},
    {"id": "library", "title": "Your library folders",
     "text": "Where your films and shows live. Put a film in one of these folders and it shows up here by itself. If "
             "a drive goes missing, its titles and everyone's places are kept until it's back."},
    {"id": "sources", "title": "Where films come from",
     "text": "Your own files always play, so you can skip this page. For other films, Static looks in the places you "
             "choose here, downloads the one you pick and plays it while it arrives. The public-domain films need "
             "nothing more. If you already use an indexer or have a list of magnet links, add it below."},
    {"id": "downloads", "title": "Downloads and VPN",
     "text": "Get & play downloads through qBittorrent, which runs behind your VPN. Without a VPN you can play your "
             "own files; downloads need one. Bring your own on its card in Connectors."},
    {"id": "outside", "title": "Watching away from home",
     "text": "Use Tailscale or a Cloudflare Tunnel to watch outside your home, or keep Static at home only."},
    {"id": "keys", "title": "Optional extras",
     "text": "Free keys for nicer pictures and subtitles. Everything works without them; here's what each adds."},
    {"id": "ready", "title": "Everything's ready",
     "text": "Here's how Static looks now. Find something to watch: Get & play starts it in seconds."},
]


def pending(db: Any) -> bool:
    try:
        return db.get_setting(PENDING) == "1"
    except Exception:  # noqa: BLE001 - a start never fails on it
        return False


def folders(state: Any) -> list[dict[str, Any]]:
    """Each library folder as the library scan last saw it (app/indexer.py, the P0 library guard; read only): missing,
    disconnected or empty with titles kept, files held after a big loss, ready with its count, or nothing yet. The
    guide never changes a folder (the review of #394: a marker it placed would switch the guard off for good)."""
    indexer, roots = state.indexer, state.settings.media_roots
    free = freefilms.root_index(state.settings)
    unavailable, held = dict(indexer.unavailable), dict(indexer.held)  # a scan thread may change them meanwhile
    with state.db.connect() as conn:
        counts = dict(conn.execute("SELECT root_index, COUNT(*) FROM media GROUP BY root_index").fetchall())
    out = []
    for i, root in enumerate(roots):
        name = ("Downloads folder" if i == 0 else "Free films" if i == free
                else (root.name[:1].upper() + root.name[1:]) or f"Library {i}")
        n = counts.get(i, 0)
        # Only a folder that had files says they're kept (the review of #394's merge-up, N2).
        places = (f" Its {n} {'file' if n == 1 else 'files'} and everyone's places are kept until it's back."
                  if n else "")
        if unavailable.get(i) == "missing":
            state_, words = "missing", ("This folder isn't there. Check the drive is connected and the folder is "
                                        f"shared with Static.{places}")
        elif unavailable.get(i) == "empty":
            state_, words = "empty", ("This folder looks disconnected or empty. Check the drive is plugged in and "
                                      f"mounted.{places}")
        elif i in held:
            kept = len(held[i][1])
            state_, words = "held", (f"{kept} files went missing here at once, so they're kept for now in case a drive "
                                     "dropped. Check the drive is plugged in and mounted.")
        elif indexer.last_run is None:  # the rows are the last run's: a bare or gone root is not "ready" (S1)
            state_, words = "reading", "Static is still reading this folder."
        elif n:
            state_, words = "ready", f"Ready: {n} {'file' if n == 1 else 'files'} in your library."
        elif i == 0:
            state_, words = "ready", "Empty for now: Get & play saves what it downloads here."
        elif i == free:  # Static's own folder, not a drive anybody could plug in
            state_, words = "ready", "Empty for now: a free film is saved here when you press Play."
        else:
            state_, words = "empty", ("Nothing found here yet, which is fine for a new library. If your films should "
                                      "be here, check that the drive is plugged in and the folder's name is right.")
        out.append({"name": name, "state": state_, "words": words})
    return out


# Day 32, round 2: the guide's last page had two cards both called "Downloads" (the folder, green, and the client, red)
CLIENT = "Download client (VPN)"


async def _downloads(state: Any) -> dict[str, Any]:
    try:
        version = await asyncio.wait_for(state.qbit.version(), 5)
    except Exception:  # noqa: BLE001 - any failure is "not reachable", said in words (app/grab.py says why)
        if await grab.refused(state) == "vpn":  # it just didn't answer: why (app/grab.py; "vpn" only on evidence)
            # Never set up is a choice, not something to mend: no amber mark for it (docs/NEWCOMER-TEST.md).
            never = not await asyncio.to_thread(grab.ever_seen, state)
            return {"name": CLIENT, "state": "off" if never else "look", "vpn": True, "never": never,
                    "words": f"{grab.VPN_OFF}: the download client runs behind it. {grab.VPN_HOW}"}
        return {"name": CLIENT, "state": "broken", "words": "The download client isn't answering. Settings → Health "
                "shows why."}
    return {"name": CLIENT, "state": "ok", "words": f"The download client is connected (qBittorrent {version})."}


def _sources(state: Any) -> list[dict[str, Any]]:
    """Each source as Connections lists it (day 32, docs/SOURCES.md): the bundled public-domain ones with their one
    click, the saved indexers and magnet lists, and a local index nobody set up, said as such."""
    from app.routers.search import catalogs

    rows = [{"id": c["id"], "name": c["name"], "public": bool(c.get("public")), "on": c.get("on", True),
             "local": bool(c.get("local")), "kind": "public" if c.get("public") else "local" if c.get("local")
             else "index" if c.get("url") else "list",
             "words": c.get("words") or ("A magnet list: " + str(c["items"]) + " links." if not c.get("url")
                                         else "An indexer you added.")}
            for c in catalogs(state, None)]
    return sorted(rows, key=lambda r: not r["public"])  # the one-click public-domain source first


async def _access_rows(state: Any) -> list[dict[str, str]]:
    try:
        return access.health_rows(await asyncio.wait_for(access.view(state), 8))
    except Exception:  # noqa: BLE001 - the cards are optional; the guide says so
        return []


@router.get("")
async def firstrun_view(state: StateDep, session: AdminDep) -> dict[str, Any]:
    """Everything the guide shows, in its words; never a secret."""
    store = await asyncio.to_thread(connectors.of, state)
    keys = [{"name": c["name"], "label": c["label"], "use": c["use"], "ready": c["ready"],
             "without": WITHOUT.get(c["name"], "")} for c in await asyncio.to_thread(store.view)
            if c["fields"]]  # a connection with no key to add (the chart) is not a missing key
    rows, downloads, libraries, sources, drives = await asyncio.gather(
        _access_rows(state), _downloads(state), asyncio.to_thread(folders, state), asyncio.to_thread(_sources, state),
        offered(state))
    by = {r["id"]: r for r in rows}
    working = grab.working(state)
    steps = [dict(s) for s in STEPS]
    steps[0]["text"] = steps[0]["text"].replace(
        "You're the administrator:", f"You're the administrator, and your user name is {session.username}:")
    # Home's free films step aside once the library has a film of its own (freefilms.shelf), so the last page must not
    # send anybody there for them (docs/NEWCOMER-TEST.md): with downloads off, those files are what plays.
    own = await asyncio.to_thread(freefilms.household_has_films, state)
    free = freefilms.enabled(state) and not own
    if downloads.get("never"):  # it plays films as it is; downloads are an extra this person hasn't chosen
        steps[-1] = {**steps[-1], "title": "Ready to watch",
                     "text": ("Your own files and the free films play already. " if free
                              else "Your own files play already. ") + f"{grab.VPN_OFF}."}
    elif downloads["state"] != "ok" or not working:
        # Day 32: never "Everything's ready" beside a download client that is down, or with nothing to grab from.
        off = grab.VPN_OFF if downloads.get("vpn") else "Downloads are off for now"
        steps[-1] = {**steps[-1], "title": "Almost ready",
                     "text": (f"{off}, so Get & play can't fetch films yet. " if downloads["state"] != "ok"
                              else "Add a source so Get & play has something to grab. ")
                     + ("The free films on Home and your own files play already." if free
                        else "Your own files play already.")}
    vpn = by.get("connector-vpn")
    if downloads.get("vpn") and (vpn or {}).get("state") == "unknown":
        vpn = None  # the client's card already says no VPN is set up; "can't check without the helper" only muddles it
    return {
        "steps": steps,
        "free": free,  # the last page's button goes to Home's free films instead of an empty Search
        "own": own and (downloads["state"] != "ok" or not working),  # ... or to the library, till it can fetch
        "sources": sources,
        "working": len(working),
        "grab": {"state": "ok" if working else "look",
                 "words": ("Get & play asks " + ", ".join(working) + ".") if working else grab.NO_SOURCE_WORDS},
        "pending": await asyncio.to_thread(pending, state.db),
        "libraries": libraries,
        "library_note": state.indexer.note(),  # the library's problem in plain words (the scan's), or None
        "drives": drives,  # may films go to another drive? The list is a question of its own, as a drive may sleep
        "downloads": downloads,
        "vpn": vpn,
        "outside": [r for r in rows if r["id"] in ("connector-tailscale", "connector-cloudflare")],
        "keys": keys,
    }


@router.post("/done")
async def finish(state: StateDep, _: AdminCsrfDep) -> dict[str, bool]:
    """Done or skipped: the guide doesn't open again by itself."""
    await asyncio.to_thread(state.db.set_setting, PENDING, "0")
    return {"pending": False}


@router.post("/again")
async def again(state: StateDep, _: AdminCsrfDep) -> dict[str, bool]:
    """Settings' "Run setup again": the guide opens at the next start, or now."""
    await asyncio.to_thread(state.db.set_setting, PENDING, "1")
    return {"pending": True}
