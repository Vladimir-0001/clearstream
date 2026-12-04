"""The local index is reached through its VPN namespace, including when deploying an older app image."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.providers import build_registry
from app.providers.catalog import LOCAL_INDEX_ID

NAS = Path(__file__).resolve().parents[1]
DEFAULT_URL = "http://gluetun:3333/torznab/api"
CUSTOM_URL = "http://index.example:3333/torznab/api"


@pytest.mark.parametrize("override", [None, "", CUSTOM_URL])
def test_settings_route_the_registered_provider_and_preserve_opt_out(monkeypatch, tmp_path, override):
    monkeypatch.delenv("CLEARSTREAM_LOCAL_INDEX_URL", raising=False)
    if override is not None:
        monkeypatch.setenv("CLEARSTREAM_LOCAL_INDEX_URL", override)
    settings = Settings(config_dir=tmp_path, providers_enabled=[])
    expected = DEFAULT_URL if override is None else override
    assert settings.local_index_url == expected
    assert settings.local_index_mirrors == ["bitmagnet"]  # an indexer identity, not a DNS name

    async def probe():
        seen = []

        def answer(request):
            seen.append(request)
            return httpx.Response(200, text="<rss><channel></channel></rss>")

        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            registry = build_registry(settings, http)
            provider = registry.get_enabled(LOCAL_INDEX_ID)
            if expected == "":
                assert provider is None
                assert seen == []
                return
            assert provider is not None
            await provider.search("Sintel", media_type=None, page=1, page_size=5)
            assert len(seen) == 1
            assert str(seen[0].url).split("?", 1)[0] == expected
            assert seen[0].url.params["q"] == "Sintel"
            assert seen[0].url.params["t"] == "search"

    asyncio.run(probe())


def test_sample_environment_uses_the_namespace_owner():
    # Day 32 (docs/SETUP.md): the default stack ships no Bitmagnet, so a copied .env.example names none (compose's
    # interpolation reads .env); its comment still gives the namespace owner's endpoint as the example.
    text = (NAS / ".env.example").read_text()
    values = dict(line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#") and "=" in line)
    assert values["CLEARSTREAM_LOCAL_INDEX_URL"] == ""
    assert f"e.g. {DEFAULT_URL}" in text


@pytest.mark.parametrize("override", [None, "", CUSTOM_URL])
def test_compose_passes_the_route_to_old_images_without_losing_overrides(tmp_path, override):
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker Compose unavailable; Settings/provider regression still runs")
    # No daemon, live .env, private config, containers or network traffic: resolve only the tracked Compose.
    env = {"PATH": os.defpath}
    if override is not None:
        env["CLEARSTREAM_LOCAL_INDEX_URL"] = override
    result = subprocess.run(  # noqa: S603 - fixed Docker command, tracked configuration, isolated environment
        [docker, "compose", "--project-directory", str(tmp_path), "-f", str(NAS / "docker-compose.yml"),
         "config", "--format", "json"],
        env=env, capture_output=True, text=True, timeout=20,
    )
    if result.returncode and "is not a docker command" in result.stderr:
        pytest.skip("Docker Compose plugin unavailable")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    # Day 32: unset means none (the default stack ships no Bitmagnet); a value, empty included, passes through.
    assert services["app"]["environment"]["CLEARSTREAM_LOCAL_INDEX_URL"] == ("" if override is None else override)
    assert "backend" in services["app"]["networks"]
    assert "backend" in services["gluetun"]["networks"]
    assert services["gluetun"]["container_name"] == "clearstream-gluetun"
