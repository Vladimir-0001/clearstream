# Set up Clearstream

Follow these steps in order on the machine that will run Clearstream (a NAS, a mini PC or any Linux box). Steps 1 to
5 get you to the app and your own films. Step 6 (downloads) needs a VPN and is optional.

Measured on a blank test machine (2026-12-04, an arm64 Jetson): from a fresh clone, the app answered about 10 seconds
after step 2's command, with no other commands. A first build on a machine that has never built it takes a few
minutes more (on that machine, about 1–2 minutes to build and 30 seconds of downloads).

## What you need

- **Docker Engine with Compose v2.** Check with `docker compose version`; it should print v2 or later. On most Linux
  systems your user must be in the `docker` group (or put `sudo` before each `docker` command below).
- **git**, and about 2 GB of free disk for the image.
- **Port 8000** free on the server.

## 1. Get Clearstream

```sh
git clone <the repository's URL> clearstream
cd clearstream/clearstream-nas          # the folder that holds docker-compose.yml
```

(In the open-source repository, `docker-compose.yml` is at the top: there, skip the second folder.)

## 2. Start it

```sh
docker compose up -d --build
```

That's the only command. It builds the app, makes its folders under `volumes/` with the right owner, and starts it.
You don't need a `.env` file, `mkdir`, `chown` or a VPN first.

To check it worked, run `docker compose ps`:

| Name | What you should see | What it means |
| --- | --- | --- |
| `clearstream-app` | `Up … (healthy)` | The app is running. "starting" for the first 20 s is normal. |
| `clearstream-init-1` | `Exited (0)` | It made the folders, then stopped, as it should. |
| `clearstream-gluetun` | `Restarting (78)` | **On purpose, until you add a VPN (step 6).** gluetun is the VPN. Without one it refuses to start, so nothing can download outside a VPN. |

If the app isn't healthy, see [If something goes wrong](#if-something-goes-wrong).

## 3. Open it

- **On the server itself:** open <http://localhost:8000>.
- **From another computer at home:** the app listens only on the server's own address (`127.0.0.1`), for safety.
  Either:
  - forward the port over SSH: `ssh -L 8000:localhost:8000 you@your-server`, then open <http://localhost:8000> on
    your computer; or
  - open it to your home network: `cp .env.example .env`, set `CLEARSTREAM_BIND=0.0.0.0` in `.env`, run
    `docker compose up -d`, and open `http://<the server's address>:8000`. It's plain HTTP, so only do this on a home
    network you trust (docs/SECURITY.md, "TVs and the LAN").
- **From anywhere, phones and TVs included:** set up Tailscale or a Cloudflare Tunnel later, in Settings → Connectors
  (docs/CONNECTORS.md).

## 4. Create your account

The first page asks for a **bootstrap token** and a password. The token proves the server is yours, so nobody else
who reaches the page first can claim it. Print it with:

```sh
cat volumes/config/clearstream/bootstrap-token
```

Paste it, choose a password (12 characters or more), and press **Create account**. You're the administrator.

## 5. Follow the setup guide

A seven-page guide opens by itself. On a new install without a VPN, this is what to expect:

1. **Welcome:** choose the language films, shows and subtitles start in.
2. **Your library folders:** "Empty for now" for the downloads folder is fine.
3. **Where films come from:** the Internet Archive's public-domain films are on. Keep them, or add your own indexer
   later.
4. **Downloads and VPN:** "Downloads are off until a VPN is set up". That's expected until step 6. You can still play
   your own films.
5. **Watching away from home:** Tailscale and Cloudflare Tunnel. Choose **Only at home** to skip this for now.
6. **Optional extras:** free keys for nicer pictures and subtitles. Everything works without them.
7. **Almost ready:** a summary that says downloads are off for now (it reads **Everything's ready** once the VPN is
   set up), then **Find something to watch**.

Some cards say **"Can't check … without the host helper"**. The **host helper** is a small optional program that runs on
the server itself, outside Docker. It lets the app's buttons (Connect, Test, Switch, Fix it) start and stop
containers, because the app is never given control of Docker. Without it, everything still works: those cards just
can't check or act, and this page tells you the command to run instead. To install it, see
docs/OPERATIONS.md, "Health page: the host helper".

### Play a film you already have

Put a video file in `volumes/downloads/`, which is the downloads folder next to `docker-compose.yml`. Then open
**Library → Scan library**, and the film appears. Press it, then **Play**.

To show a folder you already have (for example a NAS share), set `CLEARSTREAM_MEDIA_DIRS` and mount the folder. Create
`docker-compose.override.yml` next to `docker-compose.yml`. Compose reads that file by itself.

```yaml
services:
  app:
    volumes:
    - /path/to/your/films:/media/films:ro
    environment:
      CLEARSTREAM_MEDIA_DIRS: /media/films
```

Then run `docker compose up -d` and **Scan library**.

## 6. Downloads (optional: needs a VPN)

Clearstream only downloads through a VPN. qBittorrent runs inside the VPN container (gluetun), so without a working
VPN nothing downloads at all. You need an account with a VPN provider: gluetun supports most of them
(docs/CONNECTORS.md, "Bring your own VPN").

1. **Enter your VPN.** Open **Settings → Connectors → VPN for downloads**, choose your provider, fill in what it asks
   for, and press **Save**.
2. **Turn it on.**
   - **With the host helper:** press **Test connection**, then **Switch**. That's all. Switch also adds
     `COMPOSE_PROFILES=vpn` to `.env` (step 4).
   - **Without the host helper:** Save keeps your set-up in a waiting folder. Copy it to the live folder, keep
     downloads on across restarts (step 4), then start the VPN and qBittorrent. If `.env` already has a
     `COMPOSE_PROFILES=` line, add `,vpn` to that line instead of running the `echo` line:

     ```sh
     cp -p volumes/data/secrets/access/vpn-candidate/* volumes/data/secrets/access/vpn/
     echo COMPOSE_PROFILES=vpn >> .env
     docker compose up -d --force-recreate gluetun qbittorrent
     ```

     (If `cp` says "Permission denied", put `sudo` in front of it. The folder belongs to the app's user, `PUID`.)
3. **Check it.** Run `docker compose ps`. `clearstream-gluetun` and `clearstream-qbittorrent` should both say
   `(healthy)` within about a minute. If gluetun keeps restarting, `docker compose logs gluetun` says why (usually a
   wrong key or server).
4. **Why `COMPOSE_PROFILES=vpn`.** qBittorrent is in Compose's `vpn` profile, so that a plain `docker compose up`
   works before you have a VPN. With that line in `.env` (Switch writes it; the commands above add it), plain
   `docker compose up -d` and `docker compose down` include qBittorrent too. Without it, a later `up` that recreates
   gluetun leaves qBittorrent cut off, and downloads stop. If your `.env` already has a `COMPOSE_PROFILES` line, add
   `vpn` to it (`COMPOSE_PROFILES=jellyfin,vpn`) instead of a second line.

You don't need qBittorrent's password: the first start gives it one and tells the app. (An install from before
day 32 that already has a qBittorrent keeps its own: put that password in `.env` as `CLEARSTREAM_QBIT_PASSWORD`.
`docker compose logs init` says so.)

Then connect somewhere to find films: see [docs/SOURCES.md](SOURCES.md).

## If something goes wrong

| What you see | What to do |
| --- | --- |
| `clearstream-app` isn't `healthy`, or the page doesn't load | `docker compose logs app` shows why. `docker compose logs init` lists any folder it couldn't fix, with the one `sudo chown …` command that fixes it. |
| "bind source path does not exist: …/downloads" | Your downloads folder (`DOWNLOADS_ROOT` in `.env`) doesn't exist. Clearstream won't create it, so that a drive that isn't plugged in can't fill your system disk. Create it, or plug the drive in, then run `docker compose up -d` again. |
| "port is already allocated" | Something else uses port 8000. Set `CLEARSTREAM_PORT=8010` (or any free port) in `.env`, then run `docker compose up -d`. |
| `clearstream-gluetun` says `Restarting (78)` | Expected until step 6. |
| I lost the bootstrap token | It's in `volumes/config/clearstream/bootstrap-token` until the first account exists. |

## Updating

From the same folder: `git pull`, then `docker compose up -d --build`. Your account, library and settings stay in
`volumes/`. The safer path, which checks the new version and goes back by itself if it fails, is
`deployment/app-update.sh update` (README, "Updating").

## Starting over

`docker compose --profile vpn down`, then delete the `volumes/` folder except `volumes/downloads/` (your films). The
next `docker compose up -d --build` starts as new, with a new bootstrap token.

## How this was checked (day 32)

- **On a blank test machine** (the Jetson, arm64, 2026-12-04), from a fresh clone of the commit in an empty folder,
  with memory caps only: `docker compose up -d --build` exited 0 in 7 s (image layers already cached). The app was
  healthy at the first check, and every folder belonged to 1000:1000, with no other command. Without a VPN, the guide
  ran to its end, and a file put in `volumes/downloads` played after **Scan library**.
  - A rerun on what a failed first run leaves (root-owned empty folders) with `PUID=1001` came up healthy, with those
    folders handed to 1001.
  - The VPN command in step 6 starts qBittorrent through its profile. With no VPN it stays `Created` behind gluetun's
    health check, and the app keeps running.
  - A real qBittorrent 5.1 accepted the password the init step gave it, and printed no temporary password.
- **Tests:** `tests/test_d32_stranger_compose.py` checks that the default compose names no tailnet host, no owner
  path and no relay. It also checks that a plain `up` needs no VPN, that qBittorrent stays behind gluetun, and the init
  step's ownership and password rules. The same patterns all match the day-31 compose.
- **Not checked:** a real VPN and a real download (no VPN account on the test machine), and Docker Desktop on macOS or
  Windows.

## The first-run setup (for developers)

How the guide works (its routes, its pages, the review of #394 and its tests) is in [FIRSTRUN.md](FIRSTRUN.md). It
was this page until day 32.
