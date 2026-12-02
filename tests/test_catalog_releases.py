"""Release classification, chooser order and the member-safe label (live audit round 2)."""

from app.releases import Target, build_release, compatibility, group, match_release, parse_quality
from tests.test_releases import _rel

MOVIE = Target("movie", "tt1375666", "Inception", "2010", "United States")


def _quality(name):
    tokens = name.lower().replace(".", " ").replace("-", " ").split()
    return parse_quality(tokens, "mkv" if name.endswith("mkv") else None, name)


def test_av1_and_vp9_are_not_described_as_h264():
    av1 = compatibility(_quality("Inception.2010.1080p.WEB-DL.AV1.Opus-GRP.mkv"))
    assert av1["level"] == "external"
    assert "H.264" not in av1["reason"] and "AV1 video" in av1["reason"] and "re-encodes" in av1["reason"]
    assert "iPhone" in av1["reason"]
    vp9 = compatibility(_quality("Inception.2010.1080p.WEB.VP9.mkv"))
    assert vp9["level"] == "external" and "VP9 video" in vp9["reason"]
    hevc = compatibility(_quality("Inception.2010.1080p.BluRay.x265-GRP"))
    assert hevc["level"] == "external" and "Safari" in hevc["reason"]
    h264 = compatibility(_quality("Inception.2010.1080p.BluRay.x264-GRP"))
    assert h264["level"] == "likely" and "H.264" in h264["reason"]
    unstated = compatibility(_quality("Inception 2010 1080p"))
    assert "isn't stated" in unstated["reason"]


def test_recommended_choice_comes_first():
    choices = group([_rel("a 2160p", "2160", 40, 50), _rel("b 1080p", "1080", 8, 6), _rel("c 720p", "720", 3, 9)])
    assert choices[0]["recommended"] and choices[0]["tier"] == "1080"
    assert [c["tier"] for c in choices[1:]] == ["2160", "720"]  # the rest keep their quality order


def test_member_label_has_no_release_internals():
    class Result:
        title = "Inception.2010.2160p.UHD.BluRay.x265.10bit.HDR.DTS-HD.MA.5.1-SWTYBLZ"
        provider, provider_name, indexer = "catalog_x", "Rackett", "TorrentGalaxy"
        torrent_url, magnet_url, size_bytes, seeders, leechers, published = None, None, 60 << 30, 12, 1, None
        imdb_id = "tt1375666"

    match = match_release(Result.title, MOVIE, imdb_id=Result.imdb_id)
    release = build_release(Result, match)
    assert release["member_label"] == "4K Ultra HD · Blu-ray"
    for leak in ("SWTYBLZ", "Rackett", "TorrentGalaxy", "x265", "DTS"):
        assert leak not in release["member_label"]
