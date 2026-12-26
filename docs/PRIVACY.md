# Privacy

Static runs on your own computer. There is no account with us, no hosted service, no analytics and no ads. We don’t
receive what you watch, search for or own.

## What your server keeps

| What | Where |
| --- | --- |
| Accounts, lists, watch progress and settings | The database in `volumes/data/` |
| Passwords | In that database, as scrypt hashes. The password itself is never stored. |
| VPN, Tailscale and Cloudflare keys | `volumes/data/secrets/`, readable only by the account that runs Static |
| The app’s log | `volumes/data/logs/app.log`, kept for 7 days |
| Your films | The folders you chose |

Each person has their own list, progress and recommendations. People don’t see each other’s. Whoever runs the server
can read its files, so use a server run by someone you trust.

The log file holds times, network addresses and which part of the app was used. It leaves out film titles, file names
and people’s names. Set `CLEARSTREAM_LOG_TO_FILE=false` in `.env` to stop writing it. Docker keeps its own copy, which
is more detailed. If you [installed Static by hand](SETUP.md#install-it-by-hand), it also holds the first set-up
token. Don’t share the output of `docker compose logs`.

## What your server contacts

Static looks things up on the internet so it can show posters and descriptions. Each service sees your server’s network
address and what was asked for, such as a film’s ID or a search.

| Service | Used for | When |
| --- | --- | --- |
| Cinemeta and Metahub (Stremio) | The film and show catalogue, posters | Built in |
| Internet Archive | The free films, and public-domain films as a source | While those are on |
| YouTube | Trailers, loaded by your browser | When a trailer plays |
| TMDB, Fanart.tv, MediUX | More details and artwork | Only with a key |
| OpenSubtitles | Finding subtitles | Only with a key |
| Linux distribution sites | Finding Linux downloads | While that source is on |
| Your own indexers | Searching for a title | Only if you add one |
| Your VPN provider | Downloads | Only if you set one up |
| Tailscale or Cloudflare | Watching away from home | Only if you connect one |

Other people in a torrent can see the VPN’s address, not your home address. Artwork, catalogue and free-film requests
don’t use the VPN.

## When you report a problem

**Report a problem** opens a GitHub issue in your browser with the details filled in. Nothing is sent until you post it,
and you can edit it first. GitHub issues are public.

## Remove your data

- **One fetched free film:** delete it from `volumes/data/free-films`.
- **Everything:** see [Starting over](SETUP.md#starting-over).
