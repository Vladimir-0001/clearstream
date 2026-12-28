"""The public demo's seed (day 39, docs/APP-STORE-DEMO.md): everything the demo will ever show, saved once.

    python scripts/demo/seed.py [--out ~/.local/share/clearstream-demo/seed] [--from DIR] [--skip-films]

What it shows is app/demofilms.py and nothing else: films and one show the Blender Foundation gives away everywhere
under Creative Commons. Their details and pictures come from Git (films.json and art/ beside this file), so every word
is ours. Every picture is a still of the film itself at the second films.json names, cut to size (posters carry the
title), so it has the film's own licence and credit. Writes:

* ``free-films/``: each film and episode as an MP4 every phone plays directly (``ENCODE``), made once with ffmpeg from
  the source demofilms names. A source is used only when its size and SHA-1 are the ones written there; it is read
  from ``--from`` if it's there, else downloaded. ``made.json`` remembers what was made. Subtitles go beside it;
* ``meta/<imdb>.json``: each title's details in Cinemeta's shape, from films.json (a show's with its episodes);
* ``art/<imdb>-{poster,backdrop}.jpg`` and ``art/index.json`` ({url: {"file", "type"}}): those pictures, under every
  address the demo's pages ask for.

The running demo answers Cinemeta and every picture from these files (app/demo.py ``SeedTransport``); its container has
no route out. Safe to run again: a film that's already made is kept. What an older seed held and the list no longer
does is removed from the folders above, so a title taken out of demofilms is gone from the demo too.
Prints one JSON line: films (files that play), metas, images, removed, and anything missing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.demofilms import EPISODES, FILES, TITLES, DemoFilm

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = Path.home() / ".local/share/clearstream-demo/seed"
AGENT = "static-demo-seed/3"
CHUNK = 1 << 20
METAHUB = "https://images.metahub.space"
# Small enough for the door's cap (deployment/demo/door.conf). The busiest seconds count, not the average: without
# -maxrate they reached 4 Mbit/s and the film stopped to load.
ENCODE = ("-map", "0:v:0", "-map", "0:a:0", "-vf", "scale='min(1280,iw)':-2", "-pix_fmt", "yuv420p",
          "-c:v", "libx264", "-preset", "slow", "-b:v", "900k", "-maxrate", "1100k", "-bufsize", "2200k")
SOUND = ("-c:a", "aac", "-b:a", "96k", "-ac", "2", "-map_metadata", "-1", "-map_chapters", "-1",
         "-movflags", "+faststart")


def sha1_of(path: Path) -> str:
    digest = hashlib.sha1()  # noqa: S324 - a file's fingerprint, not a security use
    with path.open("rb") as f:
        while block := f.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def right(path: Path, size: int, sha1: str) -> bool:
    return path.is_file() and path.stat().st_size == size and sha1_of(path) == sha1


def fetch(http: httpx.Client, film: DemoFilm, part: Path) -> str | None:
    """The source saved as ``part``, or why not."""
    url = film.download_url
    if film.asset:  # the studio's own answer about the file holds a link that's good for a while
        found = [v for v in _strings(http.get(url, follow_redirects=True, timeout=60).json())
                 if v.startswith("https://studio.blender.org/files/") and ".mp4" in v]
        if not found:
            return "the studio's page names no file"
        url = found[0]
    with http.stream("GET", url, follow_redirects=True, timeout=60) as resp:
        if resp.status_code != 200:
            return f"the source answered {resp.status_code}"
        with part.open("wb") as out:
            for block in resp.iter_bytes(CHUNK):
                out.write(block)
    return None


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def make(http: httpx.Client, film: DemoFilm, films: Path, source: Path | None) -> str | None:
    """The film in place, made once and remembered in made.json, or why not."""
    target, made_path = films / film.file_name, films.parent / "made.json"
    made: dict[str, dict[str, Any]] = json.loads(made_path.read_text()) if made_path.is_file() else {}
    how = [film.sha1, *ENCODE, *SOUND]
    was = made.get(film.file_name)
    if was and was.get("how") == how and right(target, was["size"], was["sha1"]):
        return None
    if shutil.which("ffmpeg") is None:
        return "making it needs ffmpeg"
    with tempfile.TemporaryDirectory(prefix="hd-", dir=films.parent) as tmp:
        original, new = (source / film.file if source else Path(tmp) / film.file), Path(tmp) / "new.mp4"
        if not original.is_file():
            original = Path(tmp) / film.file
            if why := fetch(http, film, original):
                return why
        if not right(original, film.size, film.sha1):
            return "the source's size or SHA-1 differs from demofilms"
        start = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(original), *ENCODE, "-passlogfile", f"{tmp}/two"]
        for rest in (["-pass", "1", "-an", "-f", "null", "/dev/null"], ["-pass", "2", *SOUND, str(new)]):
            done = subprocess.run([*start, *rest], check=False)  # noqa: S603 - our own arguments, a file we just checked
            if done.returncode != 0:
                return f"ffmpeg stopped with {done.returncode}"
        made[film.file_name] = {"size": new.stat().st_size, "sha1": sha1_of(new), "how": how}
        target.parent.mkdir(parents=True, exist_ok=True)
        new.replace(target)
    made_path.write_text(json.dumps(made, indent=1))
    return None


def drop_old(out: Path) -> list[str]:
    """Remove what the list no longer has from the three folders this script fills; their names."""
    keep = {out / "free-films" / f.file_name for f in FILES}
    keep |= {out / "free-films" / srt.name for srt in HERE.glob("*.srt")}
    keep |= {out / "meta" / f"{t.imdb}.json" for t in TITLES} | {out / "art" / "index.json"}
    keep |= {out / "art" / f"{t.imdb}-{what}.jpg" for t in TITLES for what in ("poster", "backdrop")}
    old = [p for folder in ("free-films", "meta", "art") for p in sorted((out / folder).rglob("*"))
           if p.suffix in {".mp4", ".part", ".srt", ".json", ".jpg"} and p.is_file() and p not in keep]
    for path in old:
        path.unlink()
    made_path = out / "made.json"
    if made_path.is_file():
        made = json.loads(made_path.read_text())
        made_path.write_text(json.dumps({k: v for k, v in made.items() if k in {f.file_name for f in FILES}}, indent=1))
    return [p.name for p in old]


def meta_of(film: DemoFilm, about: dict[str, Any]) -> dict[str, Any]:
    """The film's details as Cinemeta would word them: no ratings, awards or trailers, which are other people's."""
    show: dict[str, Any] = {}
    if film.kind == "series":
        show = {"videos": [{"id": f"{e.imdb}:{e.season}:{e.episode}", "season": e.season, "episode": e.episode,
                            "number": e.episode, "title": e.title, "name": e.title, "overview": said["about"],
                            "released": f"{said['released']}T00:00:00.000Z"}
                           for e, said in zip(EPISODES, about["episodes"], strict=True)]}
    span = f"{film.year}-{EPISODES[-1].year}" if show else film.year
    return {**show, "id": film.imdb, "imdb_id": film.imdb, "type": film.kind, "name": film.title, "year": span,
            "releaseInfo": span, "released": f"{about['released']}T00:00:00.000Z", "runtime": about["runtime"],
            "genres": about["genres"], "genre": about["genres"], "director": about["director"], "cast": about["cast"],
            "description": about["about"], "poster": f"{METAHUB}/poster/small/{film.imdb}/img",
            "background": f"{METAHUB}/background/medium/{film.imdb}/img"}


def pictures(film: DemoFilm) -> dict[str, str]:
    """Every picture address the demo's pages ask for -> the file that answers it."""
    posters = {f"{METAHUB}/poster/{size}/{film.imdb}/img": f"{film.imdb}-poster.jpg"
               for size in ("small", "medium", "large")}
    return {**posters, f"{METAHUB}/background/medium/{film.imdb}/img": f"{film.imdb}-backdrop.jpg"}


def details(out: Path) -> dict[str, str]:
    """Write meta/ and art/ from Git; what's missing. The index is written anew, so an older seed's pictures end."""
    about: dict[str, dict[str, Any]] = json.loads((HERE / "films.json").read_text(encoding="utf-8"))
    index: dict[str, dict[str, str]] = {}
    missing: dict[str, str] = {}
    for film in TITLES:
        if film.imdb not in about:
            missing[f"meta {film.imdb}"] = "not in films.json"
            continue
        meta = json.dumps({"meta": meta_of(film, about[film.imdb])}, ensure_ascii=False)
        (out / "meta" / f"{film.imdb}.json").write_text(meta, encoding="utf-8")
        for url, name in pictures(film).items():
            if not (HERE / "art" / name).is_file():
                missing[url] = f"no art/{name}"
                continue
            shutil.copyfile(HERE / "art" / name, out / "art" / name)
            index[url] = {"file": name, "type": "image/jpeg"}
    (out / "art" / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True))
    return missing


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--from", dest="source", type=Path, help="a folder already holding some of the sources")
    ap.add_argument("--skip-films", action="store_true", help="details and pictures only")
    args = ap.parse_args(argv)
    out: Path = args.out.expanduser()
    films = out / "free-films"
    for d in (films, out / "meta", out / "art"):
        d.mkdir(parents=True, exist_ok=True)
    missing, removed = details(out), drop_old(out)
    for srt in HERE.glob("*.srt"):
        shutil.copyfile(srt, films / srt.name)
    if not args.skip_films:
        with httpx.Client(headers={"user-agent": AGENT}) as http:
            for film in FILES:
                try:
                    why = make(http, film, films, args.source)
                except (httpx.HTTPError, OSError, ValueError) as exc:
                    why = repr(exc)[:160]
                if why:
                    missing[film.file_name] = why
    ready = sorted(p.name for p in films.rglob("*.mp4"))
    images = len(json.loads((out / "art" / "index.json").read_text()))
    print(json.dumps({"out": str(out), "films": len(ready), "metas": len(list((out / "meta").glob("tt*.json"))),
                      "images": images, "removed": removed, "missing": missing}))
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
