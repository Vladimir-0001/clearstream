# Governance

How Clearstream is run, who decides what, and what we will and won't build. It's short on purpose. How to send a
change is in [CONTRIBUTING.md](CONTRIBUTING.md).

## What Clearstream is (the scope)

Clearstream is a self-hosted streaming app for a household: films and shows from your own library, on your own
hardware, watched on phones, laptops, TVs and in a browser by people who aren't technical and shouldn't have to be.

The principles below are the whole scope. They decide trade-offs, in this order:

1. **It never breaks what the household is doing.** Their watching comes first, ahead of every update and background
   job. Security is constant and quiet.
2. **Seconds, not minutes.** Anything that waits says honestly what it is waiting for.
3. **It never lies.** True words or no words. No status that claims something that isn't happening.
4. **It picks up where you left off, anywhere**, on any screen.
5. **Quiet and polished.** Nothing crowded, nothing jittery, no scary warnings people can't act on.
6. **Every screen is first-class**: phone, desktop, TV and browser all feel made for that screen.

And these are fixed, because they are what makes it Clearstream:

- **It runs on your own hardware.** No accounts with us, no hosted service, no tracking.
- **Family-first and kid-safe.** Adult results are hidden by default, and one member can never learn what another
  searched, watched or downloaded.
- **Works for non-technical people.** Indexers, trackers and codecs stay behind the scenes.
- **Calm and honest when slow**, including on a bad connection.

## What we won't do

A short list, so nobody has to guess. Each of these is a "no", however good the idea is on its own:

- A hosted or multi-tenant version, or accounts or sign-in that go through us. We aren't a SaaS and don't provide
  accounts. Nothing here is for payment either: no paid tier, donations, sponsorship, paid support or bounties.
- Telemetry, analytics, ads or anything that sends what someone watches or searches off their server. Metadata,
  subtitle and index services stay opt-in, and a service that is switched off is never contacted.
- Features that let one household member see another's activity, or that make adult content show up by default.
- Making it a media server to tinker with. Indexers, trackers and codecs stay behind the scenes, and the project ships
  no indexer lists: sources are the owner's own.
- Looking like, or imitating, another service's brand.
- Turning it into a public service for strangers. It lives behind its owner's own network.

## Out of scope: a polite no, and "fork it"

If you want something that falls outside the scope above, the answer is a polite no, and an invitation: **fork it and
maintain your own.** The licence is there for exactly that, and a fork that fits your household better is a good
outcome, not a failure.

**Popularity widens priority inside the scope, never the scope itself.** Votes, reactions and loud threads help us
choose between things we would build anyway. They don't turn a "no" into a "yes". This keeps the project small
enough to stay coherent, secure and maintainable by the people who run it.

A reply we are happy to send:

> Thanks for the idea. Clearstream is deliberately narrow (see GOVERNANCE.md), and this one is outside that, so we
> won't build or merge it. You're very welcome to fork it and maintain your own. Closing this one as out of scope.

## Who decides

- **The owner** sets the scope and **is the only person who changes the principles above.** That
  isn't up for a vote or a pull request. The owner also holds admin rights, releases and the keys, and can overrule
  any decision here.
- **Maintainers** decide everything inside the scope: what to build next, how, and whether a change is merged.
- **When they disagree,** the principles above, in order, decide. If that doesn't settle it, the owner does.
- Decisions that matter are written down where everyone can see them (the issue or pull request), with the reason.
  We prefer the choice that is easiest to undo.

## Maintainer ladder

You move up by doing good work, not by asking. Nobody on the ladder gets admin.

1. **Contributor:** anyone who opens an issue or a pull request.
2. **Triager:** can label, ask for a reproduction, close duplicates, and close out-of-scope asks with the reply
   above. Cannot merge.
3. **Area maintainer:** merge rights in one named area (for example the TV app, or docs), after an independent review
   and green checks. Areas that always get a security review ([CONTRIBUTING.md](CONTRIBUTING.md)) still need it.
4. **Owner:** everything above, plus scope, admin, releases and security reports.

Rights are per area, can be taken back, and lapse quietly if someone goes away. Admin, releases and secrets never
move down the ladder.

## Maintained with AI agents

This project is maintained largely by AI coding agents, supervised by the owner. We say so plainly, and it shapes how
reviews work:

- **Independent review.** The agent that wrote a change doesn't approve it. A separate reviewer, with no stake in the
  change and none of its author's assumptions, reads the diff. Risky areas get a deeper review.
- **CI must pass.** Tests, the source-boundary scan and a seeded fuzzer ([docs/FUZZING.md](docs/FUZZING.md)) run on
  every pull request. A deeper, coverage-guided fuzz run happens on the maintainers' own machine every night.
- **The merge result is tested.** Before a change ships we test it merged into the current code, not only on its own
  branch, because two good changes can break each other.
- **Outside pull requests are never auto-merged.** A maintainer reads every one, treats it as untrusted, and merges
  by hand. CI on outside pull requests runs without secrets and with a read-only token.
- **A person is accountable.** Agents don't change the scope, don't hold admin, and can be overruled by the owner.

We'd rather tell you this than have you find out. If it makes you less comfortable running Clearstream on your own
network, that's a fair reason to read the code first, and it's all there.

## How this repository is published

This repository is published from the maintainers' own working repository, one release at a time, with private
details removed first. An outside pull request that is accepted is applied there by a maintainer and arrives here
with the next release. You are credited with a `Co-authored-by` line on the release commit and named in the release
notes. Edits made only on GitHub get overwritten by that sync, which is why we apply them there.

## Not a SaaS

There is no Clearstream service. We don't run servers for you, hold your data, issue accounts, sell anything, or
take money. You run it, you own it, and you can read all of it.

Be kind, and assume good faith. We close threads that aren't.
