// Day 2 review-fix (docs/PLAY-NOW.md "Day 2: review fixes"): the web half of the two reviews of the day-2 batch,
// each replayed on the real code. Run: node --test tests/d2_reviewfix.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// 1  "Check again" asks the server to search again (refresh=true), not only past this tab's 5-minute answer;
// 2  focus stays on the sheet's main action when it is redrawn, and the hint under it is a status;
// 5  a copy whose opening is here but which lost to the library file is let go, never left downloading;
// 6  the hand-off plan is used once, so a later Play doesn't open on a stale resume point.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  return source.slice(at, source.indexOf(to, at));
};
const MB = 1024 * 1024;

// ---------- 1: Check again

function lookups(answer) {
  const asked = [];
  const context = vm.createContext({
    responses: new Map(), Date, setTimeout,
    releaseUrl: () => '/api/entertainment/releases/movie/tt0118787?',
    api: async (path) => { asked.push(path); return answer; },
  });
  vm.runInContext(`${between('function startCost(', '// Is the chooser still waiting')}\nthis.releaseChoices = releaseChoices;`, context);
  return { asked, context };
}

test('1. releaseChoices({ refresh }) skips the cached answer and asks the server to search again', async () => {
  const none = { complete: true, sources: 2, errors: [], choices: [] };
  const { asked, context } = lookups(none);
  const title = { kind: 'movie', id: 'tt0118787' };
  await context.releaseChoices(title, null);
  assert.equal(asked.length, 1);
  assert.doesNotMatch(asked[0], /refresh=true/, 'an ordinary lookup never asks for a new fan-out');
  await context.releaseChoices(title, null);
  assert.equal(asked.length, 1, 'the 5-minute answer is reused');
  await context.releaseChoices(title, null, { refresh: true });
  assert.equal(asked.length, 2, 'refresh asks again even with a fresh cached answer');
  assert.match(asked[1], /&play=true&refresh=true$/, 'and the server is told to search again, not answer from its cache');
});

test('1. Check again passes refresh: true (the server rate-limits it: entertainment.refresh_allowed)', () => {
  const primary = between('const renderPrimary = (', '// A damaged copy says so');
  assert.match(primary, /await releaseChoices\(title, target, \{ alive: \(\) => state\.sheet === sheet, refresh: true \}\);/);
});

// ---------- 2: focus when the main action is redrawn

test('2. the redrawn main action keeps the focus there, and the hint is announced', () => {
  const primary = between('const renderPrimary = (', '// A damaged copy says so');
  // Whether focus was in the slot is read before anything is replaced (a disabled Check again may have lost it).
  assert.match(primary, /const hadFocus = refocus === true \|\| primarySlot\.contains\(document\.activeElement\);/);
  // Round 11 area 11: the sheet's one main button is drawn by put(); the slot changes only there.
  assert.ok(primary.indexOf('const hadFocus') < primary.indexOf('put(h('), 'read before the redraw');
  const none = primary.slice(primary.indexOf('none.label), none.choose ? '));
  assert.match(none.slice(0, 400), /if \(hadFocus\) again\.focus\(\{ preventScroll: true \}\);/, '"Not available": focus on Check again');
  assert.match(primary, /content\.contains\(primarySlot\)\) renderPrimary\(true\);/, 'Check again redraws with its focus');
  assert.match(primary, /\), \(\) => pressing\(btn, \(\) => pressPlay\(sheet, target, btn, openChooser, undefined, broke \? \{ skip: \[broke\] \} : null\)\)\);\n\s*if \(hadFocus\) btn\.focus\(/, 'a copy found: Get & play takes it');
  assert.match(between('function renderTitle(', 'const local = h('), /h\("p", \{ class: "play-hint", role: "status", hidden: true \}\)/);
});

// ---------- 5 and 6: pressPlay (the harness of tests/d2_playweb.cjs, with the player's options kept)

function press({ releases, server, avail = { local: [], downloads: [] } }) {
  let clock = 0;
  const later = clockLimit();
  const calls = [], played = [];
  const node = (tag = 'div', props = {}, ...children) => ({ tag, props, children, textContent: '', hidden: !!props?.hidden, handlers: {},
    classList: { add() {}, remove() {} }, replaceChildren(...c) { this.children = c; }, addEventListener(k, fn) { this.handlers[k] = fn; } });
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt0133093', title: { kind: 'movie', id: 'tt0133093', title: 'The Matrix', episodes: [] }, avail, tracked: new Set() };
  const context = vm.createContext({
    URLSearchParams, URL, console: { warn() {} }, navigator: {}, state: { username: 'ana', admin: false, sheet }, responses: new Map(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    fmtSpeed: (n) => `${Math.round(n / 1024)} KB/s`, releaseUrl: () => '/api/entertainment/releases/movie/tt0133093?',
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    localStorage: { getItem: () => '1', setItem() {} }, toast() {}, presentPlayer: (d) => d.showModal(),
    h: node, icon: () => node(), $: (sel) => nodes[sel] ?? null, stopCardPreview() {}, epShort: () => '',
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    localFor: (a) => a?.local?.[0] ?? null, downloadFor: (a) => a?.downloads.find((d) => d.phase !== 'ready') ?? null,
    openPlayer: (item, _opener, _series, opts) => { played.push({ id: item.id, plan: opts?.plan ?? null }); },
    api: async (path, opts = {}) => {
      calls.push(`${opts.method ?? 'GET'} ${path}${opts.json?.torrent_url ? ` ${opts.json.torrent_url}` : ''}`);
      if (path.includes('/releases/')) return releases;
      if (path === '/api/torrents/from-result') return { info_hash: 'a'.repeat(40), joined: false };
      return null;
    },
    refreshAvailability: async (s) => {
      clock += 50;
      s.avail = { local: [], downloads: [], ...server({ clock, calls }) };
    },
  });
  vm.runInContext(between('// ---------- press play ----------', '\nfunction renderTitle('), context);
  return { calls, played, sheet, start: () => context.pressPlay(sheet, null, null) };
}
const library = { media: { id: 78536, size: 1900 * MB }, position: 0, season: null, episodes: [] };
const choices = { complete: true, sources: 1, errors: [], choices: [{ recommended: true, alternates: [],
  release: { title: 'The.Matrix.1999.1080p.BrRip.x264-A', provider: 'catalog_index', torrent_url: 'tok-A', availability: { level: 'good' }, member_label: 'Full HD 1080p' } }] };

test('5. a copy whose opening arrived as the film reached the library is let go (kept, paused), not left downloading', async () => {
  // Someone else's copy finished first (the library has the film); this press's copy A had just got its opening.
  // Before, A was skipped by the "only copies still coming" rule and kept downloading a second copy of the film.
  const a = 'a'.repeat(40);
  const t = press({ releases: choices, server: ({ clock }) => clock < 5000
    ? { downloads: [{ hash: a, phase: 'downloading', progress: 0.01, dlspeed: 30 * MB, stream: { media: { id: 9 }, fraction: 0.004, ready: false }, wait: { stage: 'downloading', connected: true, age: 4 } }] }
    : { local: [library], downloads: [{ hash: a, phase: 'downloading', progress: 0.3, dlspeed: 30 * MB, stream: { media: { id: 9 }, fraction: 0.3, ready: true }, wait: { stage: 'downloading', connected: true, age: 6 } }] } });
  await t.start();
  assert.deepEqual(t.played.map((p) => p.id), [78536], 'the library file plays');
  assert.deepEqual(t.calls.filter((c) => /\/(cancel|keep)$/.test(c)), [`POST /api/torrents/${a}/keep`], 'paused and kept for 30 min, its data intact');
});

test('5. a finished copy and one missing from the answer are left alone when the library has the film', async () => {
  const a = 'a'.repeat(40);
  for (const last of [{ hash: a, phase: 'ready', progress: 1, dlspeed: 0, stream: null, wait: { stage: 'done', age: 5 } }, null]) {
    const t = press({ releases: choices, server: ({ clock }) => clock < 5000
      ? { downloads: [{ hash: a, phase: 'downloading', progress: 0.4, dlspeed: 30 * MB, stream: { media: { id: 9 }, fraction: 0.004, ready: false }, wait: { stage: 'downloading', connected: true, age: 4 } }] }
      : { local: [library], downloads: last ? [last] : [] } });
    await t.start();
    assert.deepEqual(t.played.map((p) => p.id), [78536]);
    assert.deepEqual(t.calls.filter((c) => /\/(cancel|keep)$/.test(c)), [], last ? 'the winner' : 'nothing says it lost');
  }
});

test('6. the hand-off plan is used once: a later Play from the same sheet asks the player for its own', async () => {
  const plan = { info: { mode: 'direct' }, progress: { position: 1200 } };
  const t = press({ releases: choices, server: () => ({}), avail: { local: [library], downloads: [], plans: { 78536: plan } } });
  await t.start();
  assert.deepEqual(t.played[0], { id: 78536, plan }, 'the ready answer’s plan opens the player');
  assert.equal(t.sheet.avail.plans, undefined);
  await t.start(); // back from the player, Play again on the same sheet: the file plays without a new ask
  assert.deepEqual(t.played[1], { id: 78536, plan: null }, 'not the resume point from 20 minutes ago');
});
