# Set up Static

This guide takes you from an empty computer to a film on screen. You need about ten minutes and a terminal for one
command. The rest happens in your browser.

The project’s repository, folders and commands use its earlier name, `clearstream`.

## What you need

- A computer that stays on, with about 4 GB free on its own disk for Static itself. Films need their own space, there
  or on another drive. A drive that is nearly full of films is fine: Static just can’t save many more on it.
- **Linux** for all of this guide. Other systems work with [some limits](#mac-windows-and-nas).

You don’t need a VPN, a graphics card or a subscription.

## 1. Install it

In a terminal on that computer, as your normal user and without `sudo`:

```sh
sh -c "$(curl -fsSL https://raw.githubusercontent.com/Vladimir-0001/clearstream/main/install.sh)"
```

It looks at your computer, says what it will do, and asks before it changes anything. It installs Docker if that’s
missing, puts Static in a folder called `clearstream` in your home folder, and starts it. The first start takes a few
minutes.

It asks two questions:

- **Where should films go?** This computer’s own disk, or another drive that is plugged in.
  [About drives](#keep-films-on-another-drive).
- **Should your home network be able to open Static?** Say yes for phones and TVs at home. This connection isn’t
  encrypted, so say no on a rented server or on a network you share with strangers.

You can run it again at any time. It asks its questions again and skips what is already done. To see every option, run `sh install.sh --help` in the `clearstream` folder. To read
the script first, [open it here](../install.sh). If you’d rather do each step yourself, see
[Install it by hand](#install-it-by-hand). [AI-AGENTS.md](../AI-AGENTS.md) has the steps for an AI agent.

## 2. Create your account

The installer ends with a link. Open it and choose a password of at least 12 characters.

The link works once and for one hour, so nobody else can claim your server. If you need another one, run this in the
`clearstream` folder:

```sh
sh install.sh --setup-link
```

The page shows your user name, `admin`. That account runs the server. For your phone and TV, make an ordinary one in
step 3.

## 3. Open it

On the same computer, open [localhost:8000](http://localhost:8000). If port 8000 was taken, the installer says which one
it used instead.

**If a `docker` command in this guide says `permission denied`**, put `sudo` in front of it. After a normal
installation, Docker listens only to the administrator.

**From your phone and TV at home**, open the address the installer shows for your home network. If you said no to that
question and want it now, add this line to `.env` in the `clearstream` folder and run `docker compose up -d`:

```
CLEARSTREAM_BIND=0.0.0.0
```

Before you leave the server’s computer, make an ordinary account: open **Accounts**, then **Add account**. `admin` can’t
sign in with a password from another device at home. That connection isn’t encrypted, so others on your Wi-Fi could read
the password.

Then, on your phone, open `http://` followed by the server’s address on your network and `:8000`, and sign in with the
new account.

**From another computer, without opening your network**, make a private tunnel and then open
[localhost:8000](http://localhost:8000) there:

```sh
ssh -L 8000:localhost:8000 you@your-server
```

**Away from home**, connect Tailscale or Cloudflare under **Settings → Connectors**. See [Connectors](CONNECTORS.md).
Don’t forward the port on your router.

## 4. Follow the guide

A short guide opens after you sign in. You can skip any page. The last button, **Watch a free film**, takes you to Home,
where a row of free films is waiting as long as you have none of your own. Choose one, then press **Play** on its card.
Static fetches the whole film first, so a small one such as *Big Buck Bunny* (59 MB) starts soonest.

[What each page of the guide does](FIRSTRUN.md) · [About the free films](FREE-FILMS.md)

## Play a film you already have

- **On the drive you chose during the installation:** nothing to do. Films anywhere on it show up in the library.
  Static can read them but never change them.
- **On this computer’s own disk:** copy the file into `volumes/downloads/` in the `clearstream` folder, then choose
  **Library → Scan library**.
- **In a folder somewhere else:** connect the folder by hand, as below.

Create `docker-compose.override.yml` beside `docker-compose.yml`:

```yaml
services:
  app:
    volumes:
      - /path/to/your/films:/media/films:ro
    environment:
      CLEARSTREAM_MEDIA_DIRS: /media/films
```

Check the path carefully: if it’s mistyped, Docker makes an empty folder there and says nothing. Run
`docker compose up -d`, then scan the library. `:ro` means Static can read the films but never change them.

If the folder is on another drive, that drive has to be connected before Static starts, also after a restart. A drive you
opened by clicking it in the file manager isn’t. In Ubuntu’s **Disks** app, select the drive, open the gear menu, choose
**Edit Mount Options**, turn off **User Session Defaults** and keep **Mount at system startup** on. Use the folder shown
there. Letting the installer [use the drive](#keep-films-on-another-drive) does all of this for you.

If you also keep films on another drive, two things differ. Write the drive’s folder as well, as in
`CLEARSTREAM_MEDIA_DIRS: /media-drives/NAME,/media/films`, with the name after `STATIC_DRIVE=` in `.env`. Then add
`:docker-compose.override.yml` to the end of the `COMPOSE_FILE` line in `.env`.

## Keep films on another drive

This works on Linux. The installer lists the drives you can use, with their names and free space.

- Static makes one folder on the drive, called `Static`, and saves its films there. It never formats a drive, and it
  can only read everything outside that folder.
- The drive connects by itself every time the computer starts. If it isn’t plugged in, the computer still starts, and
  Static shows the drive’s films again once it’s back.
- If your system already connects the drive, Static uses it where it is.
- If the drive was open on your desktop, it closes in the file manager. Its films stay.

| Format | What to know |
| --- | --- |
| ext4 | Best for a drive that stays with this computer. |
| NTFS (Windows) | Works. If it’s pulled out while something is being saved, it may not connect again until Windows has checked it. Installing `ntfs-3g` helps with a drive you unplug often. |
| exFAT | Works. It can’t store names with characters such as `:` or `?`, so a download with one in its name stops with an error. |

**A drive isn’t in the list?** Run `sh install.sh --list-drives`. It says why. Drives with a system on them, drives that
are locked and drives without a name or a format Static knows are left out. If two drives have the same name, or one is
a copy of the other, unplug one.

**To unplug the drive**, run this in the `clearstream` folder, with your drive’s name instead of `NAME`. Then wait a few
seconds before you pull it out, so nothing is lost:

```sh
docker compose stop
sudo umount /srv/static-real/NAME
```

If that folder doesn’t exist, your system connects the drive itself: eject it there. Plug it in again later, wait a few
seconds, and `docker compose start` starts Static.

**To choose a drive after the installation**, run `sh install.sh --offer-drives` in the `clearstream` folder, then open
[the guide again](FIRSTRUN.md#leave-and-come-back) at **Your library folders**. This works only while Static uses this
computer’s own disk and hasn’t saved a film yet. After that, Static can’t move its films to another drive yet.

## Downloads (optional, needs a VPN)

Skip this if you only play your own files and the free films. Downloads run through a VPN and don’t start without one.
Use them only for things you have the right to download.

1. Open **Settings → Connectors → VPN for downloads**, choose your provider, enter its details and press **Save**.
2. Copy what you saved into place and start the download programs:

   ```sh
   cp -p volumes/data/secrets/access/vpn-candidate/* volumes/data/secrets/access/vpn/
   echo COMPOSE_PROFILES=vpn >> .env
   docker compose up -d --force-recreate gluetun qbittorrent
   ```

   If `.env` already has a `COMPOSE_PROFILES` line, add `,vpn` to that line instead. If the copy is denied, put `sudo`
   in front of `cp`.
3. After about a minute, `docker compose ps` should show `clearstream-gluetun` and `clearstream-qbittorrent` as
   healthy. If not, `docker compose logs gluetun` says why.
4. Choose where films come from under **Settings → Connectors**.

[More about VPN providers](CONNECTORS.md#vpn-for-downloads)

## If something goes wrong

| What you see | What to do |
| --- | --- |
| The installer stops | It says why and what to do. Run it again afterwards; it goes on where it stopped. |
| The set-up link doesn’t work | It ends after one hour. Run `sh install.sh --setup-link` in the `clearstream` folder for a new one. |
| `permission denied` from Docker | Put `sudo` in front of the `docker` command, as in `sudo docker compose up -d`. |
| `clearstream-app` isn’t healthy | Run `docker compose logs app \| grep -v token`. The last lines usually say why. |
| `port is already allocated` | Another program uses port 8000 or 8001. To move Static off 8000, add `CLEARSTREAM_PORT=8010` to `.env`; off 8001, add `CLEARSTREAM_LAN_PORT=8011`. Then run `docker compose up -d`. |
| `bind source path does not exist` | The folder in `DOWNLOADS_ROOT` isn’t there. Create it or correct the path in `.env`. |
| `clearstream-gluetun` keeps restarting with `(78)` | No VPN is set up. Your films still play. |
| Another device can’t connect | Static answers only on its own computer until you open it to your home network in [step 3](#3-open-it). |
| The sign-in page asks for a user name | On the server’s own computer it’s `admin`, unless you changed it. |
| “The administrator can’t sign in with a password here” | Sign in with an ordinary account. Make one on the server’s computer under **Accounts**, as in [step 3](#3-open-it). |
| The library is empty | Check that the drive is plugged in, or that the files are in the folder you connected. Then choose **Library → Scan library**. |

Still stuck? [Ask a question](https://github.com/Vladimir-0001/clearstream/issues/new?template=question.yml). Leave
passwords, tokens and VPN keys out of it.

## Updating

From the `clearstream` folder:

```sh
git pull
docker compose up -d --build
```

Your account, library and settings stay. Anyone watching is interrupted for a moment while Static restarts.

Updating also turns on the [free films](FREE-FILMS.md). To keep them off, put `CLEARSTREAM_FREE_FILMS=false` in `.env`.

## Backing up

Everything Static knows is in `volumes/`, with your choices in `.env`. Stop Static with `docker compose stop`, copy
both somewhere private, then run `docker compose up -d`. They hold passwords and keys, so don’t put them in Git or a
shared folder.

## Uninstalling

In the `clearstream` folder:

```sh
sh install.sh --uninstall
```

This stops Static and disconnects its drive. Your account, your settings and every film stay where they are, and Docker
stays installed. To start Static again, run `sh install.sh`.

## Starting over

**This deletes your account, settings and watch history.** Films stay: leave `volumes/downloads/` alone, and nothing on
another drive is touched.

1. Run `sh install.sh --uninstall`.
2. Delete everything in `volumes/` except `volumes/downloads/`. Delete `.env` too if you want to choose a drive again.
3. Run `sh install.sh`.

## Mac, Windows and NAS

| System | What works today |
| --- | --- |
| **Linux with systemd**, such as Ubuntu or Debian | Everything in this guide. |
| **Mac** | Install [Docker Desktop](https://docs.docker.com/get-started/get-docker/) and open it once, then use the same command. There is no choice of drives: films go on the Mac’s own disk, or you [connect a folder by hand](#play-a-film-you-already-have). |
| **Windows** | Use the same command inside [WSL](https://learn.microsoft.com/windows/wsl/install). There is no choice of drives there either. |
| **NAS** | Use your NAS’s own Docker app with `docker-compose.yml`, or [install it by hand](#install-it-by-hand). Connect a shared folder with an override file, as [above](#play-a-film-you-already-have). |

We test the installer on Ubuntu. We haven’t tested it on a Mac or in WSL yet.

## Install it by hand

You need **Git**, **Docker Engine 28 or newer** with **Compose 2.24 or newer**, and ports 8000 and 8001 free. Ubuntu’s
`docker.io` package alone doesn’t include Compose. If Docker answers “permission denied”, put `sudo` in front of the
commands, or follow [Docker’s steps for running without it](https://docs.docker.com/engine/install/linux-postinstall/).

1. Get Static:

   ```sh
   git clone https://github.com/Vladimir-0001/clearstream.git
   cd clearstream
   ```

2. **On Linux**, run `id -u` and `id -g` as the non-root user who will own the files. If either isn’t 1000, create a
   file called `.env` in this folder with your own numbers. If a `.env` already exists, add the two lines to it.

   ```
   PUID=1001
   PGID=1001
   ```

3. Start it:

   ```sh
   docker compose up -d --build
   docker compose ps
   ```

   Run `docker compose ps` again until `clearstream-app` says **healthy**. You can ignore `clearstream-gluetun` and its
   `Restarting (78)`: it’s the VPN helper, and it waits until you set up a VPN.

4. Open [localhost:8000](http://localhost:8000). Static asks for a one-time token, so nobody else can claim your server
   first. As the owner of the files, open `volumes/config/clearstream/bootstrap-token` in a private local editor and
   paste the token into the page. Keep the token and the first-start logs to yourself. The token stops working once the
   account exists.
