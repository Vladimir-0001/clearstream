# For AI agents

Someone may have asked you to install Static for them. This page has the steps. The full guide is
[docs/SETUP.md](docs/SETUP.md).

## Install

Without a terminal, the installer never asks a question. It shows its plan and stops, unless you add `--yes`.

1. Look first. This changes nothing:

   ```sh
   sh -c "$(curl -fsSL https://raw.githubusercontent.com/Vladimir-0001/clearstream/main/install.sh)" install --dry-run
   sh -c "$(curl -fsSL https://raw.githubusercontent.com/Vladimir-0001/clearstream/main/install.sh)" install --list-drives
   ```

2. Show the person the plan and ask them two things: which drive films should go on, and whether other devices on their
   home network should be able to open Static. That connection isn’t encrypted.

3. Install with their answers. Leave out `--home-network` if they said no. `--drive none` is the computer’s own disk.

   ```sh
   sh -c "$(curl -fsSL https://raw.githubusercontent.com/Vladimir-0001/clearstream/main/install.sh)" install --yes --drive "Films" --home-network
   ```

   The first start takes a few minutes. The installer returns once Static answers.

4. The person creates their own account. Ask them to run this in their own terminal, in the `clearstream` folder, and to
   open the link it shows:

   ```sh
   sh install.sh --setup-link
   ```

   The link works once and for one hour. Whoever opens it owns the server, so it is only shown in a terminal and you
   can’t read it. If they want no browser step, they can put a password in a file that only they can read. Then add
   `--account-password-file FILE` to the installation. Don’t choose, read or repeat the password.

| Exit code | Meaning |
| --- | --- |
| 0 | Done. |
| 1 | It stopped. The last lines say why and what to do. Running it again is safe. |
| 2 | Nothing was changed: `--yes` is missing, or an option is wrong. |

Run it as the person’s normal user, never with `sudo`. It uses `sudo` itself for Docker and for a drive. If that needs a
password, ask the person to run the command.

## Check it

```sh
cd ~/clearstream
docker compose ps
curl -fsS http://localhost:8000/healthz
```

`clearstream-app` should be **healthy**. `clearstream-gluetun` with `Restarting (78)` is normal without a VPN. If port
8000 was taken, the installer says which one it used. If Docker answers “permission denied”, use `sudo docker`.

## Leave these alone

- **Never format a drive, change who owns its files, or move films** to make the installation work. If the installer
  refuses a drive, tell the person why.
- **Don’t open Static to the internet.** Don’t set `CLEARSTREAM_BIND=0.0.0.0` on a rented server or forward its port.
  [Connectors](docs/CONNECTORS.md) has the safe ways.
- **Don’t print secrets.** That includes `.env`, everything in `volumes/config/`, set-up links, and the output of
  `docker compose logs` or `docker compose config`.
- **Don’t set up a VPN or downloads** unless the person asks. Static plays free films and their own files without them.
- **Don’t delete `volumes/`.** It holds the account, the settings and, by default, the films.

`sh install.sh --uninstall` stops Static and disconnects its drive. It keeps the account, the settings and every film.

## If you change the code

The server is Python in `app/`, its web pages are in `app/static/`, and the device apps are in `apps/` and `mobile/`.
Add a test that fails without your change. Please don’t open a pull request the person hasn’t read.
