// Play on one episode of a season pack someone downloads whole plays that episode's file, not the one being
// fetched (docs/DOWNLOADS.md "Season packs"). Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const lookups = source.slice(source.indexOf('function localFor('), source.indexOf('// "Resume" / "Stopped at"'));
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));

const HASH = 'a'.repeat(40);
const plain = v => JSON.parse(JSON.stringify(v)); // values from the vm context, compared here
const media = id => ({ id, size: 3000, browser_playable: true });
// Season 2 downloading whole: episode 1 done, 2 being fetched (the row's stream), 3 not yet, no episode 4.
const pack = (third = { ready: false }) => ({
  hash: HASH, phase: 'downloading', progress: 0.4, season: 2, seasons: [2], episodes: [],
  stream: {
    ready: true, media: media(2), fraction: 0.5,
    episodes: [
      { season: 2, episode: 1, ready: true, media: media(1), fraction: 1 },
      { season: 2, episode: 2, ready: true, media: media(2), fraction: 0.5 },
      { season: 2, episode: 3, ...third },
    ],
  },
});

function lookup() {
  const context = vm.createContext({ state: {} });
  vm.runInContext(lookups + block.slice(0, block.indexOf('// One press from any title')), context);
  return context;
}

test('a whole pack row stands for the asked episode with that episode’s stream', () => {
  const { downloadFor } = lookup();
  const avail = { local: [], downloads: [pack()] };
  const first = downloadFor(avail, { season: 2, episode: 1 });
  assert.equal(first.stream.media.id, 1); // finished: plays from disk, not the file being fetched
  assert.deepEqual(plain([first.season, first.seasons, first.episodes, first.hash]), [2, [2], [1], HASH]);
  assert.equal(downloadFor(avail, { season: 2, episode: 2 }).stream.media.id, 2);
  const third = downloadFor(avail, { season: 2, episode: 3 });
  assert.equal(third.stream, null); // downloading, but nothing of it to play yet
  assert.deepEqual(plain(third.episodes), [3]);
  assert.equal(downloadFor(avail, { season: 2, episode: 4 }), null); // not in this pack: not downloading
  assert.equal(downloadFor(avail, { season: 3, episode: 1 }), null);
  assert.equal(avail.downloads[0].episodes.length, 0, 'the answer itself is left as it was');
});

test('an unmapped pack keeps its wait, while explicit episodes and films keep their streams', () => {
  const { downloadFor } = lookup();
  const old = { ...pack(), stream: { ready: true, media: media(2) } };
  const waiting = downloadFor({ local: [], downloads: [old] }, { season: 2, episode: 4 });
  assert.deepEqual(plain(waiting), { ...old, stream: null, packWait: 'episode unknown' });
  assert.equal(old.stream.media.id, 2);
  const single = { hash: 'b'.repeat(40), phase: 'downloading', season: 2, seasons: [2], episodes: [3],
    stream: { ready: true, media: media(3) } };
  assert.equal(downloadFor({ local: [], downloads: [single] }, { season: 2, episode: 3 }), single);
  assert.equal(downloadFor({ local: [], downloads: [single] }, { season: 2, episode: 1 }), null);
  const film = { hash: 'c'.repeat(40), phase: 'downloading', season: null, seasons: [], episodes: [], stream: null };
  assert.equal(downloadFor({ local: [], downloads: [film] }, null), film);
  // A pack without the episode no longer hides another download that has it.
  const other = { ...single, hash: 'd'.repeat(40), episodes: [4] };
  assert.equal(downloadFor({ local: [], downloads: [pack(), other] }, { season: 2, episode: 4 }), other);
});

function player(availability, joined = false, release = {}) {
  const played = [], calls = [], next = [];
  let clock = 0;
  const later = clockLimit();
  const node = (tag = 'div', props = {}, ...children) => ({ tag, props, children, isConnected: true, textContent: '', classList: { add() {}, remove() {} }, replaceChildren(...c) { this.children = c; } });
  const dialog = { open: false, isConnected: true, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#title-dialog': { open: true, isConnected: true }, '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const title = { kind: 'series', id: 'tt1', title: 'Show', episodes: [{ season: 2, episode: 3, title: 'Three' }] };
  const sheet = { key: 'series/tt1', title, avail: availability(0, calls), tracked: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null };
  let polls = 0;
  const context = vm.createContext({
    state, URLSearchParams, AbortController, navigator: {}, toast() {}, console: { warn() {} }, fmtSpeed: n => n + ' B/s',
    presentPlayer: d => d.showModal(),
    document: { hidden: false, body: { append() {} } },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms; later(fn, clock); return 0; },
    localStorage: { getItem: () => '1', setItem() {} },
    responses: new Map(), releaseUrl: () => '/x?', epShort: (s, e) => `S${s} · E${e}`,
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {},
    openPlayer: (item, opener, series) => { played.push(item.id); next.push(series.episode); },
    refreshAvailability: async s => { s.avail = availability(++polls, calls); },
    api: async (path, opts = {}) => {
      calls.push(`${opts.method ?? 'GET'} ${path}`);
      if (path.startsWith('/x?')) return { complete: true, sources: 1, choices: [
        { release: { title: 'Synthetic pack', torrent_url: 'fixture', availability: { level: 'good' }, ...release } },
      ] };
      if (path === '/api/torrents/from-result') return { info_hash: HASH, joined };
      return null;
    },
  });
  vm.runInContext(lookups + block, context);
  return { context, nodes, sheet, played, next, calls, polls: () => polls, elapsed: () => clock, slot: nodes['#player-slot'] };
}

test('Play keeps polling the same unmapped pack until the exact S2 E4 opening arrives', async () => {
  const unknown = { ...pack(), stream: { ready: true, media: media(2) } };
  const exact = { ...unknown, stream: { ...unknown.stream, episodes: [
    { season: 2, episode: 2, ready: true, media: media(2) },
    { season: 2, episode: 4, ready: true, media: media(4) },
  ] } };
  const t = player(n => ({ local: [], downloads: [n < 3 ? unknown : exact] }));
  await t.context.pressPlay(t.sheet, { season: 2, episode: 4 }, null);
  assert.deepEqual(t.played, [4]);
  assert.equal(t.polls(), 3);
  assert.deepEqual([...t.sheet.tracked], [HASH]);
  assert.deepEqual(t.calls, []);
});

// Texts pass (batch 6): the give-up caption is one short line and the reason sits behind "Details": the words a person
// reads with Details open (the "Details" label itself left out), and the caption alone.
const words = (n) => (typeof n === 'string' ? n : !n || n.tag === 'summary' ? '' : (n.children ?? []).map(words).filter(Boolean).join(' '));
const captionIn = (n) => (!n || typeof n === 'string' ? null : n.props?.class === 'prep-caption' ? n.children[0]
  : (n.children ?? []).reduce((found, kid) => found ?? captionIn(kid), null));

test('a fast pack whose episode never becomes identifiable ends the wait without removing it', async () => {
  const unknown = { ...pack(), dlspeed: 2e6, stream: { ready: true, media: media(2) } };
  const t = player(() => ({ local: [], downloads: [unknown] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, { season: 2, episode: 4 }, null);
  assert.deepEqual(t.played, []);
  assert.deepEqual(t.calls, []);
  assert.ok(t.elapsed() >= 45000 && t.elapsed() < 60000);
  // Bugfinder 224: a whole clause, and what happens next in one plain sentence (the pack is not Play's to stop).
  assert.equal(captionIn(t.slot), 'No working copy found.');
  assert.match(words(t.slot), /No working copy found\. The download already here: it couldn’t tell which of its files is this episode after 45 s\. It stays in your library and carries on by itself, so try again later or choose a different version\./);
});

test('Play on an episode of the pack waits for that episode, never playing the file being fetched', async () => {
  // The pack's own stream (episode 2) is ready from the start; episode 3's opening arrives on the third poll.
  const t = player(n => ({ local: [], downloads: [pack(n >= 3 ? { ready: true, media: media(3), fraction: 0.01 } : { ready: false })] }));
  await t.context.pressPlay(t.sheet, { season: 2, episode: 3 }, null);
  assert.deepEqual(t.played, [3]);
  assert.equal(t.polls(), 3);
  assert.ok(!t.calls.some(c => c.includes('/from-result') || c.endsWith('/cancel')), 'someone’s pack: nothing added or cancelled');
});

test('Play on a finished episode of the pack plays it at once', async () => {
  const t = player(() => ({ local: [], downloads: [pack()] }));
  await t.context.pressPlay(t.sheet, { season: 2, episode: 1 }, null);
  assert.deepEqual(t.played, [1]);
  assert.equal(t.polls(), 0);
});

test('a range never substitutes E2 when E3 is unready or absent from a poll', async () => {
  const t = player(n => {
    const row = pack(n >= 3 ? { ready: true, media: media(3) } : { ready: false });
    if (n === 1) row.stream.episodes.pop();
    return { local: [], downloads: [{ ...row, episodes: [2, 3] }] };
  });
  await t.context.pressPlay(t.sheet, { season: 2, episode: 3 }, null);
  assert.deepEqual(t.played, [3]);
  assert.equal(t.polls(), 3);
  assert.deepEqual(t.calls, []);
});

for (const order of ['AP', 'PA', 'FAP', 'FPA', 'AFP', 'APF', 'PAF', 'PFA']) {
  test('keep the active E10 over a paused copy, order ' + order, async () => {
    const active = { hash: HASH, phase: 'downloading', season: 5, seasons: [5], episodes: [10],
      progress: 0.4, tracked: true, dlspeed: 2e6 };
    const paused = { ...active, hash: 'b'.repeat(40), phase: 'paused', tracked: false,
      dlspeed: 0, stream: { ready: true, media: media(521) } };
    const failed = { ...active, hash: 'c'.repeat(40), phase: 'error', dlspeed: 0, wait: { stuck: true } };
    const t = player(n => {
      const rows = { F: failed, P: paused, A: { ...active, stream: { ready: n >= 3, media: media(520) } } };
      return { local: [], downloads: [...order].map(key => rows[key]) };
    });
    t.sheet.tracked.add(HASH);
    await t.context.pressPlay(t.sheet, { season: 5, episode: 10 }, null);
    assert.deepEqual(t.calls, []);
    assert.deepEqual(t.played, [520]);
    assert.equal(t.polls(), 3);
    assert.deepEqual([...t.sheet.tracked], [HASH]);
  });
}

for (const hasMedia of [false, true]) {
  test('a moving pack cannot hold Play forever, requested file ' + (hasMedia ? 'has no opening' : 'has no media'), async () => {
    const waiting = { ...pack(hasMedia ? { ready: false, media: media(3) } : { ready: false }), dlspeed: 2e6 };
    const t = player(() => ({ local: [], downloads: [waiting] }));
    t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, { season: 2, episode: 3 }, null);
    assert.deepEqual(t.played, []);
    assert.deepEqual(t.calls, []);
    assert.deepEqual([...t.sheet.tracked], [HASH]);
    assert.ok(t.elapsed() >= 45000 && t.elapsed() < 60000);
    assert.match(JSON.stringify(t.slot), /No working copy found.*episode.*try again later or choose a different version/i);
  });
}

test('a kept pack retains its data when later polls lose the opening and progress', async () => {
  const t = player(n => {
    const row = n === 1 ? pack({ ready: false, media: media(3), fraction: 0.1 }) : pack();
    return { local: [], downloads: [{ ...row, kept: true, progress: 0, dlspeed: 2e6 }] };
  });
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, { season: 2, episode: 3 }, null);
  assert.deepEqual(t.played, []);
  assert.deepEqual(t.calls, [`POST /api/torrents/${HASH}/keep`]);
  assert.deepEqual([...t.sheet.tracked], [HASH]);
  assert.ok(t.elapsed() >= 45000 && t.elapsed() < 60000);
});

const target = { season: 5, episode: 10 };
const ninth = { season: 5, episode: 9, ready: true, media: media(509) };
const tenth = { ...target, ready: true, media: media(510) };
const range = episodes => ({
  hash: HASH, season: 5, seasons: [5], episodes: [9, 10], phase: 'downloading',
  progress: 0.4, dlspeed: 2e6, stream: { ...ninth, episodes },
});

for (const initial of [true, false]) {
  for (const missing of [undefined, []]) {
    test(`remember a pack from ${initial ? 'the sheet' : 'a poll'} across ${missing ? 'empty' : 'missing'} maps`, async () => {
      const firstMap = initial ? 0 : 1;
      const t = player(n => {
        const row = n < firstMap ? { ...range(), stream: null }
          : range(n === firstMap ? [ninth, { ...target, ready: false }] : n < 4 ? missing : [ninth, tenth]);
        return { local: [], downloads: [row] };
      });
      await t.context.pressPlay(t.sheet, target, null);
      assert.deepEqual(t.played, [510]);
      assert.equal(t.polls(), 4);
      assert.deepEqual(t.calls, []);
    });
  }
}

test('a lost map never turns a known pack into a combined file, even when it never returns', async () => {
  const t = player(n => ({ local: [], downloads: [range(n ? undefined : [ninth, { ...target, ready: false }])] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(t.played, []);
  assert.deepEqual(t.calls, []);
  assert.ok(t.elapsed() >= 45000 && t.elapsed() < 60000);
  assert.match(JSON.stringify(t.slot), /couldn’t tell which of its files is this episode/);
});

// Bugfinder 223/224: a half-done pack that stops (nobody sending, as a fake download never moves) said "episode not
// ready" and nothing about what comes next. It names the real cause now; a moving one says it was busy elsewhere.
test('a stalled half-done pack gives up with the real cause and says it carries on by itself', async () => {
  const stalled = { ...pack({ ready: false, media: media(3), fraction: 0 }), phase: 'stalled', dlspeed: 0,
    wait: { stage: 'stalled', connected: false, age: 60, stuck: false } };
  const t = player(() => ({ local: [], downloads: [stalled] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, { season: 2, episode: 3 }, null);
  assert.deepEqual(t.played, []);
  assert.deepEqual(t.calls, [], 'the download already here is left alone');
  const said = words(t.slot);
  assert.equal(captionIn(t.slot), 'No working copy found.');
  assert.match(said, /No working copy found\. The download already here: nobody was sending it after 45 s\. It stays in your library and carries on by itself, so try again later or choose a different version\./);
  assert.doesNotMatch(said, /episode not ready|episode unknown/);
});

test('a moving pack busy with other episodes says so when Play gives up', async () => {
  const busy = { ...pack({ ready: false, media: media(3), fraction: 0 }), dlspeed: 2e6 };
  const t = player(() => ({ local: [], downloads: [busy] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, { season: 2, episode: 3 }, null);
  assert.match(JSON.stringify(t.slot), /The download already here: it was downloading its other episodes, not this one, for 45 s\. It stays in your library/);
});

test('data on another hash cannot keep an empty new request', async () => {
  const empty = { ...range([ninth]), progress: 0 };
  const other = { ...range([ninth, tenth]), hash: 'c'.repeat(40) };
  const t = player(n => ({ local: [], downloads: n ? [other, empty] : [] }));
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(t.played, []);
  assert.deepEqual(t.calls.filter(c => /\/(keep|cancel|resume)$/.test(c)), [`POST /api/torrents/${HASH}/cancel`]);
  assert.deepEqual([...t.sheet.tracked], []);
});

for (const joined of [false, true]) {
  for (const regresses of [false, true]) {
    test(`${joined ? 'joined' : 'new'} pack missing E10 retains ${regresses ? 'earlier' : 'current'} data`, async () => {
      const unrelated = range([{ ...ninth, episode: 8, media: media(508) }, ninth]);
      const t = player(n => ({ local: [], downloads: n === 0 ? []
        : [regresses && n > 1 ? { ...unrelated, progress: 0 } : unrelated] }), joined);
      await t.context.pressPlay(t.sheet, target, null);
      assert.deepEqual(t.played, []);
      assert.equal(t.calls.filter(c => c === 'POST /api/torrents/from-result').length, 1);
      assert.deepEqual(t.calls.filter(c => /\/(keep|cancel|resume)$/.test(c)), joined ? [] : [`POST /api/torrents/${HASH}/keep`]);
      assert.deepEqual([...t.sheet.tracked], [HASH]);
      assert.ok(t.elapsed() >= 45000 && t.elapsed() < 60000);
    });
  }
}

for (const immediate of [true, false]) {
  test('Next skips the rest of a combined file ' + (immediate ? 'on the sheet' : 'after polling'), async () => {
    const t = player(n => {
      const sameFile = [tenth, { ...tenth, episode: 11, media: media(510) }];
      const row = range([ninth, ...(immediate || n >= 3 ? sameFile : [{ ...target, ready: false }]),
        { ...tenth, episode: 12, media: media(512) }, { ...tenth, season: 6, episode: 13 }]);
      return { local: [], downloads: [{ ...row, episodes: [9, 10, 11] }] };
    });
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual(t.played, [510]);
    assert.deepEqual(t.next, [11]);
    assert.equal(t.polls(), immediate ? 0 : 3);
    assert.deepEqual(t.calls, []);
  });
}

const pending = () => range([ninth, { ...target, ready: false }]);
const added = calls => calls.includes('POST /api/torrents/from-result');
const touches = calls => calls.filter(c => /\/(keep|resume|cancel)$/.test(c));
const selected = () => ({ ...range(), episodes: [10], stream: { ready: true, media: media(510) } });
const retryButton = node => buttonNamed(node, 'Try again');
function buttonNamed(node, label) {
  if (node?.tag === 'button' && node.children.includes(label)) return node;
  for (const child of node?.children ?? []) {
    const found = buttonNamed(child, label);
    if (found) return found;
  }
}

for (const missing of [undefined, []]) {
  test('Try again keeps pack identity after a ' + (missing ? 'blank' : 'missing') + ' map', async () => {
    let retry = false;
    const t = player(n => ({ local: [], downloads: [!n ? pending() : retry ? range([ninth, tenth]) : range(missing)] }));
    t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, target, null);
    assert.ok(t.elapsed() >= 45000 && t.elapsed() < 60000);
    assert.deepEqual(t.played, []);
    const button = retryButton(t.slot);
    assert.ok(button, 'the wait offers Try again');
    retry = true;
    await button.props.onclick();
    assert.deepEqual(t.played, [510]);
    assert.deepEqual(t.calls, []);
  });
}

for (const activeFirst of [true, false]) {
  test('a pack listed ' + (activeFirst ? 'after' : 'before') + ' a failed active copy still needs its map after joining', async () => {
    let joinedPolls = 0;
    const t = player((n, calls) => {
      const active = { ...selected(), tracked: true, hash: 'b'.repeat(40), phase: n ? 'error' : 'downloading',
        stream: { ready: false, media: media(520) } };
      const pack = !n ? pending() : added(calls) && ++joinedPolls >= 3 ? range([ninth, tenth]) : range();
      return { local: [], downloads: activeFirst ? [active, pack] : [pack, active] };
    }, true);
    await t.context.pressPlay(t.sheet, target, null);
    assert.equal(added(t.calls), true);
    assert.deepEqual(t.played, [510]);
    assert.equal(joinedPolls, 3);
    assert.deepEqual(touches(t.calls), []);
  });
}

for (const kind of ['exact', 'wrong episode', 'wrong season', 'range']) {
  test('after a joined pack narrows to ' + kind + ', only exact S5 E10 can play', async () => {
    const t = player((n, calls) => {
      if (!added(calls)) return { local: [], downloads: [pending()] };
      const row = selected();
      if (kind === 'wrong episode') row.episodes = [9];
      if (kind === 'wrong season') { row.season = 4; row.seasons = [4]; }
      if (kind === 'range') row.episodes = [9, 10];
      return { local: [], downloads: [row] };
    }, true);
    await t.context.pressPlay(t.sheet, target, null);
    assert.equal(added(t.calls), true);
    assert.deepEqual(t.played, kind === 'exact' ? [510] : []);
    if (kind === 'exact') assert.ok(t.elapsed() >= 45000 && t.elapsed() < 50000, 'no second timeout');
    assert.deepEqual(touches(t.calls), []);
  });
}

for (const owner of ['new', 'kept', 'existing', 'joined']) {
  for (const arrives of [1, 3]) {
    test(`local E10 wins on poll ${arrives} without deleting the ${owner} unidentified pack`, async () => {
      const t = player(n => {
        const row = { ...range(), episodes: [], progress: n === 1 ? 0.3 : 0, kept: owner === 'kept' };
        const local = n >= arrives ? [{ season: 5, episodes: [10], media: media(540) }] : [];
        return { local, downloads: n || owner === 'existing' || owner === 'kept' ? [row] : [] };
      }, owner === 'joined');
      await t.context.pressPlay(t.sheet, target, null);
      assert.deepEqual(t.played, [540]);
      assert.equal(t.polls(), arrives);
      assert.equal(added(t.calls), owner === 'new' || owner === 'joined');
      assert.deepEqual(touches(t.calls), owner === 'new' || owner === 'kept' ? [`POST /api/torrents/${HASH}/keep`] : []);
    });
  }
}

for (const order of ['AP', 'PA', 'FAP', 'FPA', 'AFP', 'APF', 'PAF', 'PFA']) {
  test('active mapped E10 beats paused E10 in order ' + order, async () => {
    const t = player(n => {
      const active = { ...range([ninth, { ...tenth, ready: n >= 3, fraction: 0.1 }]), tracked: true };
      const rows = {
        F: { ...selected(), hash: 'c'.repeat(40), phase: 'error', stream: null, wait: { stuck: true } },
        A: active,
        P: { ...selected(), hash: 'b'.repeat(40), phase: 'paused', tracked: false, dlspeed: 0,
          stream: { ready: true, media: media(610) } },
      };
      return { local: [], downloads: [...order].map(key => rows[key]) };
    });
    t.sheet.tracked.add(HASH);
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual(t.played, [510]);
    assert.equal(t.polls(), 3);
    assert.deepEqual(t.calls, []);
  });
}

test('closing on the first poll keeps the newly reported pack data without opening a player', async () => {
  const t = player(n => {
    if (!n) return { local: [], downloads: [] };
    t.context.state.playerToken = {};
    return { local: [], downloads: [{ ...range(), episodes: [], progress: 0.3 }] };
  });
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(t.played, []);
  assert.deepEqual(touches(t.calls), [`POST /api/torrents/${HASH}/keep`]);
});

for (const kind of ['range', 'single', 'mapped']) {
  test('a ready E10 needs no poll or resume before a later tracked ' + kind, async () => {
    const t = player(n => {
      const ready = { ...selected(), hash: 'b'.repeat(40), tracked: false, dlspeed: 0 };
      const later = kind === 'range' ? range() : kind === 'single'
        ? { ...selected(), stream: { ready: n >= 10, media: media(520) } }
        : range([ninth, { ...tenth, ready: n >= 60 }]);
      return { local: [], downloads: [ready, { ...later, tracked: true }] };
    });
    t.sheet.tracked.add(HASH);
    t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual(t.played, [510]);
    assert.equal(t.polls(), 0);
    assert.deepEqual(t.calls, []);
  });
}

for (const tracked of [false, true]) {
  for (const order of ['AP', 'PA']) {
    test('a tracked paused opening defers to ' + (tracked ? 'downloading stage' : 'untracked speed') + ' in ' + order, async () => {
      const t = player(n => {
        const A = { ...range([ninth, { ...tenth, ready: n >= 3 }]), tracked,
          dlspeed: tracked ? 0 : 2e6, wait: tracked ? { stage: 'downloading' } : null };
        const P = { ...selected(), hash: 'b'.repeat(40), phase: 'paused', dlspeed: 0,
          tracked: true, stream: { ready: true, media: media(530) } };
        return { local: [], downloads: order === 'AP' ? [A, P] : [P, A] };
      });
      await t.context.pressPlay(t.sheet, target, null);
      assert.deepEqual(t.calls, []);
      assert.deepEqual(t.played, [510]);
      assert.equal(t.polls(), 3);
    });
  }
}

for (const growing of [true, false]) {
  test('a mapped opening ' + (growing ? 'keeps growing past 45 seconds' : 'stops growing despite pack speed'), async () => {
    const t = player(n => ({ local: [], downloads: [range([ninth,
      { ...tenth, ready: n >= 43, fraction: growing ? n / 100 : 0.1, held: false }])] }));
    t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual(t.played, growing ? [510] : []);
    assert.equal(t.polls(), growing ? 43 : 42);
    assert.deepEqual(t.calls, []);
  });
}

test('a preparing download without metadata can resolve to one combined file', async () => {
  const t = player(n => ({ local: [], downloads: [n ? { ...range(), stream: tenth }
    : { hash: HASH, tracked: true, phase: 'preparing', episodes: [], seasons: [], progress: 0, stream: null }] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(t.played, [510]);
  assert.equal(t.polls(), 1);
  assert.deepEqual(t.calls, []);
});

for (const file of ['mapped', 'selected']) {
  test('joining an opaque pack under its real hash waits for the ' + file + ' E10', async () => {
    let joinedPolls = 0;
    const t = player((n, calls) => {
      const row = !added(calls) ? { ...pending(), hash: 'r' + 'c'.repeat(23) }
        : ++joinedPolls < 3 ? range() : file === 'mapped' ? range([ninth, tenth]) : selected();
      return { local: [], downloads: [row] };
    }, true);
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual(t.played, [510]);
    assert.equal(joinedPolls, 3);
    assert.deepEqual(touches(t.calls), []);
  });
}

for (const joined of [false, true]) {
  test('local E10 preserves a ' + (joined ? 'joined' : 'new') + ' pack narrowed to a selected episode', async () => {
    const t = player(n => ({
      local: n >= 2 ? [{ season: 5, episodes: [10], media: media(540) }] : [],
      downloads: !n ? [] : [{ ...selected(), progress: 0.3, stream: { ready: false, media: media(510) } }],
    }), joined, { pack: { season: 5 }, torrent_url: null, magnet_url: 'magnet:?xt=urn:btih:' + HASH + '&x.ep=S05E10' });
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual(t.played, [540]);
    assert.equal(t.polls(), 2);
    assert.ok(added(t.calls));
    assert.deepEqual(touches(t.calls), joined ? [] : [`POST /api/torrents/${HASH}/keep`]);
  });
}

test('a bare range cannot outrank a ready single even when the range comes first', async () => {
  const single = { ...selected(), hash: 'b'.repeat(40), dlspeed: 0 };
  const t = player(() => ({ local: [], downloads: [{ ...range(), tracked: true }, single] }));
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(t.played, [510]);
  assert.deepEqual(t.calls, []);
  assert.equal(t.polls(), 0);
});

test('a fluctuating mapped fraction below its peak cannot restart the wait', async () => {
  const t = player(n => ({ local: [], downloads: [range([ninth,
    { ...tenth, ready: n >= 60, fraction: n % 2 ? 0.1 : 0.2 }])] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(t.played, []);
  assert.equal(t.polls(), 42);
  assert.deepEqual(t.calls, []);
});

for (const missing of [undefined, []]) {
  for (const change of ['closed sheet', 'replaced sheet', 'new player']) {
    test('Try again ignores a ' + change + ' with a ' + (missing ? 'blank' : 'missing') + ' map', async () => {
      const t = player(n => ({ local: [], downloads: [n ? range(missing) : pending()] }));
      t.context.localStorage.getItem = () => null;
      await t.context.pressPlay(t.sheet, target, null);
      const retry = retryButton(t.slot), polls = t.polls();
      assert.ok(retry);
      if (change === 'new player') t.context.state.playerToken = {};
      else t.context.state.sheet = change === 'closed sheet' ? null : { ...t.sheet, packs: new Set() };
      await retry.props.onclick();
      assert.deepEqual(t.played, []);
      assert.deepEqual(t.calls, []);
      assert.equal(t.polls(), polls);
    });
  }
}

test('a live retry that loses its sheet during refresh cannot resume or open the answer', async () => {
  const t = player(n => ({ local: [], downloads: [n ? range() : pending()] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  const retry = retryButton(t.slot);
  assert.ok(retry);
  t.sheet.avail.partial = true;
  let refreshed = false;
  t.context.refreshAvailability = async sheet => {
    refreshed = true;
    sheet.avail = { local: [], downloads: [{ ...selected(), phase: 'paused' }] };
    t.context.state.sheet = null;
  };
  await retry.props.onclick();
  assert.equal(refreshed, true);
  assert.deepEqual(t.played, []);
  assert.deepEqual(t.calls, []);
});

// Keep the actual title and player nodes so a stale callback can be exercised
// between a DOM removal or close and the asynchronous state cleanup.
const otherHash = 'b'.repeat(40);
const alternate = () => ({ ...selected(), hash: otherHash, stream: { ready: true, media: media(620) } });
for (const packFirst of [true, false]) {
  test('pack speed belongs to E9 until E10 has media, pack first=' + packFirst, async () => {
    const rows = [pending(), alternate()];
    if (!packFirst) rows.reverse();
    const t = player(() => ({ local: [], downloads: rows }));
    t.context.localStorage.getItem = () => null;
    const pick = t.context.downloadFor(t.sheet.avail, target);
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual([pick.hash, t.played, t.polls()], [otherHash, [620], 0]);
    assert.deepEqual(t.calls, []);
  });
}

for (const when of ['before retry', 'on poll']) {
  test('a dead pinned release cannot start another download with saved consent ' + when, async () => {
    let retry = false;
    const failed = { ...selected(), phase: 'error', stream: null, dlspeed: 0 };
    const t = player((n, calls) => ({ local: [], downloads: !retry ? [pending()]
      : added(calls) ? [alternate()] : [failed] }));
    const api = t.context.api;
    t.context.api = async (path, opts) => {
      const answer = await api(path, opts);
      return path === '/api/torrents/from-result' ? { info_hash: otherHash } : answer;
    };
    t.context.localStorage.getItem = () => retry ? '1' : null;
    await t.context.pressPlay(t.sheet, target, null, () => {});
    retry = true;
    if (when === 'before retry') t.sheet.avail.downloads = [failed];
    await retryButton(t.slot).props.onclick();
    assert.deepEqual([t.calls, t.played], [[], []]);
    assert.ok(buttonNamed(t.slot, 'Choose a version'));
  });
}

for (const end of ['removed', 'ready', 'finishing', 'error']) {
  for (const pausedFirst of [true, false]) {
    test('poll uses chooser priority after ' + end + ', paused first=' + pausedFirst, async () => {
      const active = { ...selected(), stream: { ready: false, media: media(510) } };
      const paused = { ...alternate(), phase: 'paused', dlspeed: 0 };
      const ready = { ...selected(), hash: 'c'.repeat(40), stream: { ready: true, media: media(630) } };
      const rows = pausedFirst ? [paused, ready] : [ready, paused];
      if (end !== 'removed') rows.unshift({ ...active, phase: end, stream: null, wait: null,
        progress: end === 'error' ? active.progress : 1 });
      const t = player(n => ({ local: [], downloads: n < 3 ? [active, paused] : rows }));
      await t.context.pressPlay(t.sheet, target, null);
      assert.equal(t.context.downloadFor(t.sheet.avail, target).hash, ready.hash);
      assert.deepEqual([t.played, t.calls, t.polls()], [[630], [], 3]);
    });
  }
}

for (const pausedFirst of [true, false]) {
  for (const last of ['ready opening', 'stuck']) {
    test(`failed A starts moving B before paused C, paused first=${pausedFirst}, B ends ${last}`, async () => {
      const a = { ...alternate(), stream: null };
      const c = { ...alternate(), phase: 'paused', hash: 'c'.repeat(40), dlspeed: 0 };
      const picks = [];
      const t = player((n, calls) => {
        if (!n) return { local: [], downloads: [a] };
        const failed = { ...a, phase: 'error', dlspeed: 0 };
        if (!added(calls)) return { local: [], downloads: [failed] };
        const b = { ...selected(), progress: 0.45, dlspeed: 2e6, stream: { ready: n >= 4, media: media(510) } };
        if (n >= 4 && last === 'stuck') Object.assign(b, {
          phase: 'stalled', dlspeed: 0, stream: null, wait: { stage: 'stalled', stuck: true },
        });
        const avail = { local: [], downloads: [failed, ...(pausedFirst ? [c, b] : [b, c])] };
        picks.push(t.context.downloadFor(avail, target).hash);
        return avail;
      }, last === 'stuck');
      await t.context.pressPlay(t.sheet, target, null);
      const stuck = last === 'stuck';
      assert.ok(added(t.calls));
      assert.deepEqual(touches(t.calls), stuck ? [`POST /api/torrents/${c.hash}/resume`] : []);
      assert.deepEqual(picks, [HASH, HASH, stuck ? c.hash : HASH]);
      assert.deepEqual(t.played, [stuck ? 620 : 510]);
      assert.equal(t.polls(), 4);
    });
  }
}

for (const stalledFirst of [true, false]) {
  test('a newly stuck E10 yields on the poll that finds a working E10, stalled first=' + stalledFirst, async () => {
    const active = { ...selected(), stream: { ready: false, media: media(510) } };
    const stuck = { ...active, phase: 'stalled', dlspeed: 0, wait: { stage: 'stalled', stuck: true } };
    const rows = [stuck, alternate()];
    if (!stalledFirst) rows.reverse();
    const t = player(n => ({ local: [], downloads: n < 3 ? [active] : rows }));
    t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, target, null);
    assert.equal(t.context.downloadFor(t.sheet.avail, target).hash, otherHash);
    assert.deepEqual([t.played, t.polls(), t.calls], [[620], 3, []]);
  });
}

test('a joined E10 that stalls after the add can also recover without a second add', async () => {
  const active = { ...selected(), stream: { ready: false, media: media(510) } };
  const stuck = { ...active, phase: 'stalled', dlspeed: 0, wait: { stage: 'stalled', stuck: true } };
  const t = player(n => ({ local: [], downloads: !n ? [] : n < 3 ? [active] : [stuck, alternate()] }), true);
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual([t.played, t.polls()], [[620], 3]);
  assert.equal(t.calls.filter(c => c === 'POST /api/torrents/from-result').length, 1);
  assert.deepEqual(touches(t.calls), []);
});

test('a stalled pinned retry waits for its own opening despite another playable E10', async () => {
  let retry = false, polls = 0;
  const stalled = { ...pending(), phase: 'stalled', dlspeed: 0, wait: { stage: 'stalled', stuck: true } };
  const t = player(() => ({ local: [], downloads: retry
    ? [alternate(), ++polls === 3 ? selected() : stalled] : [pending()] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  retry = true;
  t.sheet.avail.downloads = [alternate(), stalled];
  await retryButton(t.slot).props.onclick();
  assert.deepEqual([t.played, polls, t.calls], [[510], 3, []]);
});

for (const phase of ['ready', 'finishing']) {
  for (const playable of [false, true]) {
    test(`bounded wait for local indexing, phase=${phase}, playable=${playable}`, async () => {
      const t = player(n => {
        const copy = { ...selected(), stream: null, phase: n ? phase : 'downloading', dlspeed: 0, wait: null,
          label: phase === 'ready' ? 'Ready to watch' : 'Adding to your library', progress: n ? 1 : 0.4 };
        // Stop the old endless loop without letting its error handler simulate a successful recovery.
        if (n > 145) t.context.state.playerToken = {};
        const indexed = n && (phase === 'ready' || playable && n >= 3);
        return { local: indexed ? [{ ...copy, media: media(510), unplayable: !playable || n < 3 }] : [], downloads: [copy] };
      });
      t.context.localStorage.getItem = () => null;
      await t.context.pressPlay(t.sheet, target, null, () => {});
      assert.ok(t.elapsed() < 60000, 'waited ' + t.elapsed() + ' ms for a finished file');
      assert.deepEqual(t.played, playable ? [510] : []);
      assert.deepEqual(t.calls, []);
      if (playable) assert.equal(t.polls(), 3);
      else {
        assert.equal(t.elapsed(), 45100, 'allow indexing through the 45-second deadline');
        assert.ok(retryButton(t.slot));
        assert.ok(buttonNamed(t.slot, 'Choose a version'));
        assert.match(JSON.stringify(t.slot), /No working copy found.*no playable file in 45 s/i);
      }
    });
  }
}

async function timeoutPack(onChoose) {
  const t = player(() => ({ local: [], downloads: [pending()] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null, onChoose);
  assert.deepEqual(t.played, []);
  assert.ok(retryButton(t.slot));
  return t;
}

for (const change of ['close title', 'detach title', 'remove title', 'detach player', 'remove player', 'detach body']) {
  test('stale Try again does nothing after ' + change + ' with unchanged sheet and player state', async () => {
    const t = await timeoutPack();
    const button = retryButton(t.slot), count = t.polls();
    t.sheet.avail.downloads = [range([ninth, tenth])];
    const title = t.nodes['#title-dialog'], dialog = t.nodes['#player-dialog'];
    if (change === 'close title') title.open = false;
    if (change === 'detach title') title.isConnected = false;
    if (change === 'remove title') delete t.nodes['#title-dialog'];
    if (change === 'detach player') dialog.isConnected = false;
    if (change === 'remove player') {
      delete t.nodes['#player-dialog'];
      t.sheet.avail.downloads = [pending()];
    }
    if (change === 'detach body') t.slot.children[0].children.at(-1).isConnected = false;
    await button.props.onclick();
    assert.deepEqual(t.played, []);
    assert.deepEqual(t.calls, []);
    assert.equal(t.polls(), count);
  });
}

for (const source of ['existing', 'new']) {
  for (const immediate of [true, false]) {
    test(`${source} pack keeps its identity on retry with a competing ready release, immediate=${immediate}`, async () => {
      let retry = false;
      const t = player(n => ({ local: [], downloads: retry ? [alternate(), range([ninth, tenth])]
        : n || source === 'existing' ? [pending()] : [] }));
      t.context.localStorage.getItem = () => source === 'new' ? '1' : null;
      await t.context.pressPlay(t.sheet, target, null);
      const button = retryButton(t.slot), calls = t.calls.slice();
      assert.ok(button);
      retry = true;
      t.sheet.avail.downloads = [alternate(), immediate ? range([ninth, tenth]) : pending()];
      await button.props.onclick();
      assert.deepEqual(t.played, [510]);
      assert.deepEqual(t.calls, calls);
    });
  }
}

for (const phase of ['downloading', 'paused']) {
  test('missing release keeps Choose a version on S5 E10 and leaves the ' + phase + ' alternate alone', async () => {
    const messages = [], choices = [];
    const t = await timeoutPack(episode => choices.push(episode));
    t.context.toast = message => messages.push(message);
    t.sheet.avail.downloads = [{ ...alternate(), phase }];
    await retryButton(t.slot).props.onclick();
    assert.deepEqual(messages, ['Copy not found.']);
    assert.deepEqual(choices, []);
    assert.equal(t.nodes['#player-dialog'].open, true);
    const choose = buttonNamed(t.slot, 'Choose a version');
    assert.ok(choose);
    await choose.props.onclick();
    assert.deepEqual(choices, [{ season: 5, episode: 10 }]);
    assert.equal(t.nodes['#player-dialog'].open, false);
    assert.deepEqual(t.played, []);
    assert.deepEqual(t.calls, []);
  });
}

for (const progress of [0.4, 0]) {
  test('a local win cleans up a new pack that lacks E10 at progress ' + progress, async () => {
    const t = player(n => ({
      local: n ? [{ season: 5, episodes: [10], media: media(540) }] : [],
      downloads: n ? [{ ...range([ninth]), progress }] : [],
    }));
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual(t.played, [540]);
    assert.deepEqual(touches(t.calls), [`POST /api/torrents/${HASH}/${progress ? 'keep' : 'cancel'}`]);
  });
}

for (const narrowed of [{ episodes: [1, 2] }, { season: 4, seasons: [4] }]) {
  test('a known pack cannot resume a disjoint range on retry ' + JSON.stringify(narrowed), async () => {
    const t = await timeoutPack();
    t.sheet.avail.downloads = [{ ...range(), ...narrowed, phase: 'paused' }];
    t.context.rightsAcknowledged = async () => false;
    t.context.confidentOffer = () => null;
    await retryButton(t.slot).props.onclick();
    assert.deepEqual(t.calls, []);
    assert.deepEqual(t.played, []);
    assert.equal(t.context.downloadFor(t.sheet.avail, target), null);
  });
}

for (const terminal of ['error', 'removed', 'ready']) {
  for (const order of ['AP', 'PA']) {
    test(`active mapped E10 becomes ${terminal}, reconsider the paused copy in ${order}`, async () => {
      const t = player(n => {
        const active = { ...pending(), tracked: true };
        const paused = { ...alternate(), phase: 'paused', dlspeed: 0 };
        if (n >= 3) active.phase = terminal;
        const rows = order === 'AP' ? [active, paused] : [paused, active];
        return { local: [], downloads: rows.filter(row => row.phase !== 'removed') };
      });
      t.context.localStorage.getItem = () => null;
      await t.context.pressPlay(t.sheet, target, null);
      assert.deepEqual(t.played, [620]);
      assert.equal(t.polls(), 3, 'only resume once A becomes unavailable');
      assert.deepEqual(t.calls, [`POST /api/torrents/${otherHash}/resume`]);
    });
  }
}

test('the next plan poll prioritizes only the replacement while the sheet still tracks a kept pack', async () => {
  const t = player(() => ({ local: [], downloads: [{ ...pending(), kept: true }] }));
  const requests = [], api = t.context.api;
  t.sheet.listeners = new Set();
  t.context.hevcParam = () => '';
  t.context.clearTimeout = () => {};
  t.context.api = async (path, opts) => {
    if (path === '/api/torrents/from-result') return { info_hash: otherHash, joined: false };
    if (!path.startsWith('/api/entertainment/availability/')) return api(path, opts);
    const params = new URL(path, 'https://fixture.invalid').searchParams;
    requests.push([params.get('plan'), params.get('hashes')]);
    return { local: [], downloads: [pending(), ...(touches(t.calls).length ? [alternate()] : [])] };
  };
  vm.runInContext(source.slice(source.indexOf('async function refreshAvailability('), source.indexOf('function schedulePoll(')) +
    '\nfunction schedulePoll() {}', t.context);
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(t.played, [620]);
  assert.deepEqual(touches(t.calls), [`POST /api/torrents/${HASH}/keep`]);
  assert.deepEqual(requests[0], ['true', HASH]);
  assert.deepEqual(requests.at(-1), ['true', otherHash]);
  await t.context.refreshAvailability(t.sheet);
  assert.deepEqual(requests.at(-1), [null, HASH + ',' + otherHash]);
});

test('a Next retry without an underlying title dialog still opens its episode', async () => {
  const t = player(() => ({ local: [], downloads: [pending()] }));
  delete t.nodes['#title-dialog'];
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  t.sheet.avail.downloads = [range([ninth, tenth])];
  await retryButton(t.slot).props.onclick();
  assert.deepEqual(t.played, [510]);
  assert.deepEqual(t.calls, []);
});

for (const id of ['#title-dialog', '#player-dialog']) {
  test('replacing ' + id + ' while a retry refreshes prevents even a resume', async () => {
    const t = await timeoutPack();
    t.sheet.avail.partial = true;
    t.context.refreshAvailability = async sheet => {
      t.nodes[id] = { ...t.nodes[id] };
      sheet.avail = { local: [], downloads: [{ ...selected(), phase: 'paused' }] };
    };
    await retryButton(t.slot).props.onclick();
    assert.deepEqual(t.played, []);
    assert.deepEqual(t.calls, []);
  });
}

for (const pausedFirst of [true, false]) {
  test('slow A pauses after B starts alongside it, paused first=' + pausedFirst, async () => {
    const a = { ...alternate(), dlspeed: 1000, stream: { media: media(620), ready: false } };
    const paused = { ...alternate(), phase: 'paused', dlspeed: 0 };
    const t = player((n, calls) => {
      if (!added(calls)) return { local: [], downloads: [a] };
      const b = { ...selected(), stream: { media: media(510), ready: n >= 44 } };
      const avail = { local: [], downloads: pausedFirst ? [paused, b] : [b, paused] };
      assert.equal(t.context.downloadFor(avail, target).hash, HASH);
      return avail;
    });
    await t.context.pressPlay(t.sheet, target, null);
    assert.ok(added(t.calls));
    assert.deepEqual([t.elapsed(), t.played, touches(t.calls)], [47300, [510], []]);
  });
}

for (const phase of ['error', 'stalled']) {
  test('fresh ' + phase + ' yields to a playable E10 without waiting for wait.stuck', async () => {
    const a = { ...selected(), dlspeed: 0, progress: 0, stream: null, phase: 'preparing', wait: { stage: 'metadata' } };
    const terminal = { ...a, phase, wait: { stage: phase === 'error' ? 'metadata' : 'stalled', stuck: false,
      dead: phase === 'error' ? 'no_peers' : null, dead_after: 20, age: 21 } };
    const t = player(n => ({ local: [], downloads: !n ? [] : n < 20 ? [a] : [terminal, alternate()] }));
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual([t.elapsed(), t.played], [20900, [620]]);
    assert.deepEqual(touches(t.calls), [`POST /api/torrents/${HASH}/cancel`]);
  });
}

for (const stage of ['downloading', 'queued']) {
  for (const available of [false, true]) {
    test(`no progress in ${stage} with a working alternate=${available}`, async () => {
      const a = { ...selected(), phase: stage, dlspeed: 0, stream: { media: media(510), ready: false, fraction: 0.2 },
        wait: { stage, stuck: false } };
      const t = player(n => {
        if (n > 145) t.context.state.playerToken = {};
        return { local: [], downloads: available && n >= 3 ? [a, alternate()] : [a] };
      });
      t.context.localStorage.getItem = () => null;
      await t.context.pressPlay(t.sheet, target, null, () => {});
      assert.ok(t.elapsed() <= 46200, 'waited ' + t.elapsed() + ' ms');
      assert.deepEqual(t.played, available ? [620] : []);
      assert.deepEqual(t.calls, stage === 'queued' ? [`POST /api/torrents/${HASH}/front`] : []);
      if (!available) {
        assert.ok(t.elapsed() >= 45000);
        assert.ok(retryButton(t.slot));
        assert.ok(buttonNamed(t.slot, 'Choose a version'));
      }
    });
  }
}

test('zero instantaneous speed with a growing opening gets time to finish', async () => {
  const t = player(n => ({ local: [], downloads: [{ ...selected(), dlspeed: 0, wait: { stage: 'downloading' },
    stream: { ready: n >= 50, fraction: n / 100, media: media(510) } }] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual([t.played, t.polls(), t.calls], [[510], 50, []]);
});

const unavailable = 'Download status is unavailable right now.';

test('a downloads_error answer cannot retire a fresh add during 46 seconds without status', async () => {
  const t = player(n => ({ local: [], downloads_error: n > 0 && n < 43 && unavailable, downloads: n >= 43 ? [selected()] : [] }));
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual([t.elapsed(), t.played, touches(t.calls)], [46200, [510], []]);
});

test('a local E10 still plays while download status is unavailable', async () => {
  const t = player(n => ({ local: n ? [{ ...selected(), media: media(510) }] : [], downloads_error: n && unavailable, downloads: [] }));
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual([t.polls(), t.played, touches(t.calls)], [1, [510], []]);
});

test('Play never announces readiness for an unplayable indexed E10', async () => {
  const captions = [];
  const t = player(n => {
    if (n > 1) captions.push(t.slot.children[0].children.at(-1).children[1].textContent);
    const copy = { ...selected(), phase: n ? 'ready' : 'downloading', stream: null, label: 'Ready to watch',
      progress: n ? 1 : 0.4, dlspeed: 0, wait: null };
    return { local: [{ ...copy, media: media(510), unplayable: true }], downloads: [copy] };
  });
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual([t.elapsed(), t.played], [45100, []]);
  assert.ok(captions.length && captions.every(c => c && !/ready to watch/i.test(c)), String([...new Set(captions)]));
  assert.ok(retryButton(t.slot));
});

test('closing while a new download is unobservable cannot delete unseen progress', async () => {
  const t = player(n => {
    if (n === 3) t.context.state.playerToken = {};
    return { local: [], downloads_error: n && unavailable, downloads: [] };
  });
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(touches(t.calls), [`POST /api/torrents/${HASH}/keep`]);
  assert.deepEqual(t.played, []);
});

test('a successful empty source list directs the administrator to connect a source', async () => {
  const t = player(() => ({ local: [], downloads: [] }));
  t.context.state.admin = true;
  t.context.api = async (url, opts) => {
    t.calls.push(opts?.method ?? 'GET');
    return { complete: true, sources: 0, choices: [], errors: [] };
  };
  await t.context.pressPlay(t.sheet, target, null);
  const view = JSON.stringify(t.slot);
  assert.match(view, /No sources are connected yet/);
  assert.match(view, /"href":"#\/connections"/);
  assert.match(view, /Add a source/);
  assert.equal(retryButton(t.slot), undefined);
  assert.deepEqual([t.calls, t.played], [['GET'], []]);
});

test('generic lookup 503 offers retry without claiming that no sources are connected', async () => {
  const t = player(() => ({ local: [], downloads: [] }));
  t.context.state.admin = true;
  t.context.api = async () => { throw Object.assign(new Error('Unavailable'), { status: 503 }); };
  await t.context.pressPlay(t.sheet, target, null);
  assert.doesNotMatch(JSON.stringify(t.slot), /No sources are connected|Add a source/);
  assert.ok(retryButton(t.slot));
});

for (const pausedFirst of [true, false]) {
  test('new combined E10–E11 keeps moving past a paused E10, paused first=' + pausedFirst, async () => {
    const t = player(n => {
      const active = { ...selected(), episodes: [10, 11], stream: { media: media(510), ready: n >= 3 } };
      const paused = { ...alternate(), phase: 'paused', dlspeed: 0 };
      return { local: [], downloads: !n ? [] : n === 1 ? [active] : pausedFirst ? [paused, active] : [active, paused] };
    });
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual([t.played, t.next, t.polls(), touches(t.calls)], [[510], [11], 3, []]);
  });
}

for (const growing of ['file', 'opening']) {
  test('a single zero-speed sample preserves ' + growing + ' progress on earlier polls', async () => {
    const paused = { ...alternate(), phase: 'paused', dlspeed: 0 };
    const t = player(n => {
      const active = { ...selected(), progress: growing === 'file' ? Math.min(n, 41) / 100 : 0.9,
        dlspeed: n === 42 ? 0 : 2e6, wait: { stage: 'downloading' },
        stream: { ready: n >= 43, media: media(510), fraction: growing === 'opening' ? Math.min(n, 41) / 100 : 0 } };
      return { local: [], downloads: n ? [active, paused] : [] };
    });
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual([t.elapsed(), t.played, touches(t.calls)], [46200, [510], []]);
  });
}

for (const joined of [false, true]) {
  test('a held pack narrowed to E10 is bounded and kept, joined=' + joined, async () => {
    const t = player(n => {
      if (n > 145) t.context.state.playerToken = {};
      const row = { ...selected(), progress: Math.min(n / 100, 0.9),
        stream: { ready: false, media: media(510), held: true, fraction: 0.1 } };
      return { local: [], downloads: n ? [row] : [] };
    }, joined, { pack: { season: 5 } });
    await t.context.pressPlay(t.sheet, target, null, () => {});
    assert.equal(t.elapsed(), 45100);
    assert.deepEqual(t.played, []);
    assert.deepEqual(touches(t.calls), joined ? [] : [`POST /api/torrents/${HASH}/keep`]);
    assert.ok(retryButton(t.slot));
    assert.ok(buttonNamed(t.slot, 'Choose a version'));
  });
}

for (const stage of ['checking', 'allocating']) for (const dlspeed of [0, 1]) {
  test(`bounded queued work in ${stage} at ${dlspeed} B/s without a front request`, async () => {
    const row = { ...selected(), stream: null, dlspeed, phase: 'queued', wait: { stage } };
    const t = player(n => {
      if (n > 145) t.context.state.playerToken = {};
      return { local: [], downloads: [row] };
    });
    t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, target, null, () => {});
    assert.equal(t.elapsed(), 45100);
    assert.deepEqual([t.played, t.calls], [[], []]);
    assert.ok(retryButton(t.slot));
    assert.ok(buttonNamed(t.slot, 'Choose a version'));
  });
}

for (const initial of ['existing', 'new']) {
  for (const terminal of ['error', 'removed']) {
    for (const arrival of [3, 4]) {
      test(`adopt moving replacement after ${initial} E10 ${terminal}, opening on poll ${arrival}`, async () => {
        const t = player(n => {
          const a = { ...selected(), stream: null, phase: n < 3 ? 'downloading' : terminal, dlspeed: n < 3 ? 2e6 : 0 };
          const b = { ...alternate(), stream: { ready: n >= arrival, media: media(620) } };
          return { local: [], downloads: !n && initial === 'new' ? [] : n < 3 ? [a] : terminal === 'removed' ? [b] : [a, b] };
        });
        if (initial === 'existing') t.context.localStorage.getItem = () => null;
        await t.context.pressPlay(t.sheet, target, null);
        assert.deepEqual([t.played, t.polls()], [[620], arrival]);
        assert.equal(t.calls.filter(c => c.endsWith('/from-result')).length, initial === 'new' ? 1 : 0);
        assert.ok(touches(t.calls).every(c => initial === 'new' && c.includes(HASH)), 'never touch the preexisting replacement');
        if (arrival > 3) assert.ok(t.sheet.tracked.has(otherHash), 'transferred the wait to B');
      });
    }
  }
}

test('closing during an HTTP failure keeps a fresh download with unknown progress', async () => {
  const t = player(() => ({ local: [], downloads: [] }));
  let polls = 0;
  t.context.refreshAvailability = async sheet => {
    sheet.failed = true;
    if (++polls === 3) t.context.state.playerToken = {};
  };
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual(touches(t.calls), [`POST /api/torrents/${HASH}/keep`]);
  assert.deepEqual(t.played, []);
});

test('chooser confirmation retains a narrowed pack while unrelated bytes keep arriving', async () => {
  const t = player(n => {
    if (n > 145) t.context.state.playerToken = {};
    return { local: [], downloads: [{ ...selected(), progress: n / 200,
      stream: { media: media(510), ready: false, fraction: 0.1 } }] };
  });
  const refresh = t.context.refreshAvailability;
  Object.assign(t.context, { sheet: t.sheet, startedReleases: new Map(), releaseLink: r => r.title,
    targetLabel: () => 'E10', markStarted() {}, refreshAvailability() {}, releaseSubmit() {} });
  const get = t.context.$;
  t.context.$ = id => get(id) || { showModal() {} };
  vm.runInContext(source.slice(source.indexOf('  const confirmDownload ='), source.indexOf('  const releaseRow =')) +
    '\nconfirmDownload({ title: "Synthetic", pack: { season: 5 }, kind: "season", seasons: [5], compat: {}, availability: {} }, null);', t.context);
  assert.equal(t.sheet.tracked.size, 0);
  t.context.state.release.onAdded({ info_hash: HASH.toUpperCase() });
  assert.ok(t.sheet.tracked.has(HASH));
  t.context.refreshAvailability = refresh;
  t.context.localStorage.getItem = () => null;
  const pressed = t.elapsed(); // the harness advanced through onAdded's scheduled refresh
  await t.context.pressPlay(t.sheet, target, null, () => {});
  assert.deepEqual([t.elapsed() - pressed, t.played, t.calls], [45100, [], []]);
  assert.ok(buttonNamed(t.slot, 'Choose a version'));
});

for (const kind of ['standalone', 'mapped']) {
  test('slow growing ' + kind + ' still races a faster alternative at 45 seconds', async () => {
    const t = player((n, calls) => {
      if (n > 145) t.context.state.playerToken = {};
      const s = { ...tenth, ready: false, fraction: n / 1000 };
      const a = { ...(kind === 'mapped' ? range([ninth, s]) : { ...selected(), stream: s }),
        hash: otherHash, dlspeed: 65536, progress: n / 500 };
      return { local: [], downloads: added(calls) ? [a, selected()] : [a] };
    });
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual([t.elapsed(), t.played, touches(t.calls)], [46200, [510], []]);
    assert.equal(t.calls.filter(c => c.endsWith('/from-result')).length, 1);
  });
}

for (const hash of [otherHash, 'r' + '9'.repeat(23)]) {
  test('an unrelated pack does not taint a joined combined file, prior ID ' + hash[0], async () => {
    const unrelated = { ...pack(), hash };
    const t = player(n => ({ local: [], downloads: [unrelated, ...(n ? [{ ...selected(), episodes: [10, 11] }] : [])] }), true,
      { kind: 'multi', episodes: [10, 11] });
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual([t.played, t.next, t.polls(), touches(t.calls)], [[510], [11], 1, []]);
  });
}

for (const first of [true, false]) {
  test('re-adopt A after B fails, A first=' + first, async () => {
    const t = player(n => {
      const a = { ...selected(), phase: n === 2 ? 'stalled' : 'downloading', dlspeed: n === 2 ? 0 : 2e6,
        stream: { media: media(510), ready: n >= 4 } };
      const b = { ...alternate(), phase: n >= 3 ? 'error' : 'downloading', stream: null };
      return { local: [], downloads: n < 2 ? [a] : first ? [a, b] : [b, a] };
    });
    t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, target, null);
    assert.ok(t.sheet.tracked.has(otherHash));
    assert.deepEqual([t.played, t.polls(), t.calls], [[510], 4, []]);
  });
}

test('a joined combined release cannot alias a pack that still has its opaque ID', async () => {
  const prior = { ...pending(), hash: 'r' + '8'.repeat(23) };
  const t = player((n, calls) => ({ local: [], downloads: [prior,
    ...(added(calls) ? [{ ...selected(), episodes: [10, 11] }] : [])] }), true, { kind: 'multi', episodes: [10, 11] });
  await t.context.pressPlay(t.sheet, target, null);
  assert.deepEqual([t.elapsed(), t.played, t.next, touches(t.calls)], [46200, [510], [11], []]);
});

test('two mapped packs with static openings cannot renew each other forever', async () => {
  const t = player(n => {
    if (n > 145) t.context.state.playerToken = {};
    const stopped = range([ninth, { ...tenth, ready: false, fraction: 0.1 }]);
    return { local: [], downloads: [stopped, { ...stopped, hash: otherHash }] };
  });
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null, () => {});
  assert.ok(t.elapsed() < 100000, 'one bounded wait for each opening');
  assert.ok(retryButton(t.slot));
  assert.deepEqual([t.calls, t.played], [[], []]);
});

// A dead row was once the only evidence that 509 belonged to the preceding episode.
for (const initiallyDead of [true, false]) {
  test('opaque E10 joins after error, initially dead=' + initiallyDead, async () => {
    let polls = 0;
    const t = player((n, calls) => {
      const old = { ...pending(), hash: 'r' + '4'.repeat(23), phase: initiallyDead || n ? 'error' : 'downloading' };
      return { local: [], downloads: [!added(calls) ? old : ++polls < 3 ? range() : range([ninth, tenth])] };
    }, true);
    await t.context.pressPlay(t.sheet, target, null);
    assert.deepEqual([t.played, polls, touches(t.calls)], [[510], 3, []]);
  });
}

for (const consent of [false, true]) {
  test('alternating stalled packs share their original opening deadlines, consent=' + consent, async () => {
    const t = player(n => {
      if (n > 160) t.context.state.playerToken = {};
      const rows = [HASH, otherHash].map((hash, i) => {
        const moving = Math.floor(n / 10) % 2 === i;
        return { ...range([ninth, { ...tenth, ready: false, fraction: 0.1 }]), hash,
          phase: moving ? 'downloading' : 'stalled', dlspeed: moving ? 2e6 : 0 };
      });
      return { local: [], downloads: rows };
    }, true);
    if (!consent) t.context.localStorage.getItem = () => null;
    await t.context.pressPlay(t.sheet, target, null, () => {});
    assert.ok(t.elapsed() < 65000, 'two clocks must survive repeated transfers: ' + t.elapsed());
    assert.ok(retryButton(t.slot));
    assert.deepEqual([t.played, touches(t.calls)], [[], []]);
  });
}

test('joining an expired pack grants a fresh answer without another full deadline', async () => {
  let ready = false;
  const t = player(() => ({ local: [], downloads: [ready ? selected() : pending()] }), true);
  await t.context.pressPlay(t.sheet, target, null);
  assert.ok(added(t.calls));
  assert.equal(t.elapsed(), 46200);
  assert.deepEqual([t.played, touches(t.calls)], [[], []]);
  const calls = t.calls.slice(), at = t.elapsed(), polls = t.polls();
  await retryButton(t.slot).props.onclick();
  assert.deepEqual([t.elapsed() - at, t.polls() - polls], [0, 1], 'check once without restarting the expired wait');
  assert.deepEqual([t.played, t.calls], [[], calls]);
  ready = true;
  await retryButton(t.slot).props.onclick();
  assert.deepEqual([t.elapsed(), t.polls(), t.played, t.calls], [at, polls + 2, [510], calls]);
});

test('retry remembers the opening high-water mark, a separate Play gets its own clock', async () => {
  let fraction = 0.2;
  const t = player(() => ({ local: [], downloads: [range([ninth, { ...tenth, ready: false, fraction }])] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  const at = t.elapsed(), polls = t.polls();
  assert.equal(at, 45100);
  for (fraction of [0.1, 0.2]) await retryButton(t.slot).props.onclick();
  assert.deepEqual([t.elapsed(), t.polls()], [at, polls + 2], 'restoring old progress is not growth');
  fraction = 0.3;
  await retryButton(t.slot).props.onclick();
  assert.equal(t.elapsed(), at * 2, 'new E10 bytes buy time');
  await t.context.pressPlay(t.sheet, target, null);
  assert.equal(t.elapsed(), at * 3, 'a new Play starts fresh even on the same sheet');
  assert.deepEqual([t.played, t.calls], [[], []]);
});

test('an expired retry that now reports stalled gives the pinned file only two more poll intervals', async () => {
  let stalled = false;
  const t = player(() => ({ local: [], downloads: [stalled
    ? { ...pending(), phase: 'stalled', dlspeed: 0, wait: { stage: 'stalled', stuck: true } }
    : pending()] }));
  t.context.localStorage.getItem = () => null;
  await t.context.pressPlay(t.sheet, target, null);
  const at = t.elapsed(), polls = t.polls();
  stalled = true;
  await retryButton(t.slot).props.onclick();
  assert.deepEqual([t.elapsed() - at, t.polls() - polls], [2200, 3]);
  assert.ok(retryButton(t.slot));
  assert.deepEqual([t.played, t.calls], [[], []]);
});

const disconnected = () => ({ complete: true, sources: 0, choices: [], packs: [], errors: [], queries: [], examples: {}, excluded: {} });
for (const outage of [true, false]) {
  test('replacement lookup after failure, temporary outage=' + outage, async () => {
    const t = player(n => ({ local: [], downloads: [{ ...pending(), phase: n ? 'error' : 'downloading' }] }));
    t.context.state.admin = true;
    t.context.api = async path => {
      t.calls.push(path);
      if (outage && t.calls.length === 1) throw Object.assign(new Error('Unavailable'), { status: 503 });
      return disconnected();
    };
    await t.context.pressPlay(t.sheet, target, null);
    if (outage) {
      assert.doesNotMatch(JSON.stringify(t.slot), /Add a source/);
      // This retries a failed lookup. A different ready hash is not permission to resume it.
      t.sheet.avail.downloads.unshift({ ...alternate(), phase: 'paused' });
      await retryButton(t.slot).props.onclick();
    }
    assert.equal(t.calls.length, outage ? 2 : 1);
    assert.ok(t.calls.every(path => path.startsWith('/x?')));
    assert.match(JSON.stringify(t.slot), /No sources are connected yet.*#\/connections.*Add a source/);
    assert.equal(retryButton(t.slot), undefined);
    assert.deepEqual(t.played, []);
  });
}

// Exercise the chooser's actual lookup, result renderer and retry, including its tab cache.
function chooser(admin) {
  const t = player(() => ({ local: [], downloads: [] })), c = t.context;
  const choiceBox = c.h('div');
  choiceBox.setAttribute = (key, value) => { choiceBox.props[key] = value; };
  const h = c.h;
  Object.assign(c, { title: t.sheet.title, chooserSeq: 0, chooserHeading: {}, chooserSub: {}, choiceBox,
    content: { contains: box => box === choiceBox }, renderStatus() {}, renderEpisodes() {}, lateEpisodes() {}, rowSkeleton() {},
    manualSearch() {}, markStarted() {}, h: (...args) => ({ ...h(...args), addEventListener() {} }) });
  c.state.admin = admin;
  const part = (start, end) => source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
  vm.runInContext(part('function emptyState(', 'function skeletonCard(') +
    part('  const loadChoices = async', '  const openChooser =') +
    part('  const renderChoices =', '  // Advanced fallback:') + '\nthis.load = loadChoices;', c);
  return { t, c, choiceBox };
}
for (const admin of [true, false]) {
  test('chooser opens on a completed zero-source answer, admin=' + admin, async () => {
    const { c, choiceBox } = chooser(admin);
    c.api = async () => disconnected();
    await c.load(target);
    const text = JSON.stringify(choiceBox);
    assert.equal(choiceBox.props['aria-busy'], 'false');
    assert.match(text, /No sources/);
    assert.doesNotMatch(text, /No exact match|Try again/);
    assert.equal(text.includes('#/connections'), admin);
    if (!admin) assert.match(text, /Ask/);
  });

  test('chooser separates retryable 503 from a completed empty source list, admin=' + admin, async () => {
    const { t, c, choiceBox } = chooser(admin);
    c.api = async path => {
      t.calls.push(path);
      if (t.calls.length === 1) throw Object.assign(new Error('Unavailable'), { status: 503 });
      return disconnected();
    };
    await c.load(target);
    assert.doesNotMatch(JSON.stringify(choiceBox), /No sources|#\/connections/);
    assert.equal(choiceBox.props['aria-busy'], 'false');
    await retryButton(choiceBox).props.onclick();
    assert.match(t.calls[1], /refresh=true/);
    for (const cached of [false, true]) {
      if (cached) await c.load(target);
      const text = JSON.stringify(choiceBox);
      assert.match(text, /No sources/);
      assert.doesNotMatch(text, /No exact match|Try again/);
      assert.equal(text.includes('#/connections'), admin);
      if (!admin) assert.match(text, /Ask/);
      assert.equal(t.calls.length, 2);
    }
  });
}

// The episode row refreshes the exact target and keeps its button while the lookup runs.
test('Check again on the episode row clears the old answer and requests a fresh one', async () => {
  const t = player(() => ({ local: [], downloads: [] }));
  const c = t.context, calls = [], url = '/x?', key = '5:10';
  let release;
  const h = c.h;
  Object.assign(c, {
    sheet: t.sheet, title: t.sheet.title, asked: new Map(), list: {}, content: { contains: () => true }, rowOffer: () => 'none',
    renderEpisodes: () => calls.push('rows'), lateEpisodes: () => calls.push('rows'), renderPrimary: () => calls.push('main'),
    h: (...args) => Object.assign(h(...args), {
      addEventListener(name, fn) { this[name] = fn; }, getAttribute(k) { return this.props[k]; },
      setAttribute(k, v) { this.props[k] = v; }, removeAttribute(k) { delete this.props[k]; },
    }),
    releaseChoices: (title, ep, opts) => new Promise(done => {
      calls.push([title.id, ep.season, ep.episode, opts.refresh, opts.alive(), c.responses.has(url)]);
      release = done;
    }),
  });
  c.responses.set(url, { data: disconnected() });
  const start = source.indexOf('    const episodeAction =');
  vm.runInContext(source.slice(start, source.indexOf('    renderEpisodes = () =>', start)) + '\nthis.action = episodeAction;', c);
  const again = c.action('S5 E10', target, key, url, { hint: 'Unavailable' }).children.at(-1);
  const pending = again.click();
  assert.equal(again.getAttribute('aria-busy'), 'true');
  await again.click();
  release();
  await pending;
  assert.equal(again.getAttribute('aria-busy'), undefined);
  assert.deepEqual(calls, [['tt1', 5, 10, true, true, false], 'main', 'rows']);
});
