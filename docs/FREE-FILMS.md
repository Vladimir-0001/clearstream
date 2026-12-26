# Free films

A new install has a shelf of films you can watch at once. They are in the public domain or carry an open licence, and they
need no VPN, torrent or account anywhere else.

Open **Home**, pick one and press **Play**. Static fetches the whole film from the
[Internet Archive](https://archive.org) over HTTPS, checks that the file is complete and correct, then plays it. The
time that takes depends on your connection. A film you’ve fetched starts right away next time.

| Film | Size | Licence |
| --- | --- | --- |
| Big Buck Bunny | 59 MB | CC BY 3.0 |
| Elephants Dream | 64 MB | CC BY |
| Sintel | 73 MB | CC BY 3.0 |
| Detour | 280 MB | Public domain |
| The General | 288 MB | Public domain |
| Carnival of Souls | 344 MB | Public domain |
| His Girl Friday | 382 MB | Public domain |
| Sita Sings the Blues | 484 MB | CC0 |
| Night of the Living Dead | 568 MB | Public domain |

Public domain rules differ between countries.

## Turn them off

Add this line to `.env`, then run `docker compose up -d`:

```
CLEARSTREAM_FREE_FILMS=false
```

Films you’ve already fetched are in `volumes/data/free-films`. Delete that folder if you want the space back.
