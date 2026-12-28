// One-press Play: which copy it picks, when it asks about rights, and when it swaps. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));

const release = (title, level = 'good', extra = {}) => ({ title, provider: 'catalog_index', torrent_url: `tok-${title}`, availability: { level }, ...extra });
// Ranked as the server ranks them (`play_rank`, releases.group, day 27b): the Recommended copy first, then as given.
const choices = (...cards) => {
  let n = 1;
  for (const c of cards) for (const r of [c.release, ...(c.alternates ?? [])]) r.play_rank ??= c.recommended && r === c.release ? 0 : n++;
  return { complete: true, sources: 1, choices: cards };
};
const hashOf = url => ({ 'tok-A': 'a', 'tok-Adup': 'a', 'tok-B': 'b', 'tok-A2': 'c', 'tok-A3': 'd', 'tok-C': 'e' }[url] ?? 'f').repeat(40);
const node = (tag = 'div', props = {}, ...children) => ({
  tag, props, children, checked: !!props?.checked, textContent: '', handlers: {}, classList: { add() {}, remove() {} },
  replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
  showModal() { this.open = true; }, close() { this.open = false; this.handlers.close?.(); }, remove() {},
});

// `away(path, ms)`: true while the NAS can't be reached (day 23 review, S3): that ask fails with no answer (status 0),
// availability's too (refreshAvailability then keeps the last answer and sets `failed`, as app.js's does).
function setup({ releases, availability, rightsAnswer = true, stored = {}, failing = [], flakyReleases = 0, joins = [], away = () => false, admin = false }) {
  const calls = [], played = [], asked = [], forms = [];
  let clock = 0;
  const later = clockLimit();
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null, admin };
  const context = vm.createContext({
    state, URLSearchParams, navigator: {}, toast() {}, console: { warn() {} },
    presentPlayer: dialog => dialog.showModal(),
    // The one-time question: record it, then answer it like the viewer would.
    document: { hidden: false, body: { append: dialog => {
      const form = dialog.children[0];
      asked.push(form.children[0].children[0]);
      forms.push(form);
      Promise.resolve().then(() => rightsAnswer ? form.handlers.submit({ preventDefault() {} }) : dialog.close());
    } } },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms; later(fn, clock); return 0; },
    localStorage: { getItem: k => stored[k] ?? null, setItem: (k, v) => { stored[k] = v; } },
    responses: new Map(),
    releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    epShort: (s, e) => `S${s} · E${e}`, fmtSpeed: n => `${n} B/s`,
    h: node, icon: () => node(),
    $: sel => nodes[sel] ?? null,
    stopCardPreview() {},
    openPlayer: item => { played.push(item.id); },
    localFor: (avail) => avail?.local[0] ?? null,
    downloadFor: (avail) => avail?.downloads[0] ?? null,
    refreshAvailability: async s => {
      if (away('availability', clock)) { s.failed = true; return; }
      s.avail = availability(calls);
      s.failed = false;
    },
    api: async (path, opts = {}) => {
      calls.push(`${opts.method ?? 'GET'} ${path}${opts.json?.torrent_url ? ` ${opts.json.torrent_url}` : ''}`); // asked, answered or not
      if (away(path, clock)) throw Object.assign(new Error("Can't reach the NAS."), { status: 0 });
      if (path.includes('/releases/')) {
        if (flakyReleases-- > 0) throw Object.assign(new Error("Can't reach the NAS."), { status: 0 });
        return releases;
      }
      if (path === '/api/torrents/from-result') {
        if (failing.includes(opts.json.torrent_url)) throw Object.assign(new Error('Indexer returned HTTP 502'), { status: 502 });
        return { info_hash: hashOf(opts.json.torrent_url), joined: joins.includes(opts.json.torrent_url) };
      }
      return null;
    },
  });
  // The VM has no module loader. Run the real free-film fetch against the same fake API.
  const free = fs.readFileSync('app/static/free.js', 'utf8').replaceAll('export ', '');
  context.freeFilms = vm.runInContext('(() => {' + free + '\nreturn { fetchFree }; })()', context);
  vm.runInContext(block.replace('import("/static/free.js")', 'freeFilms'), context);
  return { context, calls, played, asked, forms, sheet, dialog, stored, advance: ms => (clock += ms), now: () => clock, nodes };
}
const added = calls => calls.filter(c => c.startsWith('POST /api/torrents/from-result')).map(c => c.split(' ').pop());

test('library copies play at once with no searches or questions', async () => {
  const t = setup({ releases: choices(), availability: () => ({ local: [], downloads: [] }) });
  t.sheet.avail.local = [{ media: { id: 7 } }];
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.played, [7]);
  assert.deepEqual(t.calls, []);
  assert.deepEqual(t.asked, []);
});

test('a new title fetches the recommended copy and plays when its start arrives', async () => {
  const ready = { local: [], downloads: [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.02, stream: { ready: true, media: { id: 9 } } }] };
  const t = setup({
    releases: choices({ recommended: false, release: release('A2'), alternates: [] }, { recommended: true, release: release('A'), alternates: [release('A3')] }),
    availability: () => ready,
  });
  await t.context.pressPlay(t.sheet, null, null);
  // One copy only (live audit 2026-11-17: two raced, so every unplanned Play doubled its downloads).
  assert.deepEqual(added(t.calls), ['tok-A']);
  assert.deepEqual(t.played, [9]);
  assert.ok(!t.calls.some(c => c.endsWith('/cancel')), 'nothing was started only to be thrown away');
  assert.deepEqual(t.asked, ['Before your first new title']);
  assert.ok(!t.calls.includes('PUT /api/ready-ahead'), 'the ready-ahead opt-in starts unticked: nothing is turned on unasked');
  // The answer is remembered for this account on this device.
  t.sheet.avail = { local: [], downloads: [] };
  const again = setup({ releases: choices({ recommended: true, release: release('A'), alternates: [] }), availability: () => ready, stored: t.stored });
  await again.context.pressPlay(again.sheet, null, null);
  assert.deepEqual(again.asked, []);
});

test('declining the rights question starts nothing', async () => {
  const t = setup({ releases: choices({ recommended: true, release: release('A'), alternates: [] }), availability: () => ({ local: [], downloads: [] }), rightsAnswer: false });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.calls, []);
  assert.equal(t.dialog.open, false);
});

test('unshared copies are never chosen', () => {
  const t = setup({ releases: choices(), availability: () => ({}) });
  const data = choices({ recommended: true, release: release('dead', 'none'), alternates: [release('alive', 'slow')] });
  assert.deepEqual(Array.from(t.context.playCandidates(data), r => r.title), ['alive']);
});

test('a copy nobody sends is swapped once for the next best and removed', async () => {
  const stuck = { hash: 'a'.repeat(40), phase: 'stalled', progress: 0, stream: null };
  const good = { hash: 'b'.repeat(40), phase: 'downloading', progress: 0.03, stream: { ready: true, media: { id: 11 } } };
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }),
    availability: calls => ({ local: [], downloads: [added(calls).includes('tok-B') ? good : stuck] }),
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.ok(t.calls.includes(`POST /api/torrents/${'a'.repeat(40)}/cancel`));
  assert.deepEqual(t.played, [11]);
});

test('a copy too slow to start is kept, and the next best is started alongside it after 45 s', async () => {
  // docs/PLAY-NOW.md "Stuck, queued and slow copies": a slow but moving copy is never deleted with its data (user
  // team: at 40 KB/s each copy was deleted every 47 s and the next began from zero).
  const slow = digest => ({ hash: digest, phase: 'downloading', progress: 0.02, dlspeed: 16 * 1024, stream: { ready: false } });
  let cancelledEarly = false;
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }, { recommended: false, release: release('C'), alternates: [] }),
    availability: calls => {
      cancelledEarly ||= calls.includes(`POST /api/torrents/${hashOf('tok-A')}/cancel`);
      return { local: [], downloads: added(calls).map(u => u === 'tok-B'
        ? { hash: hashOf(u), phase: 'downloading', progress: 0.01, dlspeed: 3e6, stream: { ready: true, media: { id: 31 } } }
        : slow(hashOf(u))) };
    },
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.deepEqual(t.played, [31]);
  assert.ok(!cancelledEarly, 'the slow copy kept downloading until another one played');
  // Once copy 2 plays, copy 1 is a duplicate: it is cancelled then.
  assert.ok(t.calls.includes(`POST /api/torrents/${hashOf('tok-A')}/cancel`));
});

test('copies come in the server’s order (play_rank), not by size: a well-shared partner before a small dud', () => {
  // Day 27b (production's re-measure, getplay-d27b): the page sorted by start cost and size itself, so a held 4 MB/s
  // copy got a 1-seeder partner (6 of 23). The order is now the server's (releases._play_key, tested in Python).
  const t = setup({ releases: choices(), availability: () => ({}) });
  const r = (title, rank, size) => release(title, 'good', { quality: { resolution: 1080 }, compat: { level: 'browser' }, size_bytes: size, play_rank: rank });
  const data = choices(
    { recommended: false, release: r('dud', 2, 1e9), alternates: [r('shared', 1, 3e9)] },
    { recommended: true, release: r('rec', 0, 4e9), alternates: [r('last', 3, 5e8)] },
  );
  // Before: ['rec', 'last', 'dud', 'shared'] (smaller first).
  assert.deepEqual(Array.from(t.context.playCandidates(data), x => x.title), ['rec', 'shared', 'dud', 'last']);
});

test('closing the player stops waiting', async () => {
  let polls = 0;
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }),
    availability: () => { if (++polls === 2) t.dialog.close(); return { local: [], downloads: [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.01, stream: { ready: false } }] }; },
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.equal(polls, 2);
  assert.deepEqual(t.played, []);
  // Closed before any picture: what this press started stops. It has data (1 %), so it is paused and kept for a
  // later Play (POST /keep), not cancelled with its data (docs/PLAY-NOW.md "Stuck, queued and slow copies").
  assert.ok(t.calls.includes(`POST /api/torrents/${'a'.repeat(40)}/keep`));
  assert.ok(!t.calls.some(c => c.endsWith('/cancel')));
});

test('a fetched-ahead opening is resumed and plays at once', async () => {
  const primed = { hash: 'c'.repeat(40), phase: 'paused', primed: true, progress: 0.05, stream: { ready: true, media: { id: 21 } } };
  const t = setup({ releases: choices(), availability: () => ({ local: [], downloads: [primed] }) });
  t.sheet.avail = { local: [], downloads: [primed] };
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.played, [21]);
  assert.deepEqual(t.calls, [`POST /api/torrents/${'c'.repeat(40)}/resume`]);
  assert.deepEqual(t.asked, []);
});

test('a copy the source cannot hand over is skipped, and a dropped lookup is retried', async () => {
  const ready = calls => ({ local: [], downloads: added(calls).filter(u => u !== 'tok-A').map(u => ({ hash: hashOf(u), phase: 'downloading', progress: 0.02, dlspeed: 2e6, stream: { ready: true, media: { id: 41 } } })) });
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }, { recommended: false, release: release('C'), alternates: [] }),
    availability: ready, failing: ['tok-A'], flakyReleases: 1,
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']); // A failed, so B is started in its place
  assert.deepEqual(t.played, [41]);
  assert.equal(t.calls.filter(c => c.includes('/releases/')).length, 2); // one failed, one retried
});

test('when no copy can be started Play says so instead of waiting', async () => {
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }),
    availability: () => ({ local: [], downloads: [] }), failing: ['tok-A'],
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.played, []);
  const body = t.context.$('#player-slot').children[0].children.at(-1);
  // Texts pass (batch 6): one short line; what failed sits behind "Details".
  assert.equal(body.children[0].children[0], 'Couldn’t get a copy just now.');
  assert.equal(body.children[1].props.class, 'prep-more');
  assert.match(body.children[1].children[1].children[0], /couldn’t hand over the copy/); // honest status: what failed
});

test('a copy naming another year (maybe a remake) is never picked by Play', () => {
  const t = setup({ releases: choices(), availability: () => ({}) });
  const data = choices({ recommended: true, release: release('remake', 'fast', { confidence: { level: 'id', year_differs: true } }), alternates: [release('original', 'good')] });
  assert.deepEqual(Array.from(t.context.playCandidates(data), r => r.title), ['original']);
});

test('two listings of the same torrent are one copy, not two', async () => {
  const ready = calls => ({ local: [], downloads: added(calls).includes('tok-B') ? [{ hash: 'b'.repeat(40), phase: 'downloading', progress: 0.02, dlspeed: 2e6, stream: { ready: true, media: { id: 51 } } }] : [] });
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] },
      { recommended: false, release: release('Adup', 'good', { size_bytes: 1 }), alternates: [] },
      { recommended: false, release: release('B', 'good', { size_bytes: 2 }), alternates: [] }),
    availability: ready,
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-Adup', 'tok-B']); // the duplicate did not count as the second copy
  assert.deepEqual(t.played, [51]);
});

test('a joined download (e.g. the torrent a library film came from) is never cancelled', async () => {
  // Seen in continuity tests: Play joined the owner's torrent and its race cleanup deleted the file.
  let polls = 0;
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }),
    availability: () => { if (++polls === 2) t.dialog.close(); return { local: [], downloads: [] }; },
    joins: ['tok-A'],
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.ok(!t.calls.some(c => c.includes(`${'a'.repeat(40)}/cancel`)), 'the joined download is left alone');
  assert.deepEqual(added(t.calls), ['tok-A'], 'the joined download is the one copy: no second is started');
});

test('day 31: a fresh copy never plays the copy that couldn’t: the pack it came from, joined again, is given up at once', async () => {
  // docs/PLAY-NOW.md "Day 31: a copy that can't play": the library copy came out of a season pack still in the
  // downloads, so the best copy Play finds is that very pack (joined), whose file for the episode is the broken one.
  const pack = { hash: 'a'.repeat(40), phase: 'ready', progress: 1, stream: { ready: true, media: { id: 7 } } };
  const good = { hash: 'b'.repeat(40), phase: 'downloading', progress: 0.03, stream: { ready: true, media: { id: 11 } } };
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }),
    availability: calls => ({ local: [], downloads: added(calls).includes('tok-B') ? [pack, good] : [pack] }),
    joins: ['tok-A'],
  });
  t.context.state.bad = new Set([7]); // freshCopy: the player couldn't play media 7
  t.context.FRESH_WORDS = 'That copy won’t play. Getting a fresh one…'; // (beside openPlayer in app.js)
  await t.context.pressPlay(t.sheet, null, null, null, null, { at: 0 });
  assert.deepEqual(t.played, [11], 'the next copy plays, never the broken file (before: [7], the same dead end)');
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.ok(t.now() < 45000, `given up at once, not after PLAY_SWAP_AFTER (${t.now()} ms)`);
  assert.ok(!t.calls.some(c => c.includes(`${'a'.repeat(40)}/cancel`)), 'the pack (a library copy\'s) is left alone');
});

test('when the library check fails, Play does not fetch anything', async () => {
  const t = setup({ releases: choices({ recommended: true, release: release('A'), alternates: [] }), availability: () => null });
  t.sheet.avail = null; t.sheet.failed = true;
  t.context.refreshAvailability = async s => { s.failed = true; };
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), []);
});

test('when every source fails, Play says they are not answering and offers Try again', async () => {
  const outage = { complete: true, sources: 2, choices: [], packs: [], queries: [{ error: 'timed out' }, { error: 'HTTP 502' }],
    errors: [{ provider: 'Jackett', message: 'timed out' }, { provider: 'Prowlarr', message: 'HTTP 502' }] };
  // Lead (#1138): "sources" means nothing to a member who isn't the administrator; they get the plain line, the
  // reason behind Details. The administrator keeps the exact line.
  // Desk (#1138 r1): the administrator's Details only said "Try again later." beside the Try again button, so
  // there is none.
  for (const [admin, caption, detail] of [[true, 'Your sources aren’t answering.', null],
    [false, 'Couldn’t get a copy just now.', 'Your sources aren’t answering. Try again later.']]) {
    const t = setup({ releases: outage, availability: () => ({ local: [], downloads: [] }), admin });
    await t.context.pressPlay(t.sheet, null, null);
    const body = t.context.$('#player-slot').children[0].children.at(-1);
    assert.equal(body.children[0].children[0], caption, `admin: ${admin}`);
    const more = body.children.find(k => k?.props?.class === 'prep-more');
    assert.equal(more?.children[1].children[0] ?? null, detail, 'behind Details');
    assert.equal(body.children.at(-1)?.children.at(-1), 'Try again');
  }
});

test('when some sources fail and the rest answer without it, Play says so plainly and offers Try again', async () => {
  const partial = { complete: true, sources: 2, choices: [], packs: [], queries: [{ error: 'timed out' }, { error: null }],
    errors: [{ provider: 'Jackett', message: 'timed out' }] };
  // Lead (#1138): the administrator keeps the exact line; a member gets the plain one, the reason behind Details.
  for (const [admin, caption, detail] of [[true, 'Some sources aren’t answering.', null],
    [false, 'Couldn’t get a copy just now.', 'Some sources aren’t answering. Try again in a moment.']]) {
    const t = setup({ releases: partial, availability: () => ({ local: [], downloads: [] }), admin });
    await t.context.pressPlay(t.sheet, null, null);
    const body = t.context.$('#player-slot').children[0].children.at(-1);
    assert.equal(body.children[0].children[0], caption, `admin: ${admin}`);
    const more = body.children.find(k => k?.props?.class === 'prep-more');
    assert.equal(more?.children[1].children[0] ?? null, detail, 'behind Details');
    assert.equal(body.children.at(-1)?.children.at(-1), 'Try again');
  }
});

test('when sources answer without it, Play says no source can supply it, with no Try again', async () => {
  const none = { complete: true, sources: 1, choices: [], packs: [], queries: [{ error: null }], errors: [] };
  const t = setup({ releases: none, availability: () => ({ local: [], downloads: [] }) });
  await t.context.pressPlay(t.sheet, null, null);
  const body = t.context.$('#player-slot').children[0].children.at(-1);
  // Plain words, not torrent ones ("sharing", "seeding"): live audit round 2.
  assert.equal(body.children[0].children[0], 'Not available right now.');
  assert.match(body.children[1].children[1].children[0], /None of your sources can supply this one right now/, 'behind Details');
  assert.equal(body.children.length, 2); // Details, no Try again, and no null printed as text in its place
});

test('the quick library-only answer is never enough to start a fetch: Play waits for the full one', async () => {
  const downloading = { local: [], downloads: [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.3, stream: { ready: true, media: { id: 5 } } }] };
  const t = setup({ releases: choices({ recommended: true, release: release('A'), alternates: [] }), availability: () => downloading });
  t.sheet.avail = { local: [], downloads: [], partial: true };
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), []); // the download already under way plays; no second copy
  assert.deepEqual(t.played, [5]);
});

test('the failure panel never prints "null" for a button it leaves out', async () => {
  // Seen live: replaceChildren(null) puts the text "null" on the page.
  const none = { complete: true, sources: 1, choices: [], packs: [], queries: [{ error: null }], errors: [] };
  const t = setup({ releases: none, availability: () => ({ local: [], downloads: [] }) });
  await t.context.pressPlay(t.sheet, null, null, () => {});
  const body = t.context.$('#player-slot').children[0].children.at(-1);
  assert.ok(body.children.every(c => c !== null && c !== undefined && c !== false));
  assert.equal(body.children.at(-1).children.at(-1), 'Choose a version');
});

test('at most two copies download at a time, even when every copy crawls, and crawling ones are kept', async () => {
  const crawl = digest => ({ hash: digest, phase: 'downloading', progress: 0.01, dlspeed: 8 * 1024, stream: { ready: false } });
  let polls = 0, most = 0;
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [release('A2'), release('A3')] }, { recommended: false, release: release('B'), alternates: [] }),
    availability: calls => {
      const live = added(calls).filter(u => !calls.some(c => c.startsWith(`POST /api/torrents/${hashOf(u)}/`)));
      most = Math.max(most, live.length);
      if (++polls === 200) t.dialog.close();
      return { local: [], downloads: live.map(u => crawl(hashOf(u))) };
    },
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.equal(most, 2); // a slow copy gets one more alongside it, never more (live audit 2026-11-17: racing doubled)
  // Day 27b (production press 29): the copy alongside crawls too, so the third copy takes the slower one's place.
  assert.equal(added(t.calls).length, 3);
  assert.ok(!t.calls.some(c => c.endsWith('/cancel')), 'moving copies are never deleted with their data');
});

test('a confident local answer makes the rights question the one confirm, with another version one click away', async () => {
  // docs/LOCAL-INDEX.md: the question names what Get & play will fetch, in member words, never the release name.
  const data = { ...choices({ recommended: true, release: release('A', 'fast', { member_label: 'Full HD 1080p · Blu-ray' }), alternates: [] }), confident: true };
  const t = setup({ releases: data, availability: () => ({ local: [], downloads: [] }), rightsAnswer: false });
  t.context.responses.set('/api/entertainment/releases/movie/tt1?', { data, at: 0 });
  const chosen = [];
  const play = t.context.pressPlay(t.sheet, null, null, target => chosen.push(target));
  await new Promise(setImmediate);
  const form = t.forms[0];
  const offer = form.children.find(c => c?.props?.class === 'rights-offer');
  assert.deepEqual([offer.children[0].children[0], offer.children[1]], ['You’ll get: ', 'Full HD 1080p · Blu-ray']);
  assert.equal(form.children.at(-1).children.at(-1).children[0], 'I have the right: Get & play');
  offer.children[2][1].props.onclick(); // "Choose another version", on its own line
  assert.equal(offer.children[2][1].children[0], 'Choose another version');
  await play;
  assert.deepEqual(chosen, [null]);
  assert.deepEqual(added(t.calls), []); // choosing another version starts nothing
});

test('without a confident answer the rights question stays as it was', async () => {
  const t = setup({ releases: choices({ recommended: true, release: release('A'), alternates: [] }), availability: () => ({ local: [], downloads: [] }), rightsAnswer: false });
  await t.context.pressPlay(t.sheet, null, null, () => {});
  assert.ok(!t.forms[0].children.some(c => c?.props?.class === 'rights-offer'));
  // Day 20, U20-10: the button names the press the viewer made (Get & play), confident version or not.
  assert.equal(t.forms[0].children.at(-1).children.at(-1).children[0], 'I have the right: Get & play');
  assert.match(t.forms[0].children[1].children[0], /when you press Get & play\./);
});

// ---------- Day 23 review (S3, as Android's GetPlayRun; docs/PLAY-NOW.md "Day 23 review fixes: web"): a NAS or Wi-Fi
// drop during a slow wait. Before, the swap rules ran on the last answer while availability failed: copy 1 was let go
// at 45 s (its cancel failing too), and each add then failed with no answer and counted as tried, so all 3 copies were
// spent in a second and the wait ended "No working copy found", which wasn't true.
const stalled = (u) => ({ hash: hashOf(u), phase: 'downloading', progress: 0, dlspeed: 0, stream: { ready: false }, wait: { stage: 'metadata', connected: false, age: 10 } });
const readyCopy = (u, id) => ({ hash: hashOf(u), phase: 'downloading', progress: 0.05, dlspeed: 2e6, stream: { ready: true, media: { id } } });
const threeCopies = () => choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }, { recommended: false, release: release('C'), alternates: [] });
const captionOf = (root) => {
  if (!root || typeof root !== 'object') return null;
  if (root.props?.class === 'prep-caption') return root.textContent || root.children?.[0] || '';
  for (const kid of root.children ?? []) { const found = captionOf(kid); if (found !== null) return found; }
  return null;
};
const AWAY = 'Can’t reach your library right now. Asking again…';

test('S3. a 60 s NAS drop during a slow wait gives up on no copy: the away words, then copy 1 plays (before: "No working copy found")', async () => {
  const said = [];
  let asks = 0;
  const t = setup({
    releases: threeCopies(),
    availability: (calls) => ({ local: [], downloads: added(calls).map((u) => (u === 'tok-A' && t.now() >= 80000 ? readyCopy(u, 41) : stalled(u))) }),
    away: (path, ms) => {
      const off = ms >= 10000 && ms < 70000;
      if (off && path === 'availability') { asks += 1; said.push(captionOf(t.nodes['#player-slot'])); }
      return off;
    },
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.played, [41], `copy 1 played (${captionOf(t.nodes['#player-slot'])})`);
  assert.deepEqual(added(t.calls), ['tok-A'], 'no other copy started on the stale answer');
  assert.ok(!t.calls.some((c) => /\/(cancel|keep)$/.test(c)), `nothing cancelled or kept (${t.calls.filter((c) => /cancel|keep/.test(c))})`);
  assert.ok(said.slice(1).every((s) => s === AWAY), `the away words while it lasts (${[...new Set(said)]})`);
  assert.ok(asks >= 30, `asked again about every 1–2 s (${asks})`);
});

test('S3. the time the NAS was away isn\'t a copy\'s 45 s: copy 2 starts after copy 1\'s own 45 s seen, not at the first answer back', async () => {
  const adds = [];
  const t = setup({
    releases: threeCopies(),
    availability: (calls) => ({ local: [], downloads: added(calls).map((u) => (u === 'tok-B' ? readyCopy(u, 42) : stalled(u))) }),
    away: (path, ms) => {
      if (path === '/api/torrents/from-result') adds.push(ms);
      return ms >= 10000 && ms < 70000;
    },
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.deepEqual(t.played, [42]);
  assert.ok(adds[1] >= 100000, `copy 2 at ${adds[1]} ms: copy 1 seen 10 s before the drop and 35 s after it (before: 70 s, the first answer back)`);
});

test('S3. an add the NAS didn\'t answer isn\'t a tried copy: the same copy is asked again 2 s later (before: copy 2 instead)', async () => {
  const adds = [];
  const t = setup({
    releases: threeCopies(),
    availability: (calls) => ({ local: [], downloads: added(calls).map((u) => (u === 'tok-A' ? readyCopy(u, 43) : stalled(u))) }),
    away: (path, ms) => path === '/api/torrents/from-result' && adds.push(ms) === 1,
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-A']);
  assert.ok(adds[1] - adds[0] >= 2000, `asked again ${adds[1] - adds[0]} ms later`);
  assert.deepEqual(t.played, [43]);
});

test('a cancelled free film cannot take over a second Play while its library lookup lands', async () => {
  const t = setup({});
  t.sheet.avail.free = { id: 'tt1', state: 'available', size: 200000000, licence: 'CC BY' };
  let answer, poll;
  t.context.api = async path => {
    if (path === '/api/free/tt1/fetch') return { state: 'ready' };
    assert.equal(path, '/api/entertainment/availability/movie/tt1?library=true');
    return new Promise(resolve => { answer = resolve; });
  };
  const first = t.context.pressPlay(t.sheet, null, null);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(typeof answer, 'function');
  t.dialog.close();
  const next = t.context.state.sheet = {
    ...t.sheet, key: 'movie/tt2', title: { ...t.sheet.title, id: 'tt2', title: 'Second' },
    avail: { local: [], downloads: [{ hash: 'b'.repeat(40), phase: 'downloading', progress: .1,
      stream: { ready: false, media: { id: 10 } } }] },
  };
  t.context.refreshAvailability = () => new Promise(resolve => { poll = resolve; });
  const second = t.context.pressPlay(next, null, null);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(t.nodes['#player-title'].textContent, 'Second');
  assert.equal(typeof poll, 'function');
  answer({ local: [{ media: { id: 9 } }] });
  await first;
  assert.deepEqual(t.played, [], 'the first library answer cannot open media 9');
  next.avail = { local: [{ media: { id: 10 } }], downloads: [] };
  poll();
  await second;
  assert.deepEqual(t.played, [10]);
});

test('a current free-film lookup hands its library copy and waiting picture to Play', async () => {
  const t = setup({});
  t.sheet.title.backdrop = '/art/first';
  t.sheet.avail.free = { id: 'tt1', state: 'available', size: 200000000, licence: 'CC BY' };
  const calls = [];
  t.context.api = async path => {
    calls.push(path);
    return path.endsWith('/fetch') ? { state: 'ready' } : { local: [{ media: { id: 9 } }] };
  };
  t.context.openPlayer = (media, opener, series, { art }) => t.played.push([media.id, art]);
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(calls, ['/api/free/tt1/fetch', '/api/entertainment/availability/movie/tt1?library=true']);
  assert.deepEqual(t.played, [[9, '/art/first']]);
});

test('a free-film module from before rollout returns a ready flag and still opens its library copy', async () => {
  const t = setup({});
  t.sheet.avail.free = { id: 'tt1', state: 'available' };
  t.context.freeFilms = { fetchFree: async () => true };
  const calls = [];
  t.context.api = async path => {
    calls.push(path);
    return { local: [{ media: { id: 9 } }] };
  };
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(calls, ['/api/entertainment/availability/movie/tt1?library=true']);
  assert.deepEqual(t.played, [9]);
});

// Bugfinder #280: "Get another copy" (freshCopy) passes the failed copies' library paths as `skip`; the server leaves
// their releases out and says how many (`skipped`). The lookup carries them, and with nothing else left the words
// say so in a few words, not "None of your sources…".
test('#280: a fresh copy asks without the failed one, and says so when no other copy exists', async () => {
  const left = { complete: true, sources: 1, choices: [], packs: [], queries: [{ error: null }], errors: [], skipped: 1 };
  const t = setup({ releases: left, availability: () => ({ local: [], downloads: [] }) });
  t.context.FRESH_WORDS = 'That copy won’t play. Getting a fresh one…';
  await t.context.pressPlay(t.sheet, null, null, undefined, undefined, { at: 60, skip: ['Movies/Film.2010/Film.2010.mkv'] });
  assert.ok(t.calls.some(c => c.includes('/releases/') && c.includes('&skip=Movies%2FFilm.2010%2FFilm.2010.mkv')), t.calls.join('\n'));
  const body = t.context.$('#player-slot').children[0].children.at(-1);
  assert.match(body.children[0].children[0], /^No other copy found right now\.$/);
});

test('#280 guard: a plain press sends no skip, and a skipped answer with copies left picks from those', async () => {
  const t = setup({ releases: { ...choices({ recommended: true, release: release('B'), alternates: [] }), skipped: 1 }, availability: () => ({ local: [], downloads: [] }) });
  await t.context.pressPlay(t.sheet, null, null);
  assert.ok(!t.calls.some(c => c.includes('skip=')));
  assert.deepEqual(added(t.calls), ['tok-B']);
});

test('#280 r1 nit: a skipped answer with a season pack left is not "No other copy found"', async () => {
  const left = { complete: true, sources: 1, choices: [], packs: [{ title: 'Show.S01.1080p', seeders: 9 }], queries: [{ error: null }], errors: [], skipped: 1 };
  const t = setup({ releases: left, availability: () => ({ local: [], downloads: [] }) });
  t.context.FRESH_WORDS = 'That copy won’t play. Getting a fresh one…';
  await t.context.pressPlay(t.sheet, null, null, undefined, undefined, { at: 60, skip: ['Movies/Film.2010/Film.2010.mkv'] });
  const body = t.context.$('#player-slot').children[0].children.at(-1);
  assert.doesNotMatch(String(body.children[0].children[0]), /^No other copy found right now\.$/);
});
