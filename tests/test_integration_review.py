"""Fixes from the integration review of the round-2 team batch (docs/AUDIT-2026-11-20-TEAMS.md)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app import security
from app.config import Settings


def test_a_settings_error_never_prints_secret_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A secret file that isn't mounted yet, during the documented migration, must not log the plain password."""
    monkeypatch.setenv("CLEARSTREAM_QBIT_PASSWORD", "supersecretvalue")
    monkeypatch.setenv("CLEARSTREAM_ADMIN_PASSWORD_HASH_FILE", str(tmp_path / "missing"))
    with pytest.raises(ValueError) as caught:
        Settings()
    assert "supersecretvalue" not in str(caught.value)


def test_a_blank_art_cache_dir_means_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_ART_CACHE_DIR", "")
    assert Settings().art_cache_dir is None


def test_unknown_names_are_checked_at_todays_cost() -> None:
    """An unknown username costs as much as a real member's (rehashed) password, not the admin's older hash."""
    assert not security.needs_rehash(security._dummy_hash())


def test_a_known_wrong_upstream_poster_is_not_shown() -> None:
    """The BBC's Planet Earth is served a cannabis documentary's poster upstream (owner report 2026-11-20)."""
    from app.entertainment import normalize

    raw = {"id": "tt0795176", "name": "Planet Earth", "poster": "https://images.metahub.space/poster/small/tt0795176/img",
           "background": "https://images.metahub.space/background/medium/tt0795176/img"}
    title = normalize(raw, "series")
    assert title is not None and title.poster is None and title.backdrop
