"""The App Store demo's seed (day 39, docs/APP-STORE-DEMO.md): everything the demo will ever show, saved once.

    python scripts/demo/seed.py [--out ~/.local/share/clearstream-demo/seed] [--from DIR] [--skip-films]

Writes, from this tree's app/freefilms.py FILMS alone:

* ``free-films/<Title (Year)>.mp4``: each free film from the Internet Archive (or copied from ``--from``), kept only
  when its size and the archive's SHA-1 match FILMS (a mismatch is deleted and reported);
* ``meta/<imdb>.json``: Cinemeta's details of each, with the trailers (YouTube) and the cast/genre links taken out;
* ``art/<sha>.<ext>`` and ``art/index.json`` ({url: {"file", "type"}}): every picture the demo's pages ask for, the
  Metahub posters (small, medium, large) and each film's own poster, backdrop and logo on the catalog's artwork hosts.

The running demo answers Cinemeta and every picture from these files (app/demo.py ``SeedTransport``); its container has
no route out. Run on the host (it needs the internet); safe to run again: what's already there and right is kept.
Prints one JSON line: films, metas, images, and anything missing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.artwork import allowed, canonical
from app.entertainment import BASE_URL
from app.freefilms import FILMS, Film

DEFAULT_OUT = Path.home() / ".local/share/clearstream-demo/seed"
AGENT = "clearstream-demo-seed/1"
CHUNK = 1 << 20
DROPPED = ("trailers", "trailerStreams", "links")  # YouTube, and links that search the whole catalog
TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}


def sha1_of(path: Path) -> str:
    digest = hashlib.sha1()  # noqa: S324 - the archive's own checksum, not a security use
    with path.open("rb") as f:
        while block := f.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def right(path: Path, film: Film) -> bool:
    return path.is_file() and path.stat().st_size == film.size and (not film.sha1 or sha1_of(path) == film.sha1)


def film_file(http: httpx.Client, film: Film, films: Path, source: Path | None) -> str | None:
    """The film in place and right, or why not."""
    target = films / film.file_name
    if target.is_file() and target.stat().st_size == film.size and right(target, film):
        return None
    part = target.with_name(target.name + ".part")
    part.unlink(missing_ok=True)
    mine = source / film.file_name if source else None
    if mine is not None and right(mine, film):
        shutil.copyfile(mine, part)
    else:
        with http.stream("GET", film.download_url, follow_redirects=True, timeout=60) as resp:
            if resp.status_code != 200:
                return f"archive answered {resp.status_code}"
            with part.open("wb") as out:
                for block in resp.iter_bytes(CHUNK):
                    out.write(block)
    if not right(part, film):
        part.unlink(missing_ok=True)
        return "size or SHA-1 differs from FILMS"
    part.replace(target)
    return None


def meta_of(http: httpx.Client, film: Film) -> dict[str, Any]:
    resp = http.get(f"{BASE_URL}/meta/movie/{film.imdb}.json", follow_redirects=True, timeout=30)
    resp.raise_for_status()
    meta = resp.json()["meta"]
    if not isinstance(meta, dict) or meta.get("id") != film.imdb:
        raise ValueError("Cinemeta answered another title")
    for key in DROPPED:
        meta.pop(key, None)
    return meta


def pictures(film: Film, meta: dict[str, Any]) -> list[str]:
    """Every picture of the film the demo's pages ask for (canonical, on the artwork hosts)."""
    urls = [f"https://images.metahub.space/poster/{size}/{film.imdb}/img" for size in ("small", "medium", "large")]
    urls += [meta[k] for k in ("poster", "background", "logo") if isinstance(meta.get(k), str)]
    return list(dict.fromkeys(canonical(u) for u in urls if allowed(u)))


def picture(http: httpx.Client, url: str, art: Path) -> dict[str, str]:
    resp = http.get(url, follow_redirects=True, timeout=30)
    resp.raise_for_status()
    kind = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind not in TYPES or len(resp.content) < 100:
        raise ValueError(f"not a picture ({kind or 'no type'})")
    name = f"{hashlib.sha256(url.encode()).hexdigest()[:24]}.{TYPES[kind]}"
    (art / name).write_bytes(resp.content)
    return {"file": name, "type": kind}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--from", dest="source", type=Path, help="a folder already holding some of the films")
    ap.add_argument("--skip-films", action="store_true", help="details and pictures only")
    args = ap.parse_args(argv)
    out: Path = args.out.expanduser()
    films, metas, art = out / "free-films", out / "meta", out / "art"
    for d in (films, metas, art):
        d.mkdir(parents=True, exist_ok=True)
    index_path = art / "index.json"
    index: dict[str, dict[str, str]] = json.loads(index_path.read_text()) if index_path.is_file() else {}
    missing: dict[str, str] = {}
    with httpx.Client(headers={"user-agent": AGENT}) as http:
        for film in FILMS:
            try:
                meta = meta_of(http, film)
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                missing[f"meta {film.imdb}"] = repr(exc)[:160]
                continue
            (metas / f"{film.imdb}.json").write_text(json.dumps({"meta": meta}, ensure_ascii=False))
            for url in pictures(film, meta):
                if url in index and (art / index[url]["file"]).is_file():
                    continue
                try:
                    index[url] = picture(http, url, art)
                except (httpx.HTTPError, ValueError) as exc:
                    missing[url] = repr(exc)[:160]
            index_path.write_text(json.dumps(index, indent=1, sort_keys=True))
        if not args.skip_films:
            for film in FILMS:
                try:
                    why = film_file(http, film, films, args.source)
                except (httpx.HTTPError, OSError) as exc:
                    why = repr(exc)[:160]
                if why:
                    missing[film.file_name] = why
    ready = sorted(p.name for p in films.glob("*.mp4"))
    print(json.dumps({"out": str(out), "films": len(ready), "metas": len(list(metas.glob("tt*.json"))),
                      "images": len(index), "missing": missing}))
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
