# Connectors: the ways in and your VPN

Settings → Connectors is where the administrator connects Clearstream to the outside. It has two parts:
- **the services' keys** (TMDB, Fanart.tv, MediUX, OpenSubtitles): CATALOG.md "Day 29: artwork connectors";
- **Ways in & VPN** (day 31, this page): how the family reaches Clearstream from outside (a Cloudflare Tunnel or
  Tailscale), and the VPN that downloads go through, from any provider.

The owner asked for it on 2026-12-03: "most people are going to be using cf tunnels or tailscale to access their own
instance so both of thoes should be one click connectors in the connectors page, and then like easy to setup vpn
tunnels byo vpn service ... not everyone will be using mulvad so whatever container has to be generalized".

The threat model is in [SECURITY.md "Day 31: access and VPN connectors"](SECURITY.md#day-31-access-and-vpn-connectors).

**The host helper**, mentioned throughout, is a small optional program that runs on the server itself, outside Docker.
The app is never given control of Docker, so its Connect, Test and Switch buttons ask the helper to start or stop the
containers (["One click: the host helper"](#one-click-the-host-helper) below). Without it the cards read what they can,
and docs/SETUP.md step 6 has the commands to run by hand.

## What each card shows

Each card's state is measured, never assumed:

| State | What it means |
| --- | --- |
| **Connected** | Clearstream started it and it answers its own health check. |
| **Connected (set up outside Clearstream)** | It was set up by hand, outside the app, and it works. Clearstream shows it and never stops, restarts or changes it. |
| **Connecting… / Disconnecting… / Switching the VPN…** | The helper's background job for it is running (`access-status` → `last_action`), or it took the press within the last 5 minutes. Nothing is written before it does (#378 S3). A failed job reads "Couldn't connect: …". |
| **Still checking how the VPN switch went…** | A Switch whose outcome the page can't read yet (the helper isn't answering, or can't say which set-up gluetun was created from). Nothing is put back meanwhile, and no second Switch is taken ("Round 4" below). |
| **Not working** (the card says why) | Clearstream started it but it doesn't answer, or a set-up made outside is down. |
| **VPN not configured** | No `gluetun.env`: gluetun refused to start (exit 78), so downloads are off (fail closed, below). |
| **Unknown** | No host helper, and no recent visit through that door. Clearstream can't tell "off" from "set up by hand", so it offers no Connect, Test or Switch (#378 S7). |
| **Off** | The helper sees nothing set up, and no visit came in by that door. |

**The buttons follow the card.**
- Connect appears only on a card that is off with a helper.
- Disconnect appears only for Clearstream's own sidecar.
- Test and Switch appear only where the helper can act, the key isn't the live one, and (for Switch) the running VPN
  was created from the helper's own Compose file.
- The server refuses the same presses with 409, whatever the page shows.
- **The helper's VPN switch (day 37).** Switch, and the live-key check a WireGuard test needs, run only where
  `~/.config/clearstream/host-helper/helper.env` has the line `CLEARSTREAM_HELPER_VPN_FIXES=1` (OPERATIONS.md "The
  VPN stack's buttons"). Without it the card says "Switching the VPN from here is turned off on this server…" and
  offers no Switch, and a WireGuard set-up isn't tested; an OpenVPN set-up still is. To turn it on, run
  `deployment/host-helper/install.sh --vpn-fixes=yes` (or add that line),
  and for Switch also `CLEARSTREAM_COMPOSE_FILE=` the path of the Compose file Clearstream's VPN was created from
  (SECURITY.md: no Switch without both), then run `systemctl --user restart clearstream-helper`.

How a set-up made outside Clearstream is seen (the owner's production install is one):
- **From the host helper's snapshots** (when the helper is installed): the cloudflared user unit and its connection
  count, the host's tailscaled and a Tailscale Serve route to this app, and the gluetun container's health.
- **Without the helper:** from the doors recent visits came in by. A visit through a Cloudflare tunnel in the last
  15 minutes means the tunnel works. So does a visit on a `*.ts.net` name for Tailscale (app/serve.py `door`). The VPN
  card then says it can't check from here.

## Cloudflare Tunnel

1. In Cloudflare's dashboard (https://one.dash.cloudflare.com/): **Networks → Tunnels → Create a tunnel**
   (cloudflared). Copy the token from the install command it shows. Pasting the whole `cloudflared service install …`
   line is fine: Clearstream keeps only the token.
2. In the tunnel's **Public hostnames**, add your name (for example `films.example.com`) with the service
   **`http://app:8000`**.
3. In Clearstream: paste the token, press **Save**, then **Connect**.

Clearstream starts the official `cloudflare/cloudflared` image (the Compose profile `cloudflare`), which reads the
token from a 0600 file. The card turns **Connected** when cloudflared's `/ready` answers. The public address shows
once the first visit comes through. **Disconnect** removes the container. The token stays until you clear it.

## Tailscale

1. Make an auth key in Tailscale's admin console: https://login.tailscale.com/admin/settings/keys. A reusable key
   lets the node join again after a reset.
2. In Clearstream: paste the key, press **Save**, choose **Who can open it**, then press **Connect**.
   - **Your tailnet only (recommended, the default):** Tailscale Serve. Only devices signed in to your tailnet reach
     it.
   - **Anyone with the link:** Tailscale Funnel. Your tailnet's access controls must allow Funnel for this node.
     Clearstream's own sign-in still protects every page.

Clearstream starts the official `tailscale/tailscale` image (the Compose profile `tailscale`). It runs in userspace,
so it needs no `NET_ADMIN` and no `/dev/net/tun`. Its name on the tailnet is `clearstream`; set
`CLEARSTREAM_TAILSCALE_NAME` to change it. The card shows `https://clearstream.<your-tailnet>.ts.net` once the node is
up. Switching between tailnet-only and Funnel rewrites `tailscale-serve.json`, which tailscale reloads by itself.

## Bring your own VPN

qBittorrent (and, on the owner's install, the opening engine and Bitmagnet) live in gluetun's network namespace, so
every download goes through the VPN or not at all. gluetun supports many providers. Clearstream no longer assumes
your-provider: gluetun's provider settings come from a file Clearstream writes.

**The owner's production install, as checked 2026-12-03 (read-only, variable names only):** your-provider over WireGuard
(your provider's city), with **port forwarding off** (`VPN_PORT_FORWARDING=off`, `FIREWALL_VPN_INPUT_PORTS` empty). It was set up
outside Clearstream, in the owner's private compose. Its card reads "Connected (set up outside Clearstream). your-provider
over WireGuard, no port forwarding." and nothing here changes it. AirVPN with a forwarded port (OPENING-ENGINE.md
"Port forwarding") is only a plan, and moving to it is the owner's call.

An outside VPN's card names its provider, type and forwarding. The helper reads them with `access-status`
(`connector_actions.live_vpn`), through a `docker inspect` template that prints only `VPN_SERVICE_PROVIDER`,
`VPN_TYPE`, `VPN_PORT_FORWARDING` and `FIREWALL_VPN_INPUT_PORTS` (plus gluetun's state and creation time), never a
key, password or address.

1. Under **VPN for downloads**, choose your provider. Only that provider's fields appear:
   - **WireGuard:** the private key and the address your provider gave you. AirVPN and Windscribe also take a
     preshared key. Proton VPN and NordVPN take only the key.
   - **OpenVPN:** your provider's OpenVPN username and password. These are often not your website password: look for
     "manual setup" or "service credentials" in your provider's account.
   - **Any other provider:** choose **Another provider: upload a WireGuard .conf** and pick the file your provider
     lets you download. The server must be given as an IPv4 address (gluetun's custom provider needs one).
   - **Countries** (optional): for example `Netherlands, Sweden`.
2. **Save.** Nothing changes yet: the set-up waits in `vpn-candidate/`.
3. **Test connection** (with the host helper only) starts a throwaway gluetun from the saved set-up, next to the live one, and reports the
   country it connects from and whether a port was forwarded. It removes itself after at most about 2 minutes. Your
   live VPN and downloads are not touched.
   - Use a different WireGuard key (a different "device" in your provider's account) from the one your live VPN
     uses. One key used by two tunnels at once can drop the live tunnel, so Test refuses a key that is already live.
4. **Switch to <provider>** (with the host helper, after a passed test, and only for a VPN the helper's own Compose
   file created; never for one set up outside, production's included) makes it the VPN in use. Before the press the card says what restarts: "Switching restarts
   the VPN and everything that goes through it: downloads, and where they run, the engine that starts films fast and
   the search index. They pause for about 1–2 minutes; films already on your NAS keep playing."
   - **What restarts:** gluetun, and with it everything in its network namespace. In this repository's compose that is
     qBittorrent. On the owner's install it is also the opening engine and Bitmagnet.
   - **How long:** gluetun's own health check, then qBittorrent's (`start_period` 30 s). A new tunnel answers within
     seconds (VPN-HEALTH.md).
   - **If someone is watching:** the card says how many (never who or what), repeats what restarts, and asks again.

### Port forwarding: an honest note

A forwarded port lets other peers connect to you, so more of a swarm can send to you and some downloads start faster
(OPENING-ENGINE.md, "What a forwarded port would gain"). Not every provider offers one:

| Provider | Port forwarding |
| --- | --- |
| Private Internet Access, Proton VPN, Perfect Privacy, PrivateVPN | Yes: gluetun asks for a port (`VPN_PORT_FORWARDING=on`) and only picks servers that can forward. |
| AirVPN | Yes: you pick the port in AirVPN's client area (Ports), then type it here (`FIREWALL_VPN_INPUT_PORTS`). |
| A custom WireGuard server | If your provider gave you a port, type it here. |
| Every other provider in the list, your-provider included (it stopped in 2023) | No. Downloads still work, with fewer peers. |

The list follows gluetun v3.41's wiki (github.com/qdm12/gluetun-wiki, setup/providers). Providers change their
offers, so the Test result is the truth for your account.

## The files

Everything lives under the data volume, in `DATA_DIR/secrets/access/` (host: `${DATA_ROOT}/secrets/access/`). Every
file is mode 0600 and every folder 0700. Compose's `init` step (`app/volumes_init.py`, day 32) makes the folders,
owned by `PUID`, at every `docker compose up`; `scripts/init-volumes.sh` does the same by hand.

| File | Read by |
| --- | --- |
| `cloudflare/token` | cloudflared (the `cloudflare/` folder mounted read-only at `/run/secrets/cloudflare`) |
| `tailscale/authkey`, `tailscale/serve.json` | tailscale (the `tailscale/` folder mounted read-only at `/config`: `TS_AUTHKEY=file:/config/authkey`, `TS_SERVE_CONFIG`) |
| `vpn/gluetun.env` + `vpn/<secret files>` | gluetun (`env_file`, and the folder mounted as `/run/secrets/clearstream-vpn`) |
| `vpn-candidate/…` | gluetun-check (Test connection) |
| `state.json` | the app: which cards are on, Funnel or not, the saved provider's name, the last Test. No secret. |

Each sidecar gets a **folder**, never a single file. The app replaces files atomically (a new inode), and a single-file
bind kept showing the container the old one: "Your tailnet only" stayed public through Funnel (#378 B1, proven both
ways below).

`gluetun.env` names no secret. Each key or password is a file, read through gluetun's `*_SECRETFILE` variables, so
`docker inspect clearstream-gluetun` shows none.

### Setting the VPN up by hand

Without the app, write `${DATA_ROOT}/secrets/access/vpn/gluetun.env` (mode 0600). This is what the page writes for
your-provider WireGuard:

```sh
CLEARSTREAM_VPN=1
VPN_SERVICE_PROVIDER=your-provider
VPN_TYPE=wireguard
WIREGUARD_PRIVATE_KEY_SECRETFILE=/run/secrets/clearstream-vpn/wireguard_private_key
WIREGUARD_ADDRESSES_SECRETFILE=/run/secrets/clearstream-vpn/wireguard_addresses
VPN_PORT_FORWARDING=off
```

Put the key and the address in `vpn/wireguard_private_key` and `vpn/wireguard_addresses` (mode 0600 each), then run
`docker compose up -d --force-recreate gluetun qbittorrent`. Any variable from gluetun's wiki works in that file.
`CLEARSTREAM_VPN=1` must be in it: without it gluetun won't start (below). qBittorrent is in the `vpn` Compose profile
(day 32): naming it, as here, starts it. Add `COMPOSE_PROFILES=vpn` to `.env` so a plain `docker compose up -d` or
`down` includes it from then on.

A set-up saved on the VPN card waits in `vpn-candidate/` until Switch, which needs the host helper. Without the
helper, copy it to the live folder and run the same command (docs/SETUP.md step 6):
`cp -p ${DATA_ROOT}/secrets/access/vpn-candidate/* ${DATA_ROOT}/secrets/access/vpn/`.

### Upgrading: migrate first

Before day 31 the compose set gluetun's provider inline and read its keys from `/etc/vpn`. From day 31
it reads `gluetun.env`, and it won't start without one. So an install made before day 31, the owner's production
included (OPERATIONS.md "Production's VPN container came from the stale checkout"), runs this once, **before**
recreating gluetun from the new compose:

```sh
DATA_ROOT=… python3 scripts/vpn-migrate.py --dry-run   # names only
DATA_ROOT=… python3 scripts/vpn-migrate.py             # writes gluetun.env and the key files, 0600
DATA_ROOT=… python3 scripts/vpn-migrate.py --verify    # "matches the running gluetun"
```

- **Reads only, prints no secret.** It reads the running container, through `docker inspect` templates that print
  only a fixed list of non-secret variables (the provider, servers, port forwarding), and keeps those that differ from
  the image's defaults.
- **Keys go straight to their files.** Each key or password goes from Docker into its 0600 file, without passing
  through the script's output: an inline variable through a template that prints only that value, sent to the file;
  a mounted secret file through `docker exec … cat`, sent to the file. `gluetun.env` comes last, atomically.
- **Idempotent.** A second run says "already migrated" and changes nothing. A different `gluetun.env` is never
  overwritten (exit 3). It refuses (exit 4) when the container isn't running or holds no key at all.
- **Never touches gluetun:** no restart, no recreate, no change.

**Proven on a copy (2026-12-04, evidence in `~/.local/state/clearstream/connectors-d31/vpn-proof-*`).** A throwaway
container stood in for production: the gluetun image, `--network none`, production's provider variables, and a
made-up key and address mounted as `/run/secrets/wireguard_*`.
- The key and address files came out byte-identical, 0600 in a 0700 folder.
- `gluetun.env` held `CLEARSTREAM_VPN`, `VPN_SERVICE_PROVIDER`, `VPN_TYPE`, `SERVER_CITIES` and the two
  `*_SECRETFILE`s.
- No key bytes appeared in any output.
- The second run said "already migrated", and `--verify` said it matches.
- The repository's compose then rendered that file as your-provider / WireGuard / your provider's city with the key files mounted.

### No VPN, no downloads (fail closed)

- **The guard:** gluetun's entrypoint in `docker-compose.yml` starts gluetun only when `gluetun.env` exists in its
  mounted folder **and** set `CLEARSTREAM_VPN=1`. The app's and the migration's files both do. Otherwise it prints
  "clearstream: VPN not configured (no gluetun.env); downloads stay off …" and exits 78, before gluetun itself runs.
- **Nothing starts in its namespace:** gluetun never turns healthy, so qBittorrent (`depends_on: gluetun:
  condition: service_healthy`) is never started. On the owner's install, the engine and Bitmagnet aren't either.
- **Day 32: a plain `up` leaves qBittorrent out.** It is in the `vpn` profile, so `docker compose up -d` starts only
  the init step, the app and gluetun, and succeeds. Before, qBittorrent's failed wait for gluetun made `up` stop
  before it started the app ("dependency failed to start: container clearstream-gluetun is unhealthy"; the day-31
  stranger walkthrough's STUCK-2). Naming qBittorrent (Switch, or the command above) starts it, behind the same wait.
  Proven on the Jetson (2026-12-04): with no VPN, that command leaves qBittorrent `Created` with pid 0, while the
  app stays healthy.
- **No other way out:** nothing in the namespace has a network or a port of its own
  (`test_nothing_in_the_vpn_namespace_has_another_way_out`).
- **What the page says:** the VPN card and its Health row say "VPN not configured: downloads stay off until you set
  one up here." The helper sees gluetun's exit code 78 (`access-status` → `live_vpn: {"refused": true}`) or no
  gluetun at all. A VPN set up outside Clearstream that is merely down still reads "isn't connected".

**Proven on this host (2026-12-04, same evidence folder).** The real repository compose and gluetun image ran in a
throwaway project (`cs-vpnproof`, its own containers and network) with an empty `vpn/` folder:
- gluetun: `restarting`, exit 78, the message above;
- qBittorrent: `created`, never started (pid 0);
- compose: "dependency failed to start: container … is unhealthy".

A second check covered a container that was already in a namespace whose owner then stopped. It had only `lo`, no
route, and "Network unreachable" to 1.1.1.1.

## One click: the host helper

The app container never gets the Docker socket or host root, so it can't start a container itself (SECURITY.md
"Day 30: the host helper"). Connect, Disconnect, Test and Switch ask the host helper by name. Each name is one fixed
command in `deployment/host-helper/connector_actions.py`:

| Helper action | Command (Compose project `clearstream`) |
| --- | --- |
| `connect-cloudflare` / `disconnect-cloudflare` | `docker compose --profile cloudflare up -d --force-recreate cloudflared` / `rm -sf cloudflared` |
| `connect-tailscale` / `disconnect-tailscale` | `docker compose --profile tailscale up -d --force-recreate tailscale` / `rm -sf tailscale` |
| `test-vpn` | refuses first if the saved key is the live gluetun's, or if either key couldn't be read (fails closed); then `docker compose --profile vpn-check up -d --force-recreate gluetun-check`, `docker logs` until "Public IP address is …", and `rm -sf gluetun-check` |
| `apply-vpn` | refuses unless the running gluetun was created from the helper's own Compose file (its `com.docker.compose.project.config_files` label) and reads Clearstream's `gluetun.env` (`CLEARSTREAM_VPN=1` and the `/run/secrets/clearstream-vpn` folder, or stopped by the guard for want of it); then `docker compose up -d --force-recreate gluetun qbittorrent`, and (day 32, #409 S2) `COMPOSE_PROFILES=vpn` added to the `.env` beside that file when its compose keeps qBittorrent in the `vpn` profile (`keep_vpn_profile`: other lines kept, the file's mode kept, a symlink's target written; a commented, exported or doubled `COMPOSE_PROFILES` is left for the person) |
| `access-status` (read only) | the two sidecars' states; gluetun's four VPN variables and exit state; its key's 16-hex fingerprint, computed inside it; whether this Compose file made it; tailscale's name; the host's own Serve route; the last test and the last action |

- **Only with a Compose file.** They act only when the helper's unit sets `CLEARSTREAM_COMPOSE_FILE`
  (`:`-separated for several files, each a `-f`; optionally `CLEARSTREAM_COMPOSE_PROJECT`). Otherwise every action
  answers `{"ok": false, "error": "not_configured"}` and runs nothing. That is the one code both helpers and the app
  use (#378 S4). The owner's production install doesn't set it, so there the cards only read and display.
- **Answered at once.** A change runs in a thread and is answered "accepted" right away: a VPN test takes up to two
  minutes and an image pull longer, past the app's few seconds' wait. One runs at a time ("busy"). Its outcome comes
  back in `access-status` (`last_action`, `vpn_test`).
- **Action started, then poll the read** (#377's async actions). After a press, the card shows the job's progress,
  and the page reads `/api/admin/access` (the helper's `access-status`, `.snapshot`) every 3 s until the target state
  or 5 minutes. A helper that took the request but didn't answer within the app's wait (a timeout, not a refused
  connection) counts as "taken": slowness never turns into "run it by hand".
  - **#377's job contract.** A press answers `{"ok": true, "accepted": true, "job": "<12 hex>"}`. The page keeps
    the id in `state.json` (`cloudflare_job`, `tailscale_job`, `vpn_test_job`, `vpn_switch_job`) and follows that job.
    It reads it from `status`'s `jobs` (the last 20, by id), or from `job-status` with `{"job": id}` once the app's
    client can send params. A job is `{"action", "state": running|done|failed, "started", "ok", "words",
    "finished"}`; `words` carries the outcome, and a failed job reads "Couldn't connect: <words>". A successful
    `connect-tailscale` answers the node's DNS name (the helper waits up to 30 s for it, regex-checked), which the
    card shows as the tailnet address before `access-status` has it.
  - **Fallback:** `access.job()` uses `last_action` (`connector_actions`' own `last-action.json`) only when the press
    got no job id.
  - **One blocking `run`:** `connector_actions.run` blocks by default, because #377 calls it from its own job thread
    and records its return as the job's outcome. `answer()`, the stand-alone reference, still answers at once.
  - **Tested against the real thing:** `test_the_contract_against_377_s_real_helper` drives the app's routes through
    #377's real `Helper.handle`, with this module loaded into it as #377 loads it. It runs once
    `clearstream_helper.py` sits beside `connector_actions.py`, or with `CLEARSTREAM_HELPER_377` pointing at #377's
    tree; it skips otherwise. Run on 2026-12-04 against `t3-19c8fcd1-r3` (5b147d73): passed.
    `test_the_cards_follow_377_s_job_shape` pins the shapes for CI either way.
- **When the helper can't act.** A helper with no Compose file answers Connect with the command to run by hand, with a
  Copy button. It does so only for a door the card knows is off. Never for the VPN: on production that command would
  recreate gluetun and qBittorrent from the stale checkout and cut Bitmagnet off (#378 S1). Without any helper the
  cards read "unknown" and offer no button.
- **Joining it to the helper.** `connector_actions.answer(action, runner)` is the helper's whole answer for any name in
  `connector_actions.NAMES` (one line in `Helper.handle`). Or use the helper's own caps: `ACTIONS` into its allowlist,
  `READS` answered like `status` (`{"ok": true, "snapshot": {...}}`, which the app reads), and `run` as the restart, which returns at once. `test_the_contract_…` runs `answer`
  against the app's routes. Until #377 merges, the app's `access.helper` finds no `app.hosthealth` and every card
  reads "unknown".

### Installing on an existing server

The connectors' services must reach the install's Compose file without touching its VPN:

```sh
deployment/app-update.sh --check --connectors ~/.config/clearstream/docker-compose.yml LIVE_PROJECT_DIR
deployment/app-update.sh --connectors ~/.config/clearstream/docker-compose.yml LIVE_PROJECT_DIR
```

`deployment/add-connectors.py` copies `cloudflared`, `tailscale`, `gluetun-check` and the `edge` network from this
repository's compose. It adds `edge` to the app's networks and the edge subnet to its `FORWARDED_ALLOW_IPS`. Then it
proves with `docker compose config` (parsed privately: it holds secrets) that every other service, gluetun first,
renders byte for byte the same.
- **It refuses** while the running gluetun was created from another file (its compose label). Production's was
  created from the stale repository checkout, so on production it refuses until the migration and the owner-approved
  move of gluetun into the private file (OPERATIONS.md).
- **It is safe to repeat:** it keeps `FILE.before-connectors-<UTC>`, a second run has nothing to do, and it starts
  nothing.

Then the helper's unit gets `CLEARSTREAM_COMPOSE_FILE` = that file.

**Proven on a copy of production's private compose (2026-12-04, `~/.local/state/clearstream/connectors-d31/vpn-proof-*`).**
- With no gluetun to strand, `--check` passed.
- Against production's real gluetun label (a read-only `docker inspect`), it refused: "created from
  …/projects/clearstream/clearstream-nas/docker-compose.yml, not …".
- Written on the copy, the gluetun, qbittorrent, opening-engine and rackett-tailnet blocks stayed byte-identical.
- A second run: "already added; nothing changed".

## Health page

`GET /api/admin/access/health` returns one row per connector (`connector-cloudflare`, `connector-tailscale`,
`connector-vpn`) with `state` `ok` / `look` / `broken` / `off` / `unknown` and its words, for Settings → Health.

## Compose changes (day 31)

- **gluetun:** the provider, server choice and port forwarding moved from `environment:` (your-provider, your provider's city) to the
  generated `gluetun.env`. The `/etc/vpn/wireguard_*` secrets gave way to the `vpn/` folder. Its
  entrypoint refuses to start without that file (fail closed, above), and installs from before day 31 run
  `scripts/vpn-migrate.py` first.
- **New profiles:** `cloudflare` (cloudflared), `tailscale` (tailscale) and `vpn-check` (gluetun-check). None starts
  with a plain `docker compose up -d`.
- **The edge network** (`CLEARSTREAM_EDGE_SUBNET`, default `172.31.240.0/28`) holds the app and the two sidecars
  only. The app trusts `X-Forwarded-For` from it (`FORWARDED_ALLOW_IPS` gains the subnet), so rate limits see each
  visitor's own address.
- **The app no longer waits for a healthy qBittorrent:** `depends_on` is `service_started` with `required: false`,
  so a new install can open Settings and set up its VPN before gluetun has one. Downloads wait until it does.
  *Day 32:* that wasn't enough, because `up` still stopped on qBittorrent's failed wait. Now the app depends only on
  the init step, and qBittorrent is in the `vpn` profile (above).

## Validation (2026-12-03, base a7e2429)

- `tests/test_d31_access_connectors.py`, 27 tests:
  - each card's states;
  - production's set-ups shown as "set up outside";
  - secrets never echoed and each file 0600;
  - members get 403 on every route, with no helper call (member A/B);
  - CSRF;
  - gluetun's env for your-provider, Proton VPN (OpenVPN, forwarding), AirVPN (static port) and a custom `.conf`;
  - every provider in the list;
  - the helper's allowlist, its fixed commands and Test's log reading.
- Hands-on in Chromium, at desktop width and 390 px, against a checkout sandbox with a fake helper's production-like
  signals:
  - all three cards read "Connected (set up outside Clearstream)";
  - token and key saved, then shown as "•••• set";
  - Connect with no Compose file showed the command to copy;
  - the Proton VPN form showed only its fields;
  - a passed Test showed the country and the forwarded port, and Switch then read "Connected through Proton VPN";
  - no sideways scroll and no console errors.
- `docker compose config` passes with no profile, with each profile, and with the candidate missing (only
  `vpn-check` then needs it).
- Not run: a real tunnel, a real tailnet join, or a real VPN test. Those need real accounts. No container was started.

## Limits and next steps

1. **The helper join** (5 lines in `clearstream_helper.py`) and its unit's `CLEARSTREAM_COMPOSE_FILE`, after the
   self-healing team's PR merges. Until then every card uses the copy-this fallback.
2. **A Tailscale "log in" link** instead of an auth key: read the login URL from the sidecar's log through a read-only
   helper action.
3. **qBittorrent's listen port follows a forwarded port** (gluetun's `VPN_PORT_FORWARDING_UP_COMMAND`, or the app
   setting it through qBittorrent's API). Today the card shows the port; qBittorrent keeps 6881.
4. **The rest of the OSS compose:** *done on day 32.* qBittorrent's resolv.conf and entrypoint are in the repository
   (`scripts/vpn/`). gluetun's `post-rules.txt` is the owner's extra hardening, kept in
   `deployment/owner/compose.owner.yml` with the other host-specific mounts.
7. **Save without the host helper** (day 32) keeps the set-up in `vpn-candidate/`. A stranger then copies it by hand
   (docs/SETUP.md step 6). Having Save write the live folder when there is no helper and no live VPN would remove
   that step.
5. **A real-account smoke test** on the Jetson: one Cloudflare tunnel, one tailnet join, one VPN test.
6. **Production's VPN (owner's OK; not done):**
   - run `scripts/vpn-migrate.py` on production (OPERATIONS.md has the steps);
   - then move production's gluetun definition into the private compose, from the migrated `gluetun.env`
     (ROADMAP, Lead decisions 2026-12-04).

## Review (merge desk, 2026-12-04, on f095b6be): open before merge

An independent security review of #378 (one throwaway bind-mount probe on the sandbox image, read-only `docker
inspect` on production). Verified fine: merging plus an app-only deploy changes no production container; every
route is admin-only with CSRF; secrets are never echoed, files 0600 with `O_EXCL` in a 0700 folder, constant names,
the `.conf` and fields validated (no newline/`=`/`$` injection); `saw()` is bounded and cheap; uvicorn accepts the
CIDR; `connector_actions.py` uses fixed argv and timeouts; cloudflared is hardened; Serve is private by default.

**The lead's decision (2026-12-04): #378 must not be able to strand production's VPN.** Blocked unless the PR does
(a) or (b):

- **(a) Migration first (preferred):** a one-shot, idempotent step (in this doc and a script) that writes
  `gluetun.env` and the 0600 secret files from production's *current* gluetun settings (read from the running
  container's config, never printed) before any repo-compose change can apply; the repo compose then uses
  `gluetun.env` when present.
- **(b) Defaults:** with no `gluetun.env`, gluetun fails closed (no traffic) and the Health page and VPN card say
  "VPN not configured"; never a fallback to running without a VPN.
- Either way: show that the qBittorrent, engine and Bitmagnet namespaces have no route out when gluetun has no config
  (the kill switch holds); record in OPERATIONS.md that production's gluetun was created from the stale
  `~/projects/clearstream` checkout (2026-11-17) and that recreating it must use the migrated `gluetun.env`; add a
  ROADMAP item to move production's gluetun definition into the private `~/.config/clearstream/docker-compose.yml` so
  the repo compose never drives production's VPN (a separate, owner-approved change: not now). Nobody touches gluetun
  or qBittorrent on production.

Review findings:

- **Blocker B1: "Your tailnet only" can stay public through Funnel.** `tailscale-serve.json` is bind-mounted as a
  single file and `_write` replaces it with `os.replace` (a new inode); the container keeps the old one (probed:
  the host said `AllowFunnel: false`, the container read `true`). The cloudflared token likewise: Replace while
  connected keeps the old token (`up -d` doesn't recreate an unchanged service), and Clear doesn't revoke it. Bind a
  folder (`secrets/access/tailscale/` → `/config`, `TS_SERVE_CONFIG=/config/serve.json`; the same for the token) and
  `--force-recreate` in `connect-cloudflare`.
- **S1: on production, Switch writes files and shows a command that would recreate gluetun and qBittorrent from the
  stale checkout** and cut Bitmagnet off (it shares gluetun's namespace). Switch is enabled with no passing Test when
  `can_act` is false; `/vpn/apply` doesn't refuse an "outside" VPN; and once `vpn/gluetun.env` exists the card says
  "Connected through X" though production's gluetun never reads it. 409 from `/vpn/apply` and hide Switch unless
  `can_act` or a Clearstream-managed set-up is live; never show a recreate command for an outside VPN; derive
  `managed` from gluetun's `com.docker.compose.project.config_files` matching `CLEARSTREAM_COMPOSE_FILE`.
- **S2: the same-key guard misses an outside VPN**: it compares only `secrets/access/vpn/wireguard_private_key`, not
  production's `/etc/vpn/wireguard_private_key`; a Test with production's your-provider key brings up a second
  tunnel with the same key. Disable Test for an outside VPN without the helper (or a helper-side hash compare).
- **S3: "Testing…" never ends without a helper, and Connect turns a working outside tunnel into "degraded"**:
  `vpn_test={"running": True}` and `cloudflare_on`/`tailscale_on` are written before `_act` and never rolled back on
  the manual path or a 409; the page re-polls every 3 s forever. Write them only after the helper accepts.
- **S4: #377's helper answers `"not set up"`, never `"not_configured"`**, so after #377 merges `_act` gives a 409
  instead of the copy-this command; #377's loader also doesn't wire `READS` (`access-status`). One error code, and a
  contract test running #377's real `handle` against `_act`.
  *Resolved on #377's side (080beb6f):* a gated-off connector action answers `error: "not_configured"` (pinned by
  `test_contract_a_gated_off_connector_action_answers_the_code_not_configured`), and `access-status` is answered at
  once (token and peer check, no params, no cap) as **`{"ok": true, "snapshot": {...}}`**: the app must read the
  fields from `snapshot`, not spread at the top level as `connector_actions.py`'s docstring suggests.
- **S5: the gluetun hazard** (the lead's decision above). Merge + app deploy: no effect. Recreated from an updated
  checkout: with the folder missing the bind fails (hypothesis: the old container keeps running); with the folder and
  no `gluetun.env`, gluetun starts with no credentials (hypothesis: crash-loops, fail closed; downloads and Bitmagnet
  down). A safe install adds `cloudflared`, `tailscale`, `gluetun-check` and the `edge` network to the private
  `~/.config` file through `app-update.sh` only, leaves its gluetun untouched, never points the helper's
  `CLEARSTREAM_COMPOSE_FILE` at a file whose gluetun differs from the running one, and `app-update.sh --check` refuses
  when gluetun's `config_files` label is the repo file.
- **S6: the env file can turn the firewall off.** Compose pins only `FIREWALL` and `FIREWALL_INPUT_PORTS`; anything
  writing as the app's user can set `FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT` and
  `FIREWALL_OUTBOUND_SUBNETS` in `gluetun.env`. Pin both in `environment:` (it wins over `env_file`) for gluetun and
  gluetun-check; correct SECURITY.md's "the firewall still holds".
- **S7: without the helper, production's cards fall to "Off"** after a deploy or a quiet night (the outside state is
  only an in-memory visit within 15 min), offering Connect for a second tunnel. Show "unknown" without a helper.
- Nits: `.part` names by pid only and `note()` is an unlocked read-modify-write (mkstemp + a lock; also
  `connectors.Store`); `saw()` stores any Host such as `a@evil.example` (strict hostname pattern); the tailscale
  sidecar runs as root without `cap_drop`/`read_only` (run as PUID); a failed VPN Save clears every field; each press
  redraws and drops focus; the member test skips `/tailscale/disconnect`; `parse_wireguard_conf` can mix two peers;
  the bridge gateway is trusted on the edge network too (document it); check `WIREGUARD_ENDPOINT_*` vs `VPN_ENDPOINT_*`
  in gluetun v3.41; no node test for the access panel.

## Round 2 (the connectors team, 2026-12-04, on 399ab593): each finding, its fix, its proof

Tests: `tests/test_d31_access_connectors.py` (34), `tests/test_d31_vpn_migrate.py` (16), `tests/d31_access_panel.cjs`
(2, failing on f095b6be). Real-container proofs:
`~/.local/state/clearstream/connectors-d31/vpn-proof-20261204T005656Z/proof.txt`. Production was only read: labels, a
section diff, and `docker inspect` templates that print only named non-secret variables.

**The lead's gluetun decision, (a) and (b) both.**
- **Migrate:** `scripts/vpn-migrate.py` ("Upgrading: migrate first").
- **Fail closed:** the entrypoint guard ("No VPN, no downloads").
- **Kill switch, shown three ways:**
  - qBittorrent never starts beside a refused gluetun (real image and compose);
  - a container already in a namespace has no route once its owner stops;
  - the compose gives nothing in the namespace a network or port of its own (test).
- **Docs:** OPERATIONS.md records the stale-checkout origin, and the Lead-decisions row holds the owner's item.

**B1 (Funnel stayed on):** fixed.
- **Fix:** each sidecar binds a folder (`secrets/access/tailscale/` → `/config`, `secrets/access/cloudflare/` →
  `/run/secrets/cloudflare`). connect-* use `--force-recreate`. A replaced token while connected asks the helper to
  recreate; Clear while connected is refused ("Disconnect first").
- **Proof:** the repo compose's own tailscale service (image swapped for a sleeping nginx, uid 1000) read `false` →
  `true` → `false` as the page flipped Funnel. The old single-file bind stayed stale.
- **Tests:** `test_the_sidecars_bind_folders_never_single_files`, the Tailscale card test (Funnel off again), and the
  Cloudflare test (Replace → recreate).

**S1 (production Switch):** fixed.
- **No Switch for an outside VPN:** `managed` comes only from the helper's `vpn_managed` (gluetun's compose label
  equals its Compose file). Switch is offered and `/vpn/apply` accepted only then, or when there is no gluetun yet.
  Otherwise the answer is 409, and the live files are restored if the helper doesn't take it.
- **No recreate command, ever:** `MANUAL` has none for the VPN.
- **No false claim:** a `gluetun.env` alone never says "Connected through …".
- **The helper checks too:** `apply-vpn` checks the label itself and runs nothing for production's gluetun.

**S2 (same key):** fixed. The helper fingerprints the key the running gluetun reads (inline, its `*_SECRETFILE` or
the default file) inside the container: 16 hex of SHA-256; the key never leaves.
- **On the page:** `same_key` compares it with the candidate's, and Test is refused.
- **In the helper:** `test-vpn` compares again before starting anything.
- **Proof:** in a real gluetun container, the fingerprint matched the app's for both a secret file and an inline
  variable.

**S3 (state before the answer):** fixed. Connect, Disconnect, Test and Switch write nothing until the helper takes
them. A refusal or `not_configured` leaves the card as it was, so a Connect on production can't make its outside tunnel
read "degraded". The "Testing…" state comes from the helper's own `vpn-test.json`.

**S4 (one code):** `not_configured` everywhere (`connector_actions.NOT_CONFIGURED == access.NOT_CONFIGURED_CODE`, a
test).
- **The helper's answer:** `connector_actions.answer()`, run against the app's routes in the contract test.
- **For #377:** answer `not_configured` (not "not set up"), route `access-status` (READS, answered
  `{"ok": true, "snapshot": {...}}` like `status`: the app reads `.snapshot`, and the contract test checks it), and run connector actions
  in the background or through `answer()`. As written, its foreground run would hold a two-minute test past the
  app's wait.

**S5 (safe install):** `app-update.sh --connectors` → `deployment/add-connectors.py` ("Installing on an existing
server").
- **What it touches:** only the three services and edge.
- **How it proves it:** a render comparison.
- **When it refuses:** while gluetun's label is another file (proven on a copy of the private compose).
- **Only the connectors install refuses** (the lead confirmed, 2026-12-04), not every `app-update.sh --check`: app-only
  deploys (`up -d --no-deps app`) never touch gluetun, and production's label is the stale checkout's today.

**S6 (firewall):** pinned in `environment:` for gluetun and gluetun-check:
- `FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT: 'on'`;
- `FIREWALL_OUTBOUND_SUBNETS: ''`;
- `DNS_KEEP_NAMESERVER: 'off'`;
- beside `FIREWALL`, `FIREWALL_INPUT_PORTS` and `WIREGUARD_ALLOWED_IPS`.

A note on the brief's "=off" (the lead confirmed `on`, 2026-12-04): `off` would DISABLE the firewall. The image's default and production's value are `on`,
checked read-only.
- **Proof:** a `gluetun.env` setting all of them the weak way, rendered by `docker compose config`, still came out
  pinned for both services.
- **Test:** `test_gluetun_env_can_never_weaken_the_firewall`.

**S7 (Off without a helper):** fixed. Without the helper and with no recent visit, a door reads "unknown" and offers no
Connect, and the route refuses (`test_without_a_helper_a_door_is_unknown_…`, the node test).

**Nits.**
- `.part` names: `mkstemp`.
- `note()`: under a lock.
- `saw()`: keeps only a strict host name.
- The tailscale sidecar runs as PUID with `cap_drop: ALL` and a tmpfs `/tmp`. Not `read_only` yet: its state needs a
  check with the real image.
- A refused VPN Save keeps the typed fields.
- The member test covers `/tailscale/disconnect`.
- A `.conf` with two peers takes the first one whole.
- `WIREGUARD_ENDPOINT_*` is right for v3.41.3: the image has no `VPN_ENDPOINT_*`, checked read-only.
- The node test now exists.

**Still open.**
- **Focus:** each press still redraws the cards and drops focus.
- **The edge gateway:** the edge subnet's gateway (`.1`, the Docker host) is trusted for forwarded headers too, as
  127.0.0.1 already is. A fixed sidecar address would narrow it.
- **The second store:** `connectors.Store` (day 29) keeps its pid-named `.part` and unlocked write.

## Re-review of round 2 (merge desk, 2026-12-04, on 86d27c4b, with b01115d8 and cae511ab): no blockers

The independent re-review (two throwaway `--network none` containers; read-only inspect of production's gluetun and
app, named variables only). Passed: B1 (folder binds, the proof false → true → false, `--force-recreate`), S1 for
production (no compose file, the stale label: no Switch, 409 before promoting, no VPN command in `MANUAL`), S2 (the key
hashed inside gluetun with a shell builtin; the browser gets `same_key` only), the migration (names only on every
path, 0600 `O_EXCL` in a 0700 work folder, idempotent, exit 3 rather than overwrite, exit 4 without gluetun;
production's inline key is empty, so it takes the secret files), fail closed (the guard needs `CLEARSTREAM_VPN=1` from
`env_file` and a non-empty file; a partial file never turns healthy), **production's gluetun recreated after migration
comes up as today** (same image, provider/type/city, byte-identical keys via `*_SECRETFILE`, pins equal to live
values), the safe install (refused on production's real label; full rendered gluetun compared; `--check` starts
nothing; the normal `app-update.sh` path unchanged), S4 fixed in b01115d8 (`.snapshot`), S6, S7. Should-fix, none
reachable on production today:

1. **"VPN not configured" never shows**: with `restart: unless-stopped` a crashed gluetun reads `Running=true`,
   `restarting`, exit 78 (probed; the proof too), but `connector_actions.py` looks for `false|78`, so the card says
   "degraded" and Health "broken" (still fail closed). Add `.State.Restarting`/`.State.Status` to `VPN_FORMAT`, treat
   78 while restarting or exited as refused; the test fakes `false|78`.
2. **`managed` proves where gluetun came from, not that it reads `gluetun.env`**: production's private compose defines
   gluetun inline; recreated from it, the label matches, `add-connectors` passes and Switch would recreate the same
   your-provider tunnel, cut Bitmagnet off and claim the new provider. Also require `CLEARSTREAM_VPN=1` in its environment and
   the `/run/secrets/clearstream-vpn` mount; `add-connectors` refuses a target whose gluetun lacks the `env_file`/bind.
3. **`vpn_live` is recorded before the switch's outcome** (`routers/access.py`): a background `apply-vpn` that fails
   leaves the promoted files and "Connected through <candidate>" (after 300 s of "Couldn't switch"); a helper timeout
   counted as accepted makes it likelier. Label from the helper's `live_vpn`, or record on a successful `last_action`;
   restore the live files on failure.
4. **The same-key guard fails open on read errors**: `candidate_key_hash` parses `compose config` output joined with
   stderr (any warning → empty hash → check skipped); a failed `docker exec` gives an empty live hash. Refuse Test
   ("couldn't check the key") for WireGuard when either hash is empty while gluetun runs; read the candidate key from
   its folder.
5. **"Testing…" can stick for good**: `vpn-test.json` `running: true` isn't rewritten if `test_vpn` raises or the
   helper restarts; Save doesn't clear it. Write the result in a `finally`; treat `running` older than ~3 min as stale.
6. **A test result isn't tied to the set-up it tested**: Switch enables on an older passing test after a new Save, and
   the server doesn't require one. Drop it when `test.at < candidate.at`; optionally refuse `/vpn/apply` without one.

Nits: the migration silently drops settings outside its lists (port-forwarding credentials, inline OpenVPN key/cert,
`HTTPPROXY*`, custom `HEALTH_*`/`DNS_*`: list them and stop; production is unaffected); inline key preferred over the
secret file (check gluetun's order); `secrets/access` made 0755 (root-owned under `sudo`); `add-connectors.py`
renders without profiles, so its unexpected-services check never sees the three services (`COMPOSE_PROFILES='*'`);
#377's busy answer for a connector reads as its words, alerts ": busy" and spends a cap slot; `access-status` runs
`docker exec` in production's gluetun on every view (only with a candidate, or cache); the tailscale sidecar as PUID
with `cap_drop: ALL` not proven with the real image. Not determined: real tailscaled re-applying `serve.json`; the
stale checkout's `DATA_ROOT` (the migration's `--data-root` must match the compose that recreates gluetun).

## Round 3 (the connectors team, 2026-12-04, on 711f0be2): the re-review's six should-fixes

Each has a test that fails on 711f0be2 and passes now: 13 tests, run against 711f0be2's code in a throwaway
worktree. Real-Docker check (`connectors-d31/vpn-proof-*/proof.txt`, "r3"): three throwaway gluetun-image containers,
`--network none`.

1. **"VPN not configured" shows.** `VPN_FORMAT` reads `.State.Status|.State.ExitCode`, and exit 78 while
   `restarting` or `exited` is "refused" (`connector_actions.refused`).
   - Real Docker: a guard-stopped container with `restart: unless-stopped` read `restarting|78|Running=true` →
     `{"refused": true}`.
2. **Managed means it reads `gluetun.env`.** `vpn_managed` needs three things: the label matching the helper's Compose
   file, the `/run/secrets/clearstream-vpn` folder mounted, and either `CLEARSTREAM_VPN=1` in gluetun's environment or
   a guard stop for want of the file (a new install's first Switch). `add-connectors.py` refuses a target whose gluetun
   has neither the `env_file` nor the folder.
   - Real Docker: the same label with the provider inline was `managed=False`; with the marker and the folder,
     `managed=True`.
3. **`vpn_live` only on success.** Switch records `vpn_pending` and keeps the previous live files in `vpn-previous/`
   (0600). `access.settle_switch` does the rest:
   - when the helper's `apply-vpn` job ends well (or, with no job, the new provider is live and healthy after 5 min),
     the pending set-up becomes `vpn_live`;
   - when it fails, the previous files are put back for gluetun's next start, and `vpn_live` never names the failed
     one.
   - "Connected through X" names the provider the helper reads from the running gluetun, never the saved one.
4. **The key check fails closed.** For a WireGuard candidate, the helper's test refuses (`key_unchecked`) when the
   candidate's key or a running WireGuard gluetun's key can't be fingerprinted. It refuses (`no_candidate`) when the
   candidate folder can't be found. The compose config is now found behind a warning, which the Runner joins to it. The
   page disables Test with the same reason.
5. **"Testing…" ends.** The helper writes the result in a `finally`, so a crash writes `failed`. On the page, a test
   still "running" after 3 minutes reads "stopped without an answer".
6. **A result names its set-up.** The app and the helper compute the same 16-hex fingerprint of the saved files
   (`config_fingerprint`, tested equal). The test result carries it. Switch is ready only on a passing test of the
   set-up as saved now, and `/vpn/apply` refuses otherwise.

**Nits done:** under `sudo` the migration hands `secrets/` and `secrets/access/` to PUID too. The live key's
fingerprint is cached for 60 s and read only for a WireGuard gluetun, so not every view runs `docker exec`.

**Nits not done:**
- the migration doesn't yet list and stop on settings outside its lists (production carries none);
- `add-connectors` still renders without profiles (rendering `vpn-check` needs a saved candidate);
- the tailscale sidecar as PUID with the real image;
- #377's "busy" spending a cap slot is the self-healing team's.

## Review of round 3 (merge desk, 2026-12-04, on df8f3fde): one blocker, none reachable on production

Production stays blocked (OPERATIONS.md) and nothing here acts on it: every action stops at `not_configured`,
`vpn_managed` is False without a compose file, and `settle_switch` needs a `vpn_pending` only a switch the helper took
can create. Passed: (1) "VPN not configured" (exit 78 with restarting/exited); (2) `managed` (label, folder, and
`CLEARSTREAM_VPN=1` or a guard stop; add-connectors refuses an inline gluetun); (5) "Testing…" ends (a crash wrote
`failed`); (6) the fingerprint on both sides, `switch_ready` required, `/vpn/apply` 409 otherwise; the job contract
(through #377's real `Helper.handle`: the only thread is #377's `_run`; jobs record done, failed, `no_candidate`,
`failed (RuntimeError)`; every command time-bounded); #380's vpn-migrate byte compare intact; the DNS-name answer
(an `<img onerror>` name rejected). No VPN recreate command is ever shown.

- **Blocker B1: a switch that worked can be undone by opening the page late, breaking the VPN at gluetun's next
  restart.** `settle_switch` finds its job through `job()`, which ignores jobs older than 300 s, then guesses (gluetun
  healthy and live provider = new); a failed guess restores the previous files (probe: the job ended OK, the page opened
  10 min later while gluetun read "starting", and the old your-provider files and key went back while Proton ran). The helper
  not answering, or `live_vpn` None, does the same. Docker fixes `env_file` at create but gluetun re-reads key files at
  each start, so the next restart runs the new provider with the old key: the tunnel fails, downloads stay off. A real
  `apply-vpn` failure after gluetun was recreated has the same mismatch (restoring files doesn't roll gluetun back), and
  the card's "back in place for gluetun's next start" is wrong on both paths. The reverse (scenario C): a same-provider
  switch settled late records the new set-up in `vpn_live` though nothing was recreated. Fix: settle from the press's
  own job id (`vpn_switch_job`, via `tracked_jobs`/`job-status`) whatever its age; without a job never restore for want
  of evidence, only on a confirmed failure; after restoring, have the helper recreate gluetun from the restored files
  (a rollback `apply-vpn`), or don't restore once gluetun was recreated; fix the card text.
- **S1: a failed switch deletes the live `wg0.conf`**: `promote_vpn`/`keep_previous` handle the secret files and
  `gluetun.env`, but `previous()` returns all of `CANDIDATE_FILES` (`wg0.conf` as `""`) and `restore_vpn` deletes empty
  ones; an install migrated with `WIREGUARD_CONF` then can't start its "set-up that worked before" (production uses a
  key file). Restore only the names `keep_previous` saw.
- **S2: the same-key check still lets a test run when reading the live gluetun fails** (inspect rc≠0, e.g. a timeout
  under load → `live_vpn` None → comparison skipped; probe: same key, inspect timing out → `compose up gluetun-check`).
  Treat only "No such object" as no gluetun; any other failed read → `key_unchecked`.
- Nits: `TS_NAME`'s `$` matches before a trailing newline (use `fullmatch`/`\Z`); the DNS wait is ~43 s worst case,
  not ≤30; `TEST_STALE` 180 s vs a test that can take ~6 min (an image pull) (use the job's `running`); the module
  docstring still says actions run in their own thread and `run` returns at once; `add-connectors` checks only the
  `env_file`/folder strings, so inline provider or keys under `environment:` (which override `env_file`) pass; #377's
  phone alert carries the job's words (the tailnet DNS name goes to Pushover; a refused switch alerts "switched…").
- Not determined: real Docker proof that a restarted gluetun keeps create-time `env_file` while re-reading key files (B1
  depends on it; standard behaviour); a tailscaled sidecar's stderr warnings would cost the DNS name (the Runner joins
  stderr), not safety; whether any non-production install has the connectors installed today.

## Round 4 (the connectors team, 2026-12-04, on 83ed2901): a Switch ends with files that match gluetun

Started from #386's head 83ed2901 (the desk's notes above). The default branch was still 79425af1, #386's own base, so
there was nothing to merge. 19 tests fail on 83ed2901 and pass now; each was run against 83ed2901's code in a
throwaway worktree, and each fails for the behaviour (below). The contract test ran against #377's real
`clearstream_helper.py` (self-healing-admin e66f76fb, copied beside `connector_actions.py` for the run, not
committed): passed, and passed 5 of 5 repeats.

**The rule (the lead's).** Docker reads gluetun's `env_file` only when it creates the container, while gluetun reads
its key files at every start. So after a Switch the live files must stay the ones the running gluetun was created
from, or its next restart runs one provider with another's key. Nothing is put back without positive evidence; an
unknown answer stays "still checking".
- Real Docker, this host (Docker 29.0.4, a throwaway container on the CI image, `--network none`): created with
  `--env-file` saying your-provider, then the env file and a bound key file both changed, then `docker restart`. Afterwards
  the environment still said your-provider and the key file read the new key. This was the review's "not determined".

**B1: `access.settle_switch`.**
- **The press's own job, any age.** `switch_job` finds the press's `vpn_switch_job` through `tracked_jobs` (status's
  jobs, else `job-status`). For a helper without job ids it uses `last_action`, when that started after the press.
  `job()`'s 5-minute limit no longer applies to a Switch.
- **The outcome** (`gluetun_created` is new in `access-status`: Docker's `.Created`, from the same `docker inspect`
  template, as epoch seconds; the press's time `vpn_switch_at` is now taken just after the new files are written,
  before the helper is asked):

  | What the page reads | What happens |
  | --- | --- |
  | the job worked | the new set-up becomes `vpn_live` |
  | it failed, and gluetun was created before the press, or is gone | the switch never reached gluetun: the previous files go back; "Couldn’t switch the VPN: …. The set-up that worked before stays in use." |
  | it failed, and gluetun was created after the press | gluetun runs the new files, so they stay (`vpn_live` names them): "…. The VPN already restarted with the new set-up, so that one stays in use; check Settings → Health." |
  | the job is still running, the helper doesn't answer, or no creation time | nothing changes: "Still checking how the VPN switch went…" (or "Switching…" while the job runs) |
  | no word from the job 15 min after the press (`SWITCH_LOST`: the helper died mid-switch; `perform`'s commands are time-bounded) | decided by the creation time, as for a failure ("it didn’t report back") |

- **Recreate-then-failure: keep, not roll back.** The lead allowed either. A rollback is a second VPN restart from a
  page view, and it can fail the same way (then the files would need putting back again). Keeping the new files is
  consistent with what runs, and the set-up passed a Test minutes before.
- **No second Switch while one is pending.** `/vpn/apply` answers 409 "The last VPN switch is still being checked",
  and the card offers no Switch or Test. A second Switch would have kept the first one's files as "the set-up that
  worked before".
- **A failed switch's words stay 5 minutes from when the page first saw the outcome**, so a late page open still says
  it (`vpn_switch_result`). Before, they disappeared 5 minutes after the job ended.
- **Status's jobs are cached for 5 s** (#377's `SNAPSHOT_TTL`), so a job status lists as running is confirmed with
  `job-status`. Without that check, the contract test failed: status still said "running" after the job ended, and
  the card said "Connecting…".

**S1: a failed switch keeps `wg0.conf`.** `previous()` returns only `PROMOTED` (the secret files and `gluetun.env`, the
names a Switch replaces). An install migrated with `WIREGUARD_CONF` keeps its `wg0.conf`.

**S2: a failed read of gluetun is not "no gluetun".** `live_vpn` returns None only for Docker's "no such object"
(Docker 29 writes it in lower case: checked on this host, matched either way); any other failed read, or a provider it
can't parse, is `{"unknown": true}`. A WireGuard candidate is tested only when Docker says there is no gluetun, or it is
OpenVPN or guard-stopped, or both keys were read and differ (`keyed`). The page's `key_unchecked` follows the same
rule.

**Nits.**
- `TS_NAME` and `HASH` end in `\Z`, so `$` no longer allows a final newline (both modules); `JOB_ID` too.
- The tailnet wait cuts each read and pause to the time left, so it ends within about a second of `NAME_WAIT` (30 s;
  it could reach about 43 s).
- "Testing…" follows the test's job while it runs (an image pull can take minutes). A job that ended more than 30 s
  ago, with no result written, reads "stopped". Without a job, `TEST_STALE` is 420 s, past `test_vpn`'s own limits
  (about 6.5 min).
- The module docstring says how #377 runs an action (its job, `run(background=False)`).
- `add-connectors` refuses a gluetun that sets any of the migration's set-up keys under `environment:`, which would
  override `gluetun.env`. The list is tested equal to `vpn-migrate.py`'s `PROVIDER_KEYS` and `SECRETS`.
- The helper's action labels say what was asked ("switch the VPN to its new set-up"), never that it was done, since
  #377's phone alert puts them before the outcome.

**Hands-on (sandbox, Chromium, 1280 px and 390 px).** A frozen checkout sandbox, signed in through 127.0.0.1. The
fake helper was a sandbox-only `app/hosthealth.py` scripted from a file in the container, not committed. Each
scenario pressed Save, then Test, then Switch on the real page. Evidence:
`~/.local/state/clearstream/connectors-d31/r4-handson-20261204T052841Z/` (log, card screenshots, script).
- **A, a late open after a good switch** (job done 10 min earlier, gluetun "starting"): the files stayed Proton with
  Proton's key, `vpn_live` was Proton VPN, and the card read "The VPN isn’t connected…" (gluetun still starting).
- **B, the helper timing out at that open:** "Can’t check the VPN from here…", the files unchanged and still pending.
  Then it answered without the job: "Still checking how the VPN switch went…", with no Switch button.
- **C, recreated then failed:** the card read "Couldn’t switch the VPN: failed (exit 1). The VPN already restarted
  with the new set-up…", and the files stayed Proton.
- **D, never reached gluetun:** "… not switched. The set-up that worked before stays in use. Connected through
  your-provider.", and the files were back on your-provider with its key.
- No sideways scroll and no console errors at either width.

**Not done, and next.**
- Once the saved set-up is the one in use, the card still says "Nothing changes until you switch" and offers Switch
  (a retry); this was already so after a good switch in round 3. It needs a word in `connectors.js`, priced on gzip.
- For #377 (the self-healing team): its phone alert sends a connect job's words, the tailnet DNS name, to Pushover.
  Its `containers()` matches Docker's "No such object" case-sensitively, so on Docker 29 a missing container reads
  "unknown" (fail-safe; the VPN card also reads the helper's own `live_vpn` None as gone).
- Production stays blocked (OPERATIONS.md). Nothing here ran on production.

## Re-review of round 4 (merge desk, 2026-12-04, on 53c77a32): B1 fixed except one case, fixed by the desk

The re-review walked every failure point of a Switch: refused before the write, refused by the helper, the restart
failing before or after gluetun is recreated, gluetun gone, an unknown creation time, a helper crash mid-job, and an
app restart. Round 4 ends each one with the files gluetun was created from, or with "Still checking…". The 19 tests
of the round fail on 83ed2901 and pass on 53c77a32. The job contract is unchanged, and no secret is logged. One
blocker and two should-fixes remained. The desk fixed them on the carrier (#386), each with a test that fails on
53c77a32:

- **B-1: two pages settling one switch deleted every live VPN file.** `view` reads the state, then waits seconds on
  probes and the helper before it settles. The Connectors page (it polls every 3 s while a switch is pending) and the
  Health page, or a second device, could both settle the same failed switch. The second page worked from the old
  state. It "restored" the previous set the first page had already forgotten. Every name read "", and restore deleted
  `gluetun.env` and the keys, so gluetun's next start refused to run while the card said the old set-up was still in
  use (probed on 53c77a32).
  - Now `settle_switch` runs one at a time (`_settle_lock`) on the state as it is now. If the switch was settled
    since the page read it, it only draws.
  - `keep_previous` ends by writing a marker (`.kept`). `previous()` answers None without it, and nothing is
    restored from None, so "forgotten" is never read as "had none".
- **S-1: a double press on Switch.** Two presses could both pass the "still being checked" check across its awaits,
  and the first's refusal would write the old files under a gluetun the second recreated. The route now runs one
  Switch at a time (`_switch_lock`); a second press then meets the pending switch and gets 409.
- **S-2: an app killed while asking the helper.** The new live files were written first, and the previous files and
  the pending switch were saved only after the helper answered (up to 6 s). An app killed in between left new files
  with no record, and gluetun's next restart then ran one provider with the other's key.
  - Both are now written ahead, before the new files, along with clearing the last switch's job id. A killed app
    leaves a switch that settles after `SWITCH_LOST` by gluetun's creation time, like any other.
  - A refusal undoes the record: old files, nothing pending, nothing kept.

Not changed: connectors.js doesn't disable Switch while its request is in flight. The server's lock makes a second
press harmless, and connectors.js sits at 4,983 of its 5,030 B budget. The nit about `tracked_jobs` asking job-status
one key at a time stays as it is: it never blocks the loop, and with the lock a stale page can no longer act on what
it read.

**The re-check of these fixes (a28bd4b7): ship.** Three small points, fixed on the carrier:
- **S-1 had no test.** `test_s_1_two_presses_at_once_switch_once` sends two presses at once, with a helper that takes
  1 s. Exactly one is taken, the other gets 409, and the kept set is the original. It fails on 53c77a32.
- **N-1: an app killed mid-promote, or mid-undo, then a gluetun recreated after the press.** Creation time alone
  said "kept" over old or mixed files. The route now notes `vpn_promoted` false in its written-ahead record and true
  with `pressed` once the new files are whole, and `undo()` clears it first. A settle keeps the new files only when
  it is not false; otherwise the previous files go back. `test_n_1_an_app_killed_mid_promote_is_never_kept` covers
  this.
- **N-2:** the Switch lock is made per app (`state._switch_lock`, classified "server" in the privacy manifest), so
  it is never bound to another app's event loop.
