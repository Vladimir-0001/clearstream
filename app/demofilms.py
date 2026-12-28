"""Day 39 (docs/APP-STORE-DEMO.md "The films"): what the public demo shows, and nothing else.

The demo is open to the whole world, so "public domain in the US" isn't enough there: elsewhere the term usually runs
from the makers' deaths. Every title here is one its own rights holder, the Blender Foundation, gives away everywhere
under a Creative Commons Attribution licence. ``page`` is the holder's own page that says so (read by a person on
2026-12-26, never the Internet Archive's listing), and it's where a card's licence links. Where the page names no
version (Charge, Caminandes) the version is the one in the film's own end credits, else the studio's terms (4.0).

An ordinary install keeps app/freefilms.py ``FILMS``; ``freefilms.listed()`` picks between the two. The demo itself
fetches nothing: scripts/demo/seed.py makes these files on another computer, each from the source named here
(``size`` and ``sha1`` are the source's), and the demo's container has no way out.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.freefilms import CC_BY_3, Film

CC_BY_4 = "https://creativecommons.org/licenses/by/4.0/"
STUDIO = "https://studio.blender.org"
COMMONS = "https://upload.wikimedia.org/wikipedia/commons"
SHELF_TEXT = "Openly licensed films from Blender Studio. Each card says what its licence is."
SHELF_SOURCE = ("Blender Studio", f"{STUDIO}/films/")  # the words in SHELF_TEXT that link, and where to


@dataclass(frozen=True)
class DemoFilm(Film):
    """``file``: the source's name in the seed's ``--from`` folder. ``ia`` is empty: nothing is on the Archive."""

    page: str = ""  # the rights holder's page with the licence
    asset: int = 0  # Blender Studio's number for the file, where the studio itself offers the download
    url: str = ""  # else the same film on Wikimedia Commons (the licence is still ``page``'s)
    kind: str = "movie"
    season: int = 0
    episode: int = 0

    @property
    def source_url(self) -> str:
        return self.page

    @property
    def download_url(self) -> str:
        return self.url or f"{STUDIO}/projects/api/assets/{self.asset}/?site_context=featured_artwork"

    @property
    def file_name(self) -> str:
        if self.episode:  # inside the show's own folder, as a household keeps one
            return f"{SERIES.title}/Season {self.season:02}/{SERIES.title} S{self.season:02}E{self.episode:02}.mp4"
        if self.kind == "series":  # the show's card is ready when its first episode is here
            return EPISODES[0].file_name
        return super().file_name


def _film(imdb: str, title: str, year: str, minutes: int, file: str, size: int, sha1: str, licence: str, page: str,
          credit: str, *, asset: int = 0, url: str = "", episode: int = 0) -> DemoFilm:
    return DemoFilm(imdb, title, year, minutes, "", file, size, licence, CC_BY_3 if licence == "CC BY 3.0" else CC_BY_4,
                    sha1, f"© Blender Foundation · {credit}", page, asset, f"{COMMONS}/{url}" if url else "",
                    kind="series" if episode else "movie", season=1 if episode else 0, episode=episode)


# The first three are bright: Home opens with one of them (app.js featureFromLibrary).
FILMS: tuple[DemoFilm, ...] = (
    _film("tt1254207", "Big Buck Bunny", "2008", 10, "big-buck-bunny.webm", 93_192_761,
          "3096a80344ae133cb0a1264861bcb601cb57eb0b", "CC BY 3.0", "https://peach.blender.org/about/",
          "peach.blender.org", url="8/88/Big_Buck_Bunny_alt.webm"),
    _film("tt9249278", "Spring", "2019", 8, "spring.webm", 81_781_205,
          "1019c65769c155771bc178a10372e958ce4ee1fc", "CC BY 4.0", f"{STUDIO}/projects/spring/pages/about/",
          "studio.blender.org/spring", url="a/a5/Spring_-_Blender_Open_Movie.webm"),
    _film("tt1727587", "Sintel", "2010", 15, "sintel.mp4", 224_702_298,
          "d4c30172cf1bad7c2c7dfce3a39edfb1c769829e", "CC BY 3.0", "https://durian.blender.org/sharing/",
          "durian.blender.org", asset=1191),
    _film("tt15804252", "Sprite Fright", "2021", 11, "sprite-fright.webm", 163_112_027,
          "96272c5fc18813b4928e3fc06088f6c211a3306c", "CC BY 4.0", f"{STUDIO}/projects/sprite-fright/pages/about/",
          "studio.blender.org/sprite-fright", url="7/74/Sprite_Fright_-_Open_Movie_by_Blender_Studio.webm"),
    _film("tt29100749", "Wing It!", "2023", 4, "wing-it.webm", 36_196_718,
          "ed4413be967c5333bb70251e3ddfdb38d42c7643", "CC BY 4.0", f"{STUDIO}/projects/wing-it/pages/licensing/",
          "studio.blender.org/wing-it", url="3/38/WING_IT%21_-_Blender_Open_Movie-full_movie.webm"),
    _film("tt13716914", "Coffee Run", "2020", 3, "coffee-run.webm", 29_260_881,
          "80327755a3c4fe9f61aa636fb36afb14a4b9df25", "CC BY 4.0", f"{STUDIO}/projects/coffee-run/pages/licensing/",
          "studio.blender.org/coffee-run", url="3/3f/Coffee_Run_-_Blender_Open_Movie-full_movie.webm"),
    _film("tt2285752", "Tears of Steel", "2012", 12, "tears-of-steel.mp4", 505_533_124,
          "b15610afd5d6f7c07f7dcd1e8f40af0cfedd1df6", "CC BY 3.0", "https://mango.blender.org/sharing/",
          "mango.blender.org", asset=42),
    _film("tt24787066", "Charge", "2022", 4, "charge.webm", 223_478_979,
          "b5b16910b48e4fdc5a68c94adba7101303189e2b", "CC BY 4.0", f"{STUDIO}/projects/charge/",
          "studio.blender.org/charge", url="7/7a/Charge_-_Blender_Open_Movie-full_movie.webm"),
    _film("tt5243642", "Glass Half", "2015", 3, "glass-half.mp4", 65_761_189,
          "1fd464c3f493f0c048b63f09050574908d246d3f", "CC BY 3.0", f"{STUDIO}/projects/glass-half/pages/licensing/",
          "studio.blender.org/glass-half", asset=141),
    _film("tt0807840", "Elephants Dream", "2006", 11, "elephants-dream.mp4", 545_538_641,
          "7ec19cea8b907271f9c1a7768ff2b8416bf3477c", "CC BY 4.0", f"{STUDIO}/projects/elephants-dream/?asset=1065",
          "orange.blender.org", asset=1065),
)

# A show, so a visitor meets episodes and Next too. ``SERIES`` is its card; the files are ``EPISODES``.
SERIES = DemoFilm("tt6059374", "Caminandes", "2013", 7, "", "", 0, "CC BY", CC_BY_3,
                  credit="© Blender Foundation · caminandes.com", page=f"{STUDIO}/projects/caminandes-3/",
                  kind="series")
EPISODES: tuple[DemoFilm, ...] = (
    _film("tt6059374", "Llama Drama", "2013", 2, "caminandes-1.mp4", 34_169_004,
          "17e4122d369cedff42b2f372eb94ef5d832f09a3", "CC BY 3.0", f"{STUDIO}/projects/caminandes-2/?asset=2362",
          "caminandes.com", asset=2362, episode=1),
    _film("tt6059374", "Gran Dillama", "2013", 2, "caminandes-2.mp4", 116_672_105,
          "0c379462f65238d12b816d3b1f9f7317188a6f90", "CC BY 3.0", f"{STUDIO}/projects/caminandes-2/?asset=2363",
          "caminandes.com", asset=2363, episode=2),
    _film("tt6059374", "Llamigos", "2016", 3, "caminandes-3.mp4", 138_945_811,
          "421a2d931d3994030ce7589cced5a1ee04187e2b", "CC BY 4.0", f"{STUDIO}/projects/caminandes-3/?asset=2417",
          "caminandes.com", asset=2417, episode=3),
)

TITLES: tuple[DemoFilm, ...] = (*FILMS, SERIES)  # the cards
FILES: tuple[DemoFilm, ...] = (*FILMS, *EPISODES)  # what plays
