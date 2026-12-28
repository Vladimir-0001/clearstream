"""Connect your phone (docs/IPHONE-APP.md): the iPhone app's hello check and Settings' QR code of this server's address.

The QR matrices are checked against tests/qr_reference.json, made by the `qrcode` npm package (its source line says
how), for every mask, at versions 2, 3 and 7 (7 is the first with the version blocks)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import __version__, qr

REFERENCE = json.loads((Path(__file__).parent / "qr_reference.json").read_text())["codes"]


@pytest.mark.parametrize("text", sorted(REFERENCE))
def test_qr_matches_the_reference_encoder_for_every_mask(text: str) -> None:
    for mask in range(8):
        mine = ["".join("1" if c else "0" for c in row) for row in qr.encode(text, mask=mask)]
        assert mine == REFERENCE[text][str(mask)], (text, mask)


def test_qr_picks_one_of_the_valid_masks_and_refuses_past_version_10() -> None:
    text = "https://clearstream.example:8451"
    assert qr.rows(text) in REFERENCE[text].values()
    assert len(qr.rows("https://" + "h" * 197 + ".example")) == 57  # 213 bytes: version 10's last fit
    with pytest.raises(ValueError):
        qr.encode("https://" + "h" * 198 + ".example")


def test_hello_says_only_that_this_is_a_clearstream_without_a_sign_in(client: TestClient) -> None:
    resp = client.get("/api/app/hello")
    assert resp.status_code == 200
    assert resp.json() == {"app": "clearstream", "version": __version__, "player_only": True}
    assert resp.headers["cache-control"] == "no-store"


def test_pair_needs_a_sign_in(client: TestClient) -> None:
    assert client.get("/api/app/pair", params={"address": "http://testserver"}).status_code == 401


def test_pair_draws_this_servers_own_address_with_the_servers_words(authed: TestClient) -> None:
    body = authed.get("/api/app/pair", params={"address": "http://TestServer/"}).json()
    assert body["address"] == "http://testserver"
    assert body["modules"] == qr.rows("http://testserver")
    assert len(body["modules"]) == 25 and {len(r) for r in body["modules"]} == {25}
    assert body["title"] == "Connect your phone"
    assert body["note"] == "The code holds only this server's address, never a sign-in."
    assert len(body["steps"]) == 3


@pytest.mark.parametrize("address", [
    "https://evil.example",  # an address this server doesn't answer at
    "http://testserver/path", "http://testserver/?q=1", "http://testserver/#x",
    "http://user:pw@testserver", "javascript:alert(1)", "ftp://testserver", "", "http://[::1", "http://testserver:99999",
])
def test_pair_refuses_anything_but_this_servers_origin(authed: TestClient, address: str) -> None:
    resp = authed.get("/api/app/pair", params={"address": address})
    assert resp.status_code == 400, address
    assert resp.json()["detail"] == "This page's address can't be shown as a code."


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "127.0.1.1", "[::1]:8000", "static.localhost"])
def test_pair_never_shows_an_address_only_this_computer_has(authed: TestClient, host: str) -> None:
    """A stranger opens Static on the server itself: the code held http://localhost:8000, which on a phone is the
    phone. Fail-before: 200 with that code."""
    resp = authed.get("/api/app/pair", params={"address": f"http://{host}"}, headers={"host": host})
    assert resp.status_code == 400, host
    assert "only works on this computer" in resp.json()["detail"]


def test_pair_accepts_a_public_origin_from_the_settings(make_client, settings) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import login

    client = make_client(settings.model_copy(update={"public_origins": ["https://clearstream.example:8451"]}))
    login(client)
    body = client.get("/api/app/pair", params={"address": "https://clearstream.example:8451"}).json()
    assert body["address"] == "https://clearstream.example:8451"


def test_pair_says_so_for_an_address_too_long_for_a_code(make_client, settings) -> None:  # type: ignore[no-untyped-def]
    """#413 review S1 (merge desk): a legal host name can be 253 characters, past what a version-10 code holds. The
    page gets its 400 in words, never a 500. Fail-before: ValueError, a 500."""
    from tests.conftest import login

    long = "https://" + ".".join(["a" * 60] * 4) + ".example"
    client = make_client(settings.model_copy(update={"public_origins": [long]}))
    login(client)
    resp = client.get("/api/app/pair", params={"address": long})
    assert resp.status_code == 400 and resp.json()["detail"] == "This page's address can't be shown as a code."
