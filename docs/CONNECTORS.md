# Watch away from home, and set up a VPN

Everything here is optional. Static plays your own films at home without any of it.

- [Watch away from home](#watch-away-from-home): reach Static through Tailscale or Cloudflare.
- [VPN for downloads](#vpn-for-downloads): downloads stay off until you add one.
- [Keys for extras](#keys-for-extras): better artwork, subtitles.

You manage all of this in **Settings → Connectors**, signed in as the administrator. Commands on this page run in the
`clearstream` folder you cloned.

If a card says that Static can’t see something from here, the connection may still be working. The commands below work
either way.

## Watch away from home

Don’t forward Static’s port on your router. Use one of these instead. Both encrypt the connection and neither needs an
open port at home.

| | Tailscale | Cloudflare Tunnel |
| --- | --- | --- |
| Best for | You and people you invite | A normal web address of your own |
| Each device needs | The Tailscale app | Only a browser |
| You need | A Tailscale account | A Cloudflare account and a domain on it |
| Who can reach the sign-in page | Only your own Tailscale network | Anyone with the address |

If you’re not sure, choose Tailscale.

### Tailscale

1. Make an auth key at [login.tailscale.com/admin/settings/keys](https://login.tailscale.com/admin/settings/keys).
2. In **Settings → Connectors**, paste it into the Tailscale card and press **Save**. Keep
   **Your tailnet only**.
3. Press **Connect**. If there is no Connect button, run:

   ```sh
   docker compose --profile tailscale up -d --force-recreate tailscale
   ```

4. Install Tailscale on your phone or laptop, sign in to the same network, and open
   `https://clearstream.<your-tailnet>.ts.net`.

**Anyone with the link** puts the sign-in page on the public internet. Choose it only if you mean to.

To turn it off: `docker compose --profile tailscale rm -sf tailscale`

### Cloudflare Tunnel

1. In the [Cloudflare dashboard](https://one.dash.cloudflare.com/), open **Networks → Tunnels** and create a tunnel of
   the type **cloudflared**. Copy its token.
2. Add a public hostname to the tunnel. Set its service to `http://app:8000`.
3. In **Settings → Connectors**, paste the token into the Cloudflare card and press **Save**, then **Connect**. If there
   is no Connect button, run:

   ```sh
   docker compose --profile cloudflare up -d --force-recreate cloudflared
   ```

4. Open your hostname in a browser and sign in.

Anyone can reach the sign-in page at that address, so use a long password that you don’t use anywhere else.

To turn it off: `docker compose --profile cloudflare rm -sf cloudflared`

### Keep it on after an update

If you started either one with a command, add its name to `.env` in the `clearstream` folder, or the next
`docker compose up -d` leaves it out:

```sh
COMPOSE_PROFILES=tailscale
```

Separate several names with commas, for example `COMPOSE_PROFILES=tailscale,vpn`.

## VPN for downloads

Downloads go only through a VPN. Without one they stay off, and `docker compose ps` may show `clearstream-gluetun` as
`Restarting`. That is expected and doesn’t affect your library or the free films.

Download only what you have the right to download.

**What to get from your VPN provider**

| Type | What you need |
| --- | --- |
| WireGuard | A private key and usually an address. Some providers also give a preshared key. |
| OpenVPN | The username and password for *manual setup*, often called service credentials. These usually differ from your account’s sign-in. |

Make a new key for this server. Two devices using one WireGuard key disconnect each other.

**Set it up**

1. In **Settings → Connectors**, open the VPN card and choose your provider. If it isn’t listed, choose
   **Another provider** and upload its WireGuard `.conf` file.
2. Fill in the fields and press **Save**. Nothing changes yet.
3. If the card offers **Test connection** and **Switch**, press them in that order. Films keep playing.
4. If it doesn’t, put the saved set-up in place and restart the VPN and the download app yourself:

   ```sh
   cp -p volumes/data/secrets/access/vpn-candidate/* volumes/data/secrets/access/vpn/
   docker compose up -d --force-recreate gluetun qbittorrent
   ```

   Then add `vpn` to `COMPOSE_PROFILES` in `.env`, as [shown above](#keep-it-on-after-an-update).

The card then says **Connected**. If it doesn’t, `docker compose logs gluetun` gives the VPN’s own reason. That log can
contain your server’s address, so read it before you share it.

**Port forwarding** lets more people connect to you, which can make downloads faster. It is optional. Static turns it on
by itself for the providers it knows how to ask.

## Keys for extras

Static works without any keys. **Settings → Connectors** shows what each one adds, such as more artwork or subtitles,
and where to get it.

## Where your keys are kept

In `volumes/data/secrets/access/`, readable only by the account that runs Static. Never share that folder, and leave it
out of anything you post.
