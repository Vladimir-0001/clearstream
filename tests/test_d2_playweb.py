"""Day 2, play-web (docs/PLAY-NOW.md "Day 2: user-team fixes"): a web release's source reads "Web release", not
"Streaming", wherever a viewer sees it (the rights question, Play's wait line, the chooser). The user team read
"Full HD 1080p · Streaming" on the consent dialog as "it is streaming now"."""

import pytest

from app.releases import Target, build_release, describe, match_release, parse_quality

MOVIE = Target("movie", "tt0133093", "The Matrix", "1999", "United States")


class _Result:
    provider, provider_name, indexer = "catalog_x", "Index", "Indexer"
    torrent_url, magnet_url, size_bytes, seeders, leechers, published = None, None, 2 << 30, 40, 3, None
    imdb_id = "tt0133093"

    def __init__(self, title):
        self.title = title


@pytest.mark.parametrize("name", [
    "The.Matrix.1999.1080p.WEBRip.x264-GRP",
    "The.Matrix.1999.1080p.WEB-DL.DDP5.1.H.264-GRP",
    "The.Matrix.1999.1080p.WEB.h264-GRP",
])
def test_web_sources_read_as_a_web_release_never_streaming(name):
    release = build_release(_Result(name), match_release(name, MOVIE, imdb_id=_Result.imdb_id))
    assert release["member_label"] == "Full HD 1080p · Web release"
    assert "Streaming" not in release["member_label"] and "Streaming" not in release["summary"]


def test_the_detailed_summary_names_the_kind_of_web_copy():
    def summary(name):
        return describe(parse_quality(name.lower().replace(".", " ").replace("-", " ").split(), None, name))

    assert summary("The.Matrix.1999.1080p.WEBRip.x264-GRP").startswith("Web rip")
    assert summary("The.Matrix.1999.1080p.WEB-DL.x264-GRP").startswith("Web download (WEB-DL)")
    assert summary("The.Matrix.1999.1080p.BluRay.x264-GRP").startswith("Blu-ray")
