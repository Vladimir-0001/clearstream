#!/usr/bin/env python3
"""Run a person on the site: ``persona.py run PERSONA --url URL --auth DIR`` (docs/PERSONA-KIT.md).

    persona.py list                                           the personas, their recipes and the sessions
    persona.py run owner --url https://nas.example.ts.net:21339 --auth DIR [--role member]
    persona.py run parent --url http://127.0.0.1:PORT --auth DIR --only watch,pause_leave --scale 0.1
    persona.py session watch --persona owner --url URL --auth DIR --minutes 3        one session on its own

DIR holds ROLE.state.json: ``scripts/beta/login.py beta-user1 DIR --as member`` writes it for beta, ``sandbox.sh login
NAME member`` for a sandbox. The URL is checked (beta or a sandbox, never production) before a browser starts, and the
run takes a host browser slot at nice 19 (one browser per team). Output goes to ``--out`` (default under
``~/.local/state/clearstream/persona/``, never Git): ``steps.jsonl``, ``findings.jsonl``, ``console.jsonl``,
``http.jsonl``, ``video.jsonl``, screenshots, ``video.webm``, ``summary.json``. Exit code 0 when no P1 was found,
1 when there was one, 2 for a refused run.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "sandbox"))

import personas  # noqa: E402

STATE_ROOT = Path.home() / ".local/state/clearstream/persona"


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name in ("run", "session"):
        sp = sub.add_parser(name)
        sp.add_argument("what", help="a persona name (run) or a session name (session)")
        sp.add_argument("--url", required=True)
        sp.add_argument("--auth", type=Path, help="folder holding ROLE.state.json (or use --login)")
        sp.add_argument("--login", default="", help="beta-userN: sign in fresh for this run (beta only)")
        sp.add_argument("--role", default="member")
        sp.add_argument("--account", default="", help="the account behind the state file (allow-rule check)")
        sp.add_argument("--out", type=Path)
        sp.add_argument("--scale", type=float, default=1.0, help="shorten every wait (0.1 for a smoke run)")
        sp.add_argument("--seed", type=int)
        sp.add_argument("--only", default="", help="run: comma list of sessions to keep")
        sp.add_argument("--persona", default="owner", help="session: whose habits")
        sp.add_argument("--allow-download", action="store_true",
                        help="press Get & play and downloads: beta with its public-domain downloader"
                        " (docs/BETA-DOWNLOADS.md, the user team's default) or a sandbox with a fake source")
        sp.add_argument("--no-slot", action="store_true", help="skip the host browser slot (tests only)")
        sp.add_argument("--minutes", type=float)
        sp.add_argument("--away-s", type=float)
        sp.add_argument("--seconds", type=float)
        sp.add_argument("--query")
    return ap.parse_args(argv)


def plan(a: argparse.Namespace) -> tuple[personas.Persona, list[tuple[str, dict]]]:
    """The persona and the sessions this invocation runs, after every refusal."""
    if a.cmd == "run":
        if a.what not in personas.PERSONAS:
            raise ValueError(f"no persona {a.what!r}; choose from {', '.join(personas.PERSONAS)}")
        only = [s for s in a.only.split(",") if s]
        steps = personas.recipe_for(a.what, only or None)
        if only and not steps:
            raise ValueError(f"--only {a.only!r} names no session of {a.what}'s recipe")
        return personas.PERSONAS[a.what], steps
    from sessions import SESSIONS
    if a.what not in SESSIONS:
        raise ValueError(f"no session {a.what!r}; choose from {', '.join(SESSIONS)}")
    if a.persona not in personas.PERSONAS:
        raise ValueError(f"no persona {a.persona!r}")
    fn = SESSIONS[a.what].__code__
    wanted = fn.co_varnames[1:fn.co_argcount]
    opts = {k: v for k, v in (("minutes", a.minutes), ("away_s", a.away_s), ("seconds", a.seconds), ("query", a.query))
            if v is not None and k in wanted}
    return personas.PERSONAS[a.persona], [(a.what, opts)]


async def run(a: argparse.Namespace) -> int:
    from person import Person
    from sessions import SESSIONS
    base = personas.check_target(a.url)
    kind = personas.target_kind(base)
    if a.account or a.login:
        personas.check_account(a.login or a.account, kind)  # the claim; the session below says who really is signed in
    persona, steps = plan(a)
    out = a.out or STATE_ROOT / f"{time.strftime('%Y%m%d-%H%M%S')}-{persona.name}"
    auth = a.auth
    if a.login:
        auth = out / "auth"
        auth.mkdir(parents=True, exist_ok=True)
        auth.chmod(0o700)
        cmd = [sys.executable, str(HERE.parent / "beta/login.py"), a.login, str(auth), "--as", "member", "--url", base]
        done = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, check=False)
        if done.returncode:
            print(f"persona: sign-in as {a.login} failed: {(done.stderr or done.stdout)[-200:]}")
            return 2
        a.role = "member"
    if auth is None:
        print("persona: give --auth DIR or --login beta-userN")
        return 2
    state = auth / f"{a.role}.state.json"
    if not state.exists():
        print(f"persona: not signed in: {state} is missing (beta/login.py ACCOUNT {auth} --as member, or --login)")
        return 2
    if not a.no_slot:
        import hostslots
        hostslots.browser_slot(f"persona {persona.name}")
    p = Person(persona, out, base, a.scale, a.seed, a.allow_download)
    await p.start(state)
    who = await p.whoami()
    try:
        personas.check_account(who or "", kind)  # the state file's own account, from the server: the check that counts
    except ValueError as exc:
        await p.close()
        print(f"persona: refused: signed in as {who!r}: {exc}")
        return 2
    print(f"persona {persona.name} on {base}: {', '.join(s for s, _ in steps)} -> {out}")
    try:
        for name, opts in steps:
            p.current_session = name
            p.mark(f"=== {name} {opts}")
            try:
                if name == "getplay_wait" and a.query:
                    opts = {**opts, "query": a.query}
                await SESSIONS[name](p, **opts)
            except Exception as exc:  # noqa: BLE001 - a session that breaks is a finding about the run, then the next
                p.finding("note", f"session {name} stopped: {type(exc).__name__}: {str(exc)[:200]}")
                with contextlib.suppress(Exception):
                    await p.shot(f"{name}-stopped")
    finally:
        summary = await p.finish()
    for f in summary["findings"]:
        print(f"  [{f['severity']}] {f['session']}: {f['text']}")
    print(f"counts {summary['counts']}  ({summary['seconds']} s)  summary: {out}/summary.json")
    return 1 if summary["counts"]["P1"] else 0


def main(argv: list[str] | None = None) -> int:
    a = parse(argv)
    if a.cmd == "list":
        from sessions import SESSIONS
        for n, p in personas.PERSONAS.items():
            print(f"{n}: {p.story}\n    {p.profile}, network {p.network}")
            for s, o in personas.RECIPES[n]:
                print(f"    - {s} {json.dumps(o)}")
        print("sessions:", ", ".join(SESSIONS))
        return 0
    try:
        return asyncio.run(run(a))
    except ValueError as exc:
        print(f"persona: refused: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
