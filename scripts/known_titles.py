#!/usr/bin/env python3
"""Build app/known_titles.json: well-known films that Cinemeta's own search can't find by their exact title
(bugfinder #108, docs/KNOWN-TITLES.md).

Cinemeta's search leaves out many early films and shorts ("A Trip to the Moon", "Big Buck Bunny", "M") although its
meta-by-id answer has them. This script asks Wikidata (CC0) for well-known films, shorts and animated films, adds our
own free films (app/public_domain_list/list.json), searches Cinemeta for each by its exact name, and keeps only the ones
missing from that search, with what a search card needs: id, name, year, poster, and other names people type.

Run by hand, sequentially and slowly (about 2 requests a second); never at runtime. It sends Cinemeta only public
catalog names and IMDb ids, never anyone's search:

    python3 -I scripts/known_titles.py                 # fetch Wikidata, check Cinemeta, write app/known_titles.json
    python3 -I scripts/known_titles.py --check-only    # say how many the current file holds that search now finds
"""

from __future__ import annotations

import argparse
import csv
import http.client
import io
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "app" / "known_titles.json"
FREE = ROOT / "app" / "public_domain_list" / "list.json"
CINEMETA = "https://v3-cinemeta.strem.io"
WIKIDATA = "https://query.wikidata.org/sparql"
AGENT = "known-titles-build/1 (Static)"
PAUSE = 0.3
# Feature films: the well-known ones, and every decade's early ones (where Cinemeta's search misses most: #108).
# One query per period: Wikidata cuts a long answer off part-way (IncompleteRead) past its 60 s limit.
FEATURES = """SELECT ?imdb ?label ?year ?links WHERE {
  ?film wdt:P31 wd:Q11424; wdt:P345 ?imdb; wikibase:sitelinks ?links; wdt:P577 ?date.
  FILTER(?links >= %d && YEAR(?date) >= %d && YEAR(?date) < %d) BIND(YEAR(?date) AS ?year)
  ?film rdfs:label ?label FILTER(LANG(?label) = "en") }"""
# Shorts (Q24862), silent films (Q226730) and animated films (Q202866), any year.
KINDS = """SELECT ?imdb ?label ?year ?links WHERE {
  ?film wdt:P31 wd:%s; wikibase:sitelinks ?links. FILTER(?links >= %d)
  ?film wdt:P345 ?imdb. OPTIONAL { ?film wdt:P577 ?date. } BIND(YEAR(?date) AS ?year)
  ?film rdfs:label ?label FILTER(LANG(?label) = "en") }"""
QUERIES = [*(FEATURES % (45, start, end) for start, end in [(1960, 1985), (1985, 2000), (2000, 2010), (2010, 3000)]),
           *(FEATURES % (25, start, end) for start, end in [(1800, 1930), (1930, 1945), (1945, 1960)]),
           KINDS % ("Q24862", 12), KINDS % ("Q226730", 12), KINDS % ("Q202866", 12)]
ADULT_GENRES = {"adult", "erotic", "porn", "pornography", "xxx"}


def get(url: str, accept: str = "application/json", data: bytes | None = None) -> bytes | None:
    """The body, None for a 404; three tries, then the error."""
    for attempt in range(3):
        request = urllib.request.Request(  # noqa: S310 - fixed https hosts only (CINEMETA, WIKIDATA)
            url, data=data, headers={"User-Agent": AGENT, "Accept": accept})
        try:
            with urllib.request.urlopen(request, timeout=90) as answer:  # noqa: S310 - https only, as above
                return answer.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if attempt == 2:
                raise
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
        time.sleep(3)
    return None


def wikidata() -> dict[str, dict]:
    """IMDb id -> {name, year}, the best-linked English label for each film."""
    films: dict[str, dict] = {}
    for query in QUERIES:
        body = get(WIKIDATA, "text/csv", urllib.parse.urlencode({"query": query}).encode()) or b""
        print(f"Wikidata: {len(body.splitlines())} rows", file=sys.stderr)
        for row in csv.DictReader(io.StringIO(body.decode())):
            imdb, links = row.get("imdb", ""), int(row.get("links") or 0)
            if re.fullmatch(r"tt\d{5,12}", imdb) and row.get("label") and links >= films.get(imdb, {}).get("links", 0):
                films[imdb] = {"name": row["label"], "year": (row.get("year") or "")[:4], "links": links}
        time.sleep(2)
    return films


def free_films() -> dict[str, dict]:
    items = json.loads(FREE.read_text()).get("items", [])
    return {i["imdb"]: {"name": i["title"], "year": str(i.get("year") or ""), "aliases": i.get("aliases") or []}
            for i in items if isinstance(i, dict) and i.get("imdb")}


def search_ids(name: str) -> list[str]:
    body = get(f"{CINEMETA}/catalog/movie/top/search={urllib.parse.quote(name, safe='')}.json")
    time.sleep(PAUSE)
    metas = json.loads(body).get("metas", []) if body else []
    return [m.get("imdb_id") or m.get("id") for m in metas if isinstance(m, dict)]


def meta(imdb: str) -> dict | None:
    body = get(f"{CINEMETA}/meta/movie/{imdb}.json")
    time.sleep(PAUSE)
    found = json.loads(body).get("meta") if body else None
    return found if isinstance(found, dict) and found.get("name") else None


def adult(found: dict) -> bool:
    genres = found.get("genres") or found.get("genre") or []
    return found.get("adult") is True or any(str(g).strip().casefold() in ADULT_GENRES for g in genres)


def plain(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.sub(r"[^\w\s]", "", "".join(c for c in folded if not unicodedata.combining(c))).split())


def build() -> list[list]:
    candidates = wikidata()
    for imdb, film in free_films().items():
        candidates[imdb] = {**candidates.get(imdb, {}), **film}
    print(f"{len(candidates)} candidates", file=sys.stderr)
    kept: list[list] = []
    for n, (imdb, film) in enumerate(sorted(candidates.items())):
        if n and n % 200 == 0:
            print(f"{n} checked, {len(kept)} missing from search", file=sys.stderr)
        if imdb in search_ids(film["name"]):
            continue
        found = meta(imdb)
        if found is None or adult(found):
            continue  # no meta-by-id either (nothing to open), or adult: never bundled
        name = str(found["name"])
        if plain(name) != plain(film["name"]) and imdb in search_ids(name):
            continue
        aliases = sorted({a for a in [film["name"], *film.get("aliases", [])] if plain(a) != plain(name)})
        year = str(found.get("releaseInfo") or found.get("year") or film.get("year") or "")[:4]
        poster = found.get("poster") if str(found.get("poster") or "").startswith("https://") else None
        kept.append([imdb, name, year, poster, aliases])
    return kept


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check-only", action="store_true", help="count the current file's titles search now finds")
    args = parser.parse_args()
    if args.check_only:
        rows = json.loads(OUT.read_text())["titles"]
        found = [row[0] for row in rows if row[0] in search_ids(row[1])]
        print(f"{len(found)} of {len(rows)} are found by Cinemeta search now: {' '.join(found)}")
        return 0
    rows = build()
    OUT.write_text(json.dumps({"version": 1, "source": "Wikidata (CC0) + app/public_domain_list, checked against "
                               "Cinemeta search; scripts/known_titles.py", "titles": rows},
                              ensure_ascii=False, separators=(",", ":")).replace("],[", "],\n[") + "\n")
    print(f"wrote {len(rows)} titles to {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
