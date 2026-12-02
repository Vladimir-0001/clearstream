# Contributing

Open a branch and a pull request against `main`. Describe the problem, what changes for the person using
Clearstream, the checks you ran and any limits that remain.

- **Tests.** Run the Python suite (`python -m pytest -q -n auto tests`) and the TV app's node tests
  (`apps/tv-web`: `node --test tests/*.test.js`). Media tests generate their own fixtures: never attach real films,
  databases or provider credentials.
- **Security.** Changes to sign-in, sessions, origins, proxy trust, file paths or account isolation need tests for
  those boundaries.
- **Dependencies.** New dependencies need an exact version, a hash in the lock file, their license notice and a
  reason.
- **Optional services stay optional.** Metadata, subtitle providers, indexers and the torrent stack are opt-in; a
  disabled service must never be contacted.
- **Before publishing anything,** run `python3 scripts/release-scan.py .` and keep its result at zero findings.
  Keep your own machine names, addresses and account names in a private denylist file passed with `--denylist`,
  outside the repository.

Contributions are licensed under the repository's MIT terms. Identify any third-party code or assets and include
their required notices.
