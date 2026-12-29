# Contributing

Thanks for helping. Read [GOVERNANCE.md](GOVERNANCE.md) first: it says what Clearstream is, what it won't do, and how
decisions are made. An idea outside that scope gets a polite no and an invitation to fork it, so it's worth checking
before you spend a weekend on it.

## Before you start

- **A small fix** (a typo, a clear bug with a clear fix): open the pull request.
- **Anything bigger, or any new feature:** open an issue first and wait for a maintainer to say it fits. We would
  rather say no to an idea than to your finished work.
- **A vulnerability:** don't open an issue or pull request. Report it privately, as [SECURITY.md](SECURITY.md) says.

## Pull requests

- **Small, and one thing.** If the description needs "and", split it. Small changes get reviewed carefully and merged
  quickly; big ones get neither.
- **Tests that fail first.** Add a test that fails on the current code for the reason you are fixing, then make it
  pass, and say so in the description. A test that guards against over-reaching may pass before the change; call it a
  guard. Fakes in tests take the real function's full signature.
- **Say what changes for the person using it,** in plain words: the problem, the change, the checks you ran and any
  limits that remain.
- **Findings go in the pull request.** Measurements, causes and decisions belong in its text. Change a guide in
  `docs/` only when an instruction or a fact in it becomes wrong.
- **Dependencies.** A new one needs an exact version, a hash in the lock file, its licence notice and a reason.
- **Optional services stay optional.** Metadata, subtitle providers, indexers and the torrent stack are opt-in. A
  disabled service must never be contacted.
- **Keep it quiet and true.** New words on screen are short, plain and honest ([GOVERNANCE.md](GOVERNANCE.md), the
  principles). Don't add a status that claims something that isn't happening.
- **Run the source-boundary check** before you push: `python3 scripts/release-scan.py .` must report no findings.
  Keep your own machine names, addresses and account names out of the repository.

Contributions are licensed under the repository's MIT terms. Name any third-party code or assets you bring in, and
include their required notices.

## Every outside pull request is untrusted

We treat each one as untrusted input, and we ask you to expect that:

- A maintainer reads the whole diff, including lock files, scripts, build and CI files, docs and binary files.
  Nothing is auto-merged.
- CI on outside pull requests runs without secrets and with a read-only token. Don't count on secrets being there.
- We close pull requests that add binaries, minified or obfuscated code, install-time scripts, new outbound network
  calls we didn't discuss, or changes unrelated to the one thing the description names.
- Never include real films, databases, tokens, VPN keys or provider credentials. Tests make their own media.

## Areas that always get a security review

A change in any of these needs a second, security-minded reviewer who isn't the author, even from a maintainer, even
if it is small:

- **Sign-in and sessions:** accounts, cookies, device sign-in codes, step-up checks, rate limits and lockouts.
- **Member privacy:** anything that could let one account learn what another searched, watched, opened or
  downloaded, through content, timing or work done. New shared state needs a test with two members that counts the
  work done.
- **The host helper:** `deployment/host-helper/`, the small program that does privileged work on the host.
- **Networking and fetchers:** anything that makes an outbound request or reads a remote address, file or feed:
  indexers, metadata, artwork, subtitles, torrent and VPN code, proxy trust, origins and file paths.
- **Updates:** the safe-update path and everything under `deployment/` that changes what is running.
- **The build and CI:** `Dockerfile`, compose files, workflows, scripts and dependencies.

## Run the tests

[docs/SETUP.md](docs/SETUP.md) covers running the app. The checks, in short:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q -n auto tests          # the Python suite
.venv/bin/ruff check app tests
node --check app/static/app.js
(cd apps/tv-web && node --test tests/*.test.js)      # the TV app
node --test apps/desktop/test/*.test.js              # the desktop app
```

The tests use temporary volumes and mocked services, and never download a real torrent.

## Issues

Say what happened, what you expected, and what you did to get there. Give the commit or release, your operating
system, how you run Clearstream, and, if you can, the one sentence the screen showed. Use generated media or a public
domain file, and leave out anything private: tokens, addresses, account names, titles from your own library. One
problem per issue. If it's an idea, say who it's for and why it fits the principles in
[GOVERNANCE.md](GOVERNANCE.md).

## After you send it

A maintainer replies, usually with questions or a request to split the change. An accepted pull request is applied to
the maintainers' working repository and reaches this one with the next release ([GOVERNANCE.md](GOVERNANCE.md), "How
this repository is published"). You are credited with a `Co-authored-by` line on the release commit and named in
the release notes.
