# Security

Please don't post vulnerabilities, credentials, session or bootstrap tokens, databases or private media in public
issues. Use GitHub's **Security → Report a vulnerability** to report privately.

Include the commit you tested, your operating system and minimal steps to reproduce with generated media and test
accounts.

Running it safely:

- The web UI binds to `127.0.0.1` by default. Reach it through your own HTTPS reverse proxy or tunnel.
- Only the torrent engines use the VPN ([docs/VPN-TUNNEL.md](docs/VPN-TUNNEL.md)); check your exit address after
  setup.
- Keep `.env`, the VPN key files and your config/data backups private: they work like passwords.
- Revoke lost devices from Settings.
