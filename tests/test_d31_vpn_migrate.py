"""Day 31: moving a pre-day-31 gluetun into gluetun.env without printing a secret, and failing closed without one
(scripts/vpn-migrate.py, docker-compose.yml's gluetun guard; docs/CONNECTORS.md "Upgrading: migrate first" and
"No VPN, no downloads").

The migration runs against a fake Docker with the real class's methods and signatures: no test starts or reads a
container. The guard test runs the compose's own entrypoint script with sh.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("vpn_migrate", ROOT / "scripts" / "vpn-migrate.py")
assert _spec and _spec.loader
vpn_migrate = importlib.util.module_from_spec(_spec)
sys.modules["vpn_migrate"] = vpn_migrate
_spec.loader.exec_module(vpn_migrate)

KEY = "JSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSU=\n"  # made up, a WireGuard key's shape
ADDRESS = "10.99.0.11/32\n"
IMAGE_DEFAULTS = {"VPN_SERVICE_PROVIDER": "pia", "VPN_TYPE": "openvpn", "SERVER_CITIES": "",
                  "VPN_PORT_FORWARDING": "off", "VPN_PORT_FORWARDING_LISTENING_PORT": "0"}


class FakeDocker:
    """vpn_migrate.Docker with a scripted container: its env and the files inside it."""

    def __init__(self, env: dict[str, str], files: dict[str, str], running: bool = True,
                 container: str = "clearstream-gluetun") -> None:
        self.container = container
        self.env, self.files, self._running = env, files, running
        self.read_values: list[str] = []  # the variables whose VALUES were asked for (must be non-secret)

    def image(self) -> str:
        return "sha256:fake"

    def running(self) -> bool:
        return self._running

    def values(self, keys: tuple[str, ...], *, image: bool = False) -> dict[str, str]:
        self.read_values += list(keys)
        source = {**IMAGE_DEFAULTS} if image else {**IMAGE_DEFAULTS, **self.env}
        return {k: source[k] for k in keys if k in source}

    def length(self, key: str) -> int:
        return len(self.env.get(key, ""))

    def stream_value(self, key: str, fd: int) -> None:
        os.write(fd, self.env[key].encode())

    def has_file(self, path: str) -> bool:
        return bool(self.files.get(path))

    def stream_file(self, path: str, fd: int) -> None:
        os.write(fd, self.files[path].encode())


def production_like() -> FakeDocker:
    """As a gluetun set up by hand: Mullvad WireGuard in your provider's city, its key and address as mounted files."""
    return FakeDocker({"VPN_SERVICE_PROVIDER": "mullvad", "VPN_TYPE": "wireguard", "SERVER_CITIES": "your provider's city",
                       "VPN_PORT_FORWARDING": "off", "FIREWALL": "on", "WIREGUARD_ALLOWED_IPS": "0.0.0.0/0"},
                      {"/run/secrets/wireguard_private_key": KEY, "/run/secrets/wireguard_addresses": ADDRESS})


def dest_of(tmp_path: Path) -> Path:
    return tmp_path / "data" / "secrets" / "access" / "vpn"


def test_production_s_gluetun_migrates_into_gluetun_env_and_0600_files(tmp_path: Path,
                                                                        capsys: pytest.CaptureFixture[str]) -> None:
    docker, dest = production_like(), dest_of(tmp_path)
    assert vpn_migrate.migrate(docker, dest) == 0
    env = (dest / "gluetun.env").read_text()
    lines = [line for line in env.splitlines() if not line.startswith("#")]
    assert lines == ["CLEARSTREAM_VPN=1", "VPN_SERVICE_PROVIDER=mullvad", "VPN_TYPE=wireguard",
                     "SERVER_CITIES=your provider's city",
                     "WIREGUARD_PRIVATE_KEY_SECRETFILE=/run/secrets/clearstream-vpn/wireguard_private_key",
                     "WIREGUARD_ADDRESSES_SECRETFILE=/run/secrets/clearstream-vpn/wireguard_addresses"]
    assert (dest / "wireguard_private_key").read_text() == KEY and (dest / "wireguard_addresses").read_text() == ADDRESS
    for path in [dest / "gluetun.env", dest / "wireguard_private_key", dest / "wireguard_addresses"]:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    said = capsys.readouterr()
    assert KEY.strip() not in said.out + said.err and "10.99.0.11" not in said.out + said.err
    assert KEY.strip() not in env  # the env file names files, never values
    # Only non-secret variables' values were ever asked for; secrets were streamed, never returned to the script.
    assert not set(docker.read_values) & {"WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES", "OPENVPN_PASSWORD",
                                          "OPENVPN_USER", "WIREGUARD_PRESHARED_KEY"}
    assert not list(dest.parent.glob(".vpn-migrate-*"))  # no work folder left behind


def test_verify_sees_a_same_size_change_at_the_same_mtime(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """CI run 4165: filecmp.cmp's cache (path, size, mtime) called a changed key "matches" on a filesystem whose mtime
    didn't tick between the two exports. Pinned here: both exports get the same mtime."""
    docker, dest = production_like(), dest_of(tmp_path)
    assert vpn_migrate.migrate(docker, dest) == 0
    real_write = os.write
    stamp = (1_700_000_000, 1_700_000_000)

    def write_then_pin(fd: int, data: bytes) -> int:
        n = real_write(fd, data)
        os.utime(fd, stamp)
        return n

    os_write = vpn_migrate.os.write
    vpn_migrate.os.write = write_then_pin
    try:
        for p in dest.iterdir():
            os.utime(p, stamp)
        assert vpn_migrate.migrate(docker, dest, verify=True) == 0
        docker.files["/run/secrets/wireguard_private_key"] = KEY.replace("J", "K")
        assert vpn_migrate.migrate(docker, dest, verify=True) == 5
    finally:
        vpn_migrate.os.write = os_write
    capsys.readouterr()


def test_a_second_run_changes_nothing_and_verify_says_it_matches(tmp_path: Path,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    docker, dest = production_like(), dest_of(tmp_path)
    assert vpn_migrate.migrate(docker, dest) == 0
    before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in dest.iterdir()}
    capsys.readouterr()
    assert vpn_migrate.migrate(docker, dest) == 0
    assert "already migrated" in capsys.readouterr().out
    assert {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in dest.iterdir()} == before
    assert vpn_migrate.migrate(docker, dest, verify=True) == 0
    assert "matches the running gluetun" in capsys.readouterr().out
    docker.files["/run/secrets/wireguard_private_key"] = KEY.replace("J", "K")  # the key was changed since
    assert vpn_migrate.migrate(docker, dest, verify=True) == 5
    assert capsys.readouterr().out.strip() == "differs from the running gluetun: wireguard_private_key"


def test_a_different_gluetun_env_is_never_overwritten(tmp_path: Path) -> None:
    dest = dest_of(tmp_path)
    dest.mkdir(parents=True)
    (dest / "gluetun.env").write_text("CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=protonvpn\n")
    assert vpn_migrate.migrate(production_like(), dest) == 3
    assert (dest / "gluetun.env").read_text() == "CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=protonvpn\n"
    assert not (dest / "wireguard_private_key").exists()


def test_inline_secrets_and_a_custom_secretfile_path_are_streamed_too(tmp_path: Path) -> None:
    docker = FakeDocker({"VPN_SERVICE_PROVIDER": "privatevpn", "VPN_TYPE": "openvpn", "OPENVPN_USER": "someone",
                         "OPENVPN_PASSWORD": "made-up-password", "VPN_PORT_FORWARDING": "on",
                         "WIREGUARD_CONF_SECRETFILE": "/gluetun/wireguard/wg0.conf"},
                        {"/gluetun/wireguard/wg0.conf": "[Interface]\n"})
    dest = dest_of(tmp_path)
    assert vpn_migrate.migrate(docker, dest) == 0
    env = (dest / "gluetun.env").read_text()
    assert "VPN_PORT_FORWARDING=on" in env and "made-up-password" not in env
    assert "OPENVPN_PASSWORD_SECRETFILE=/run/secrets/clearstream-vpn/openvpn_password" in env
    assert "WIREGUARD_CONF_SECRETFILE=/run/secrets/clearstream-vpn/wg0.conf" in env
    assert (dest / "openvpn_password").read_text() == "made-up-password"
    assert (dest / "wg0.conf").read_text() == "[Interface]\n"


@pytest.mark.parametrize("docker, said", [
    (FakeDocker({"VPN_SERVICE_PROVIDER": "mullvad"}, {}), "found no VPN key or password"),
    (FakeDocker({"VPN_SERVICE_PROVIDER": "mullvad", "WIREGUARD_PRIVATE_KEY": "x"}, {}, running=False),
     "isn't running"),
    (FakeDocker({"VPN_SERVICE_PROVIDER": "mullvad", "WIREGUARD_PRIVATE_KEY_SECRETFILE": "/run/../etc/shadow"},
                {"/run/../etc/shadow": "x"}), "found no VPN key or password"),
])
def test_it_refuses_rather_than_write_a_half_set_up(tmp_path: Path, docker: FakeDocker, said: str) -> None:
    dest = dest_of(tmp_path)
    with pytest.raises(vpn_migrate.Failed, match=said):
        vpn_migrate.migrate(docker, dest)
    assert not (dest / "gluetun.env").exists()


def test_the_docker_templates_print_only_what_they_name() -> None:
    """The real Docker class's templates: the values one prints only the non-secret keys asked for; the stream one
    prints one variable's value, and is only ever sent to a file descriptor."""
    many = vpn_migrate._only(vpn_migrate.PROVIDER_KEYS)
    assert "{{println .}}" in many and "{{json" not in many
    assert all(f'"{k}"' in many for k in vpn_migrate.PROVIDER_KEYS)
    assert not any(s in many for s in ("PRIVATE_KEY\"", "PASSWORD\"", "OPENVPN_USER\"", "ADDRESSES\""))
    one = vpn_migrate._one("WIREGUARD_PRIVATE_KEY", "{{len .}}")
    assert one == '{{range .Config.Env}}{{if eq (index (split . "=") 0) "WIREGUARD_PRIVATE_KEY"}}{{len .}}{{end}}{{end}}'
    with pytest.raises(ValueError):
        vpn_migrate._only(('X" }}{{println .}}{{"',))


# --------------------------------------------------------------------------------------------- fail closed
COMPOSE = (ROOT / "docker-compose.yml").read_text()


def service(name: str) -> str:
    found = re.search(rf"^  {name}:\n(.*?)(?=^  [a-z][a-z0-9-]*:\n|^[a-z])", COMPOSE, re.M | re.S)
    assert found, name
    return found.group(1)


def guard_script() -> str:
    block = service("gluetun")
    found = re.search(r"    - \|\n(.*?)\n    - gluetun\n", block, re.S)
    assert found, "gluetun's entrypoint guard"
    script = "\n".join(line[6:] for line in found.group(1).splitlines())
    return script.replace("$$", "$")  # Compose's escape for a literal $


def run_guard(tmp_path: Path, env_file: str | None, marker: str | None) -> subprocess.CompletedProcess[str]:
    vpn = tmp_path / "vpn"
    vpn.mkdir(parents=True, exist_ok=True)
    if env_file is not None:
        (vpn / "gluetun.env").write_text(env_file)
    script = guard_script().replace("/run/secrets/clearstream-vpn", str(vpn)).replace(
        "exec /gluetun-entrypoint", "echo STARTED")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")} | ({"CLEARSTREAM_VPN": marker} if marker else {})
    return subprocess.run(["sh", "-c", script, "gluetun"], capture_output=True, text=True, env=env,  # noqa: S603,S607
                          timeout=10, check=False)


def test_gluetun_refuses_to_start_without_a_gluetun_env(tmp_path: Path) -> None:
    """Fail-before: the day-31 compose started gluetun with no provider at all (the image's default, PIA). Now it
    exits 78 at once, so it never turns healthy and nothing starts in its namespace."""
    for i, (env_file, marker) in enumerate(((None, None), ("", "1"), ("VPN_SERVICE_PROVIDER=mullvad\n", None),
                                            (None, "1"))):
        done = run_guard(tmp_path / f"case{i}", env_file, marker)
        assert done.returncode == 78, (env_file, marker, done.stderr)
        assert "VPN not configured" in done.stderr and "STARTED" not in done.stdout
    started = run_guard(tmp_path / "ok", "CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=mullvad\n", "1")
    assert (started.returncode, started.stdout.strip()) == (0, "STARTED")


def test_nothing_in_the_vpn_namespace_has_another_way_out() -> None:
    """The kill switch, as the compose writes it: qBittorrent lives only in gluetun's namespace, waits for it to be
    healthy, and has no network or port of its own; gluetun's firewall is on."""
    qbit, gluetun = service("qbittorrent"), service("gluetun")
    assert "network_mode: service:gluetun" in qbit
    assert re.search(r"depends_on:\n\s+gluetun:\n\s+condition: service_healthy", qbit)
    assert "networks:" not in qbit and "ports:" not in qbit
    assert "FIREWALL: 'on'" in gluetun and "ports:" not in gluetun
    for name in re.findall(r"^  ([a-z][a-z0-9-]*):\n", COMPOSE, re.M):
        block = service(name)
        if "network_mode: service:gluetun" in block:
            assert "ports:" not in block and "\n    networks:" not in block, name


def test_the_app_s_own_gluetun_env_passes_the_guard(tmp_path: Path) -> None:
    from app import access

    config = access.vpn_config({"provider": "mullvad", "fields": {"private_key": KEY.strip(), "addresses": "192.168.1.10"}})
    text = access.env_text(access.gluetun_env(config)[0])
    assert run_guard(tmp_path, text, "1").stdout.strip() == "STARTED"
    assert "CLEARSTREAM_VPN=1" in text.splitlines()


def test_the_sidecars_bind_folders_never_single_files() -> None:
    """#378 B1: the app replaces serve.json and the token atomically (a new inode); a single-file bind kept the old
    one in the container ("Your tailnet only" stayed public through Funnel). Folders, and the paths the app writes."""
    from app import access

    cloudflared, tailscale = service("cloudflared"), service("tailscale")
    assert "source: ${DATA_ROOT:-./volumes/data}/secrets/access/cloudflare\n      target: /run/secrets/cloudflare\n" \
        in cloudflared and "/run/secrets/cloudflare/token" in cloudflared
    assert "source: ${DATA_ROOT:-./volumes/data}/secrets/access/tailscale\n      target: /config\n" in tailscale
    assert "TS_SERVE_CONFIG: /config/serve.json" in tailscale and "TS_AUTHKEY: file:/config/authkey" in tailscale
    assert (access.CF_TOKEN, access.TS_SERVE, access.TS_KEY) == ("cloudflare/token", "tailscale/serve.json",
                                                                 "tailscale/authkey")
    for block in (cloudflared, tailscale):
        assert not re.search(r"source: .*secrets/access/[a-z_-]+\.(json|token)\n", block)
        assert "cap_drop:\n    - ALL" in block and "user: ${PUID:-1000}:${PGID:-1000}" in block


def test_gluetun_env_can_never_weaken_the_firewall() -> None:
    """#378 S6: environment: wins over env_file, so these are pinned for gluetun and gluetun-check. (The firewall's
    switch is ON: FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT=off would disable it; the image's default and
    production's value are on.)"""
    for name in ("gluetun", "gluetun-check"):
        block = service(name)
        env = block[block.index("    environment:\n"):]
        for line in ("      FIREWALL: 'on'\n", "      FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT: 'on'\n",
                     "      FIREWALL_OUTBOUND_SUBNETS: ''\n", "      DNS_KEEP_NAMESERVER: 'off'\n",
                     "      WIREGUARD_ALLOWED_IPS: 0.0.0.0/0\n"):
            assert line in env, (name, line)
    # And Clearstream's own writers never emit them.
    from app import access

    for pid in access.PROVIDERS:
        spec = access.PROVIDERS[pid]
        fields = ({"private_key": KEY.strip(), "addresses": "192.168.1.10"} if spec.types[0] == "wireguard"
                  else {"user": "u", "password": "p"})
        text = access.env_text(access.gluetun_env(access.vpn_config({"provider": pid, "fields": fields}))[0])
        assert not re.search(r"^(FIREWALL|FIREWALL_ENABLED|FIREWALL_OUTBOUND|DNS_KEEP|WIREGUARD_ALLOWED)", text, re.M)
    assert not set(vpn_migrate.PROVIDER_KEYS) & {"FIREWALL", "FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT",
                                                 "FIREWALL_OUTBOUND_SUBNETS", "DNS_KEEP_NAMESERVER"}


# --------------------------------------------------------------------------------------------- the safe install
_ac = importlib.util.spec_from_file_location("add_connectors", ROOT / "deployment" / "add-connectors.py")
assert _ac and _ac.loader
add_connectors = importlib.util.module_from_spec(_ac)
_ac.loader.exec_module(add_connectors)

PRIVATE = """name: clearstream
services:
  app:
    image: clearstream-nas:x
    environment:
      CLEARSTREAM_DATA_DIR: /data
    networks:
    - backend
  gluetun:
    image: qmcgaw/gluetun:v3.41.3
    env_file:
    - path: /srv/data/secrets/access/vpn/gluetun.env
      required: false
    volumes:
    - type: bind
      source: /srv/data/secrets/access/vpn
      target: /run/secrets/clearstream-vpn
      read_only: true
networks:
  backend:
    driver: bridge
secrets:
  wireguard_private_key:
    file: /etc/vpn/wireguard_private_key
"""


def test_adding_the_connectors_to_an_install_leaves_gluetun_byte_for_byte() -> None:
    """#378 S5: only the three services, the edge network, the app's edge membership and its forwarded-header trust;
    gluetun (Mullvad, its /etc secrets) untouched; a second run has nothing to do."""
    out = add_connectors.transform(PRIVATE, COMPOSE)
    assert add_connectors.block(out, "gluetun") == add_connectors.block(PRIVATE, "gluetun")
    assert out.count("target: /run/secrets/clearstream-vpn") == 2  # gluetun's, and gluetun-check's (added)
    for name in add_connectors.NEW_SERVICES:
        assert add_connectors.block(out, name) == add_connectors.block(COMPOSE, name)
    assert add_connectors.block(out, "edge") == add_connectors.block(COMPOSE, "edge")
    app = add_connectors.block(out, "app")
    assert "    - backend\n    - edge\n" in app and add_connectors.FORWARDED in app
    assert out.replace(add_connectors.FORWARDED, "").replace("    - edge\n", "", 1).startswith(PRIVATE.split("  gluetun:")[0])
    with pytest.raises(add_connectors.AlreadyDone):
        add_connectors.transform(out, COMPOSE)
    with pytest.raises(add_connectors.Refused, match="FORWARDED_ALLOW_IPS"):
        add_connectors.transform(PRIVATE.replace("      CLEARSTREAM_DATA_DIR", "      FORWARDED_ALLOW_IPS: x\n"
                                                 "      CLEARSTREAM_DATA_DIR"), COMPOSE)


def test_an_install_whose_gluetun_is_defined_inline_is_refused() -> None:
    """#378 re-review 2: production's private compose defines gluetun inline (provider and keys in the file). The
    helper's Switch there could only recreate the same tunnel and claim another, so the install refuses until gluetun
    reads Clearstream's gluetun.env. Fail-before: the label alone let it through."""
    inline = PRIVATE.replace(add_connectors.block(PRIVATE, "gluetun"), """  gluetun:
    image: qmcgaw/gluetun:v3.41.3
    environment:
      VPN_SERVICE_PROVIDER: ${VPN_SERVICE_PROVIDER:-custom}
    secrets:
    - wireguard_private_key
""")
    with pytest.raises(add_connectors.Refused, match="doesn't read Clearstream's gluetun.env"):
        add_connectors.transform(inline, COMPOSE)


@pytest.mark.parametrize("line", ["      VPN_SERVICE_PROVIDER: ${VPN_SERVICE_PROVIDER:-custom}\n", "      - WIREGUARD_PRIVATE_KEY=x\n",
                                  "      'SERVER_COUNTRIES': Sweden\n", "      OPENVPN_PASSWORD_SECRETFILE: /x\n"])
def test_an_env_file_gluetun_that_sets_its_set_up_inline_too_is_refused(line: str) -> None:
    """#386 nit: Compose's `environment:` overrides `env_file`, so a provider or key under it would win over every
    set-up the page switches to. Fail-before: only the env_file and folder strings were checked. Gluetun's other
    settings (the repository's WIREGUARD_ALLOWED_IPS) still pass."""
    gluetun = add_connectors.block(PRIVATE, "gluetun")
    both = PRIVATE.replace(gluetun, gluetun + "    environment:\n      WIREGUARD_ALLOWED_IPS: 0.0.0.0/0\n" + line)
    with pytest.raises(add_connectors.Refused, match="would override Clearstream's gluetun.env"):
        add_connectors.transform(both, COMPOSE)
    allowed = PRIVATE.replace(gluetun, gluetun + "    environment:\n      WIREGUARD_ALLOWED_IPS: 0.0.0.0/0\n"
                              "      # VPN_SERVICE_PROVIDER: moved to gluetun.env\n")
    assert "cloudflared:" in add_connectors.transform(allowed, COMPOSE)
    assert set(add_connectors.SETUP_KEYS) == set(vpn_migrate.PROVIDER_KEYS) | {v for v, _, _ in vpn_migrate.SECRETS}


def test_the_render_check_names_any_change_beyond_the_connectors() -> None:
    old = {"services": {"app": {"image": "a", "networks": {"backend": None}, "environment": {"X": "1"}},
                        "gluetun": {"image": "g", "environment": {"VPN_SERVICE_PROVIDER": "mullvad"}}},
           "networks": {"backend": {"driver": "bridge"}}}
    good = {"services": {"app": {"image": "a", "networks": {"backend": None, "edge": None},
                                 "environment": {"X": "1", "FORWARDED_ALLOW_IPS": "127.0.0.1,172.31.240.0/28"}},
                         "gluetun": old["services"]["gluetun"], "cloudflared": {}, "tailscale": {}, "gluetun-check": {}},
            "networks": {"backend": {"driver": "bridge"}, "edge": {}}}
    assert add_connectors.unchanged(old, good) == []
    bad = json.loads(json.dumps(good))
    bad["services"]["gluetun"]["environment"]["VPN_SERVICE_PROVIDER"] = "pia"
    bad["services"]["app"]["image"] = "b"
    bad["services"]["evil"] = {}
    assert add_connectors.unchanged(old, bad) == ["app", "gluetun", "unexpected services: evil"]
