"""Day 35 UI Pass Batches B + C backend tests.

Covers:
- Subtitle ripper/encoder handle stripping in app/subtitles.py (Batch B1: "(GuiVGA)" -> clean label).
- Downloads catalog poster lookup in app/display.py and Torrent model in app/routers/torrents.py (Batch B6),
  including family-safe adult filtering and URL scheme validation.
"""

from __future__ import annotations

from app.entertainment import Title
from app.releases import normalize
from app.routers.torrents import Torrent
from app.subtitles import _label


def _title(
    tid: str,
    title: str,
    *,
    kind: str = "movie",
    year: str = "2011",
    poster: str | None = "https://image.tmdb.org/t/p/w500/drive.jpg",
    adult: bool = False,
) -> Title:
    return Title(
        id=tid,
        kind=kind,
        title=title,
        year=year,
        rating="",
        runtime="",
        description="",
        poster=poster,
        backdrop=None,
        genres=[],
        cast=[],
        directors=[],
        country="",
        adult=adult,
        episodes=[],
        trailer=None,
    )


def test_subtitle_label_strips_ripper_handles_and_keeps_real_variants() -> None:
    # Standalone ripper tag in track title becomes clean language + Forced.
    assert _label("por", "GuiVGA", forced=True, hearing=False) == "Portuguese (Forced)"
    # Parenthesized ripper tag inside track title is stripped while keeping Forced.
    assert _label("por", "Portuguese (GuiVGA)", forced=True, hearing=False) == "Portuguese (Forced)"
    assert _label("eng", "English [SubsPlease]", forced=False, hearing=True) == "English (SDH)"
    # Genuine regional/accessibility qualifiers are preserved.
    assert _label("por", "Portuguese (Brazil)", forced=False, hearing=False) == "Portuguese (Brazil)"
    assert _label("spa", "Spanish (Latin America)", forced=False, hearing=False) == "Spanish (Latin America)"
    assert _label("eng", "English (SDH)", forced=False, hearing=True) == "English (SDH)"
    assert _label("jpn", "Signs & Songs", forced=True, hearing=False) == "Japanese (Signs & Songs) (Forced)"
    from app.subtitles import _looks_like_ripper_tag

    assert _looks_like_ripper_tag("GuiVGA") is True
    assert _looks_like_ripper_tag("SubsPlease") is True
    assert _looks_like_ripper_tag("Group24") is True
    assert _looks_like_ripper_tag("Forced") is False
    assert _looks_like_ripper_tag("SDH") is False
    assert _looks_like_ripper_tag("Brazil") is False


def test_download_poster_matches_clean_catalog_url_and_blocks_ambiguous_adult_or_local() -> None:
    from app.display import download_poster
    drive = _title("tt0780504", "Drive", year="2011", poster="https://image.tmdb.org/t/p/w500/drive.jpg")
    drive_1997 = _title("tt0116147", "Drive", year="1997", poster="https://image.tmdb.org/t/p/w500/drive97.jpg")
    brannock = _title("tt8100010", "Brannock", kind="series", year="2022", poster="https://image.tmdb.org/t/p/w500/brannock.jpg")
    local_only = _title("tt0000001", "LocalLeak", year="2020", poster="/downloads/private/poster.jpg")
    adult_title = _title("tt0000002", "XXX Movie", year="2020", poster="https://image.tmdb.org/t/p/w500/xxx.jpg")
    flagged_catalog = _title("tt0000003", "Quiet Flagged", year="2020", poster="https://image.tmdb.org/t/p/w500/f.jpg", adult=True)
    untrusted_host = _title("tt0000004", "SSRF Host", year="2020", poster="https://evil.example/poster.jpg")

    catalog = {
        normalize("Drive"): [drive, drive_1997],
        normalize("Brannock"): [brannock],
        normalize("LocalLeak"): [local_only],
        normalize("XXX Movie"): [adult_title],
        normalize("Quiet Flagged"): [flagged_catalog],
        normalize("SSRF Host"): [untrusted_host],
    }

    # Unique match by year resolves cached allowlisted HTTPS poster.
    assert download_poster("Drive.2011.1080p.BluRay.x264-GRP", catalog) == drive.poster
    # Series match with episode marker resolves series poster.
    assert download_poster("Brannock.S02E03.1080p.WEB-DL", catalog) == brannock.poster
    # Ambiguous title without year returns None instead of guessing.
    assert download_poster("Drive.1080p.BluRay", catalog) is None
    # Non-HTTP(S) paths are never returned (no local filesystem path leak).
    assert download_poster("LocalLeak.2020.1080p.WEB", catalog) is None
    # Non-allowlisted artwork hosts are rejected via app.entertainment.artwork().
    assert download_poster("SSRF.Host.2020.1080p.WEB", catalog) is None
    # Adult-flagged download names and catalog-flagged adult titles never receive a poster.
    assert download_poster("XXX.Movie.2020.1080p.XXX", catalog) is None
    assert download_poster("Quiet.Flagged.2020.1080p.WEB", catalog) is None


def test_torrent_model_carries_optional_poster() -> None:
    base = dict(
        hash="a" * 40,
        name="Drive (2011)",
        state="uploading",
        progress=1.0,
        size=1024,
        downloaded=1024,
        uploaded=0,
        dlspeed=0,
        upspeed=0,
        eta=None,
        ratio=0.0,
        num_seeds=1,
        num_leechs=0,
        added_on=1700000000,
        save_path=None,
        paused=False,
    )
    without = Torrent(**base)
    assert without.poster is None
    with_poster = Torrent(**base, poster="https://image.tmdb.org/t/p/w500/drive.jpg")
    assert with_poster.poster == "https://image.tmdb.org/t/p/w500/drive.jpg"
