"""Family-safe sources (docs/FAMILY-SAFE.md): adult releases never reach a person through Clearstream unless an
administrator turns "Show adult results" on, and never a member, whatever the setting.

Torrent indexes, and most of all the local index (Bitmagnet, a DHT crawler), are full of adult releases, and the
catalog's own adult rule (``entertainment.is_adult``) never sees them: they have no catalog entry. Three signals, each
from what the source itself says, checked where its answer is read (``providers/catalog.py``):

- the Torznab category: 6000-6999 is XXX (Jackett, Prowlarr, Rackett publish it as an attr and a ``<category>``);
- the source's own classification: Bitmagnet's ``<category>xxx</category>`` (it files them under 8000, not 6000:
  checked on production's index, 2026-12-04);
- the name (``adult_name``): a short list of markers adult releases carry and normal films and shows don't. It is
  deliberately narrow (tests/test_family_safe.py runs it over a corpus of ordinary names that must pass): "Sex
  Education", "Basic Instinct" and the *xXx* films are not adult releases.

Only counts are ever logged, never a name.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import Any

log = logging.getLogger(__name__)

SETTING = "family.show_adult"  # settings table: "1" when the administrator turned "Show adult results" on
ADULT_FIRST, ADULT_LAST = 6000, 6999  # Torznab's XXX group
CLASSES = frozenset({"xxx", "adult", "porn"})  # a source's own classification (Bitmagnet: "xxx")

# Studios and sites whose names are not ordinary words (joined as release names write them). "Vixen", "Babes",
# "Private", "Penthouse", "Playboy", "Hustler", "Wicked" and "Evil Angel" are left out: each is also a normal title.
_STUDIOS = (
    "brazzers", "realitykings", "naughtyamerica", "bangbros", "blackedraw", "tushy", "tushyraw", "teamskeet",
    "nubiles", "metart", "mofos", "faketaxi", "fakehub", "puretaboo", "adulttime", "evilangel", "julesjordan",
    "elegantangel", "digitalplayground", "21sextury", "sexart", "pornhub", "onlyfans", "manyvids", "clips4sale",
    "letsdoeit", "twistys", "ddfnetwork", "passionhd", "spizoo", "familystrokes", "brattysis", "exxxtrasmall",
    "pornstar", "pornstars",
)
_WORDS = re.compile(
    r"\b(?:" + "|".join(_STUDIOS) + r"|hentai|jav|fc2 ?ppv|(?:porn|xxx) parody|siterip)\b"
)
# Scene releases of adult studios name the day as two-digit "YY MM DD" right after the studio ("Studio.23.05.12.");
# television's daily shows use a four-digit year ("Show.2023.05.12.").
_SCENE_DATE = re.compile(r"^[a-z][a-z0-9]{2,} \d{2} (?:0[1-9]|1[0-2]) (?:0[1-9]|[12]\d|3[01]) \S")
# "XXX" in capitals after the name, as adult releases mark themselves ("Name.XXX.1080p"); never leading, where it is
# the *xXx* films ("XXX.2002", "XXX.State.of.the.Union"), nor after "The" ("The.XXX.Trilogy").
_XXX = re.compile(r"(?<!^)(?<!\bThe )\bXXX\b")
_SEPARATORS = re.compile(r"[\s._\-\[\]()+]+")
# The leading [group]/【site】 tags and "www.site.tld - " prefixes releases._clean_name drops before matching: the XXX
# rule reads the name after them, so "[YTS.MX] XXX 2002" is the film (#419 review S1). Studio words still read it all.
_LEADING_TAG = re.compile(r"^\s*(?:\[[^\]]{0,80}\]|【[^】]{0,80}】)\s*[-_.]?\s*")
_LEADING_SITE = re.compile(r"^\s*(?:www\.)?[a-z0-9-]+\.(?:com|org|net|to|io|me|cc|ws)\s*[-_.]+\s*", re.I)


def _spaced(name: str) -> str:
    return _SEPARATORS.sub(" ", name).strip()


def _untagged(name: str) -> str:
    previous = None
    while previous != name:
        previous = name
        name = _LEADING_SITE.sub("", _LEADING_TAG.sub("", name))
    return name


def adult_name(name: str | None) -> bool:
    """Does this release name mark itself as adult? Narrow on purpose (module docstring)."""
    if not name:
        return False
    spaced = _spaced(name[:500])
    if _XXX.search(_spaced(_untagged(name[:500]))):
        return True
    folded = spaced.casefold()
    return bool(_WORDS.search(folded) or _SCENE_DATE.search(folded))


def adult_category(value: str | None) -> bool:
    """A Torznab category (a number) or a source's classification (Bitmagnet's "xxx") that says adult."""
    text = (value or "").strip()
    if text.isascii() and text.isdigit() and len(text) <= 6:
        return ADULT_FIRST <= int(text) <= ADULT_LAST
    return text.casefold() in CLASSES


def unclassified(categories: Iterable[str]) -> bool:
    """Bitmagnet could not tell what it is: only its "Unknown" class (Torznab 8000-8999, "Other"), or nothing at all.
    Adult releases its classifier missed land here, so a search without a media type leaves these out unless allowed
    (the lead's day-32 decision); a typed lookup never gets them (it asks for 2000 or 5000)."""
    for c in categories:
        text = c.strip().casefold()
        if text.isascii() and text.isdigit() and len(text) <= 6:
            if not 8000 <= int(text) <= 8999:
                return False
        elif text and text not in {"unknown", "other"}:
            return False
    return True


def adult(name: str | None, categories: Iterable[str] = ()) -> bool:
    return any(adult_category(c) for c in categories) or adult_name(name)


def show_adult(db: Any) -> bool:
    """The administrator's "Show adult results" (off by default, and on a fresh install)."""
    try:
        return db.get_setting(SETTING) == "1"
    except Exception:  # noqa: BLE001 - a busy or broken database never shows adult results
        log.warning("family setting unreadable; adult results stay hidden")
        return False


def allowed(state: Any, username: str | None) -> bool:
    """May this person see adult results? Only an administrator, and only with "Show adult results" on."""
    return bool(username) and state.auth.is_admin(username) and show_adult(state.db)


def counted(where: str, removed: int, *, source: str | None = None) -> None:
    """Log how many adult results were left out (a count, never a name)."""
    if removed:
        log.info("adult results filtered", extra={"where": where, "source": source, "filtered": removed})
