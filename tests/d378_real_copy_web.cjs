// #378 part 2 (docs/notes/get-and-play/real-copy.md "Endings"): "No real copy yet." only with proof. Every switched-on
// source answered (the server's `answered`) AND there was no copy (`ending: "no_real_copy"`), or every copy was refused
// for a named safety reason: the add's fake 409, or dead with `wait.not_real` (a fake, a copy far shorter than the film).
// Any other ending keeps its own words. Runs app.js's real pressPlay block in a vm; the harness is p0_fakes_web.cjs's.
// Every title is invented. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d378_real_copy_web.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const start = source.indexOf('// ---------- press play ----------'), end = source.indexOf('\nfunction renderTitle(', start);
assert.ok(start >= 0 && end > start, 'the press play block');
const block = source.slice(start, end);

const FAKE = 'That copy was a fake.';
const IN_USE = 'Files with these names are already in the downloads folder. Only an administrator can add a torrent over them.';
const release = (title) => ({ title, provider: 'catalog_index', torrent_url: `tok-${title}`, availability: { level: 'good' } });
const choices = (...titles) => ({ complete: true, sources: 1, choices: titles.map((t, i) => ({ recommended: !i, release: release(t), alternates: [] })) });
const hashOf = (url) => ({ 'tok-A': 'a', 'tok-B': 'b', 'tok-C': 'c' }[url] ?? 'f').repeat(40);

function setup({ releases, fakes = [], refusing = [], availability = () => ({ local: [], downloads: [] }) }) {
  const calls = [], played = [], said = [];
  // Every text a node shows is kept, so the words said on the way (the caption) can be read after the press.
  const node = (tag = 'div', props = {}, ...children) => {
    let text = '';
    return {
      tag, props, children, handlers: {}, classList: { add() {}, remove() {} },
      get textContent() { return text; }, set textContent(v) { text = v; said.push(String(v)); },
      replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
      showModal() { this.open = true; }, close() { this.open = false; this.handlers.close?.(); }, remove() {},
    };
  };
  let clock = 0;
  const later = clockLimit();
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null, admin: false };
  const context = vm.createContext({
    state, URLSearchParams, navigator: {}, toast() {}, console: { warn() {} },
    presentPlayer: (d) => d.showModal(),
    document: { hidden: false, body: { append() {} } },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms; later(fn, clock); return 0; },
    localStorage: { getItem: () => '1', setItem() {} },
    responses: new Map(),
    releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    epShort: (s, e) => `S${s} · E${e}`, fmtSpeed: (n) => `${n} B/s`,
    h: node, icon: () => node(),
    $: (sel) => nodes[sel] ?? null,
    stopCardPreview() {},
    openPlayer: (item) => { played.push(item.id); },
    localFor: (avail) => avail?.local[0] ?? null,
    downloadFor: (avail) => avail?.downloads[0] ?? null,
    refreshAvailability: async (s) => { s.avail = availability(calls); },
    api: async (path, opts = {}) => {
      calls.push(`${opts.method ?? 'GET'} ${path}${opts.json?.torrent_url ? ` ${opts.json.torrent_url}` : ''}`);
      if (path.includes('/releases/')) return releases;
      if (path === '/api/torrents/from-result') {
        // app/routers/torrents.py _refuse_fake: 409 with fakes.REFUSED; ApiError keeps `detail`.
        if (fakes.includes(opts.json.torrent_url)) throw Object.assign(new Error(FAKE), { status: 409, detail: FAKE });
        if (refusing.includes(opts.json.torrent_url)) throw Object.assign(new Error(IN_USE), { status: 409, detail: IN_USE });
        return { info_hash: hashOf(opts.json.torrent_url), joined: false };
      }
      return null;
    },
  });
  vm.runInContext(block, context);
  context.rightsAcknowledged = async () => true;
  context.rightsRemembered = () => true;
  return { context, calls, played, sheet, said };
}
const added = (calls) => calls.filter((c) => c.startsWith('POST /api/torrents/from-result')).map((c) => c.split(' ').pop());


// Every string the player slot shows, in order.
const shown = (t) => {
  const out = [];
  const walk = (n) => { if (typeof n === 'string') out.push(n); else if (n && n.children) n.children.forEach(walk); };
  walk(t.context.$('#player-slot'));
  return out;
};
const NO_REAL = 'No real copy yet.';
const answered = (r, extra = {}) => ({ ...r, answered: true, queries: [{ error: null }], errors: [], ...extra });
const dead = (url, why) => ({ hash: hashOf(url), phase: 'error', label: 'That copy is much shorter than the film', progress: 0.1, dlspeed: 3e6, stream: null, wait: { stage: 'downloading', connected: true, age: 4, dead: why, not_real: true, metadata: true } });

test('every source answered and nothing was found: "No real copy yet."', async () => {
  const t = setup({ releases: answered({ complete: true, sources: 2, choices: [], packs: [] }, { ending: 'no_real_copy' }) });
  await t.context.pressPlay(t.sheet, null, null);
  assert.equal(shown(t)[0], NO_REAL, shown(t).join(' | '));
  assert.deepEqual(added(t.calls), []);
});

test('a source still out or failed keeps its own words, never "No real copy yet."', async () => {
  const t = setup({ releases: { complete: true, sources: 2, choices: [], packs: [], answered: false, ending: null,
    queries: [{ error: 'timed out' }, { error: null }], errors: [{ provider: 'Jackett', message: 'timed out' }] } });
  await t.context.pressPlay(t.sheet, null, null);
  assert.equal(shown(t)[0], 'Couldn’t get a copy just now.');
  assert.ok(!shown(t).includes(NO_REAL));
});

test('every copy refused as a fake at the add: "No real copy yet." (before: "Already in the downloads folder.")', async () => {
  const t = setup({ releases: answered(choices('A', 'B')), fakes: ['tok-A', 'tok-B'] });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.equal(shown(t)[0], NO_REAL, shown(t).join(' | '));
  assert.ok(!shown(t).some((s) => /downloads folder|already there/.test(s)));
});

test('fakes at the add while a source never answered: no proof, so not "No real copy yet."', async () => {
  const t = setup({ releases: { ...choices('A'), answered: false }, fakes: ['tok-A'] });
  await t.context.pressPlay(t.sheet, null, null);
  assert.ok(!shown(t).includes(NO_REAL), shown(t).join(' | '));
  assert.ok(!shown(t).some((s) => /downloads folder|already there/.test(s)), 'a fake is never a name already in use');
});

test('one fake and one name in use: mixed reasons keep their words', async () => {
  const t = setup({ releases: answered(choices('A', 'B')), fakes: ['tok-A'], refusing: ['tok-B'] });
  await t.context.pressPlay(t.sheet, null, null);
  assert.ok(!shown(t).includes(NO_REAL), shown(t).join(' | '));
});

test('a copy far shorter than the film, then a fake: "No real copy yet."', async () => {
  const t = setup({
    releases: answered(choices('A', 'B')), fakes: ['tok-B'],
    availability: (calls) => ({ local: [], downloads: added(calls).includes('tok-A') ? [dead('tok-A', 'too_short')] : [] }),
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.equal(shown(t)[0], NO_REAL, shown(t).join(' | '));
});

test('a short copy and a copy nobody shares: "No working copy found." as before', async () => {
  const t = setup({
    releases: answered(choices('A', 'B')),
    availability: (calls) => {
      const got = added(calls), rows = [];
      if (got.includes('tok-A')) rows.push(dead('tok-A', 'too_short'));
      if (got.includes('tok-B')) rows.push({ hash: hashOf('tok-B'), phase: 'error', label: 'x', progress: 0, dlspeed: 0, stream: null, wait: { stage: 'metadata', connected: false, age: 99, dead: 'no_peers', dead_after: 60 } });
      return { local: [], downloads: rows };
    },
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.equal(shown(t)[0], 'No working copy found.', shown(t).join(' | '));
});

test('#1284 r1 B1: with no source at all, "No sources are connected yet." (never "No real copy yet.")', async () => {
  const t = setup({ releases: { complete: true, sources: 0, choices: [], packs: [], answered: true, ending: 'no_real_copy' } });
  await t.context.pressPlay(t.sheet, null, null);
  assert.equal(shown(t)[0], 'No sources are connected yet.', shown(t).join(' | '));
});

test('nothing at all: the Details never talk of fakes; copies hidden as unsafe: they do', async () => {
  const none = setup({ releases: answered({ complete: true, sources: 1, choices: [], packs: [] }, { ending: 'no_real_copy' }) });
  await none.context.pressPlay(none.sheet, null, null);
  assert.equal(shown(none)[0], NO_REAL);
  assert.ok(!shown(none).some((s) => /fake/.test(s)), shown(none).join(' | '));
  const hidden = setup({ releases: answered({ complete: true, sources: 1, choices: [], packs: [], unsafe: { 'program-file': 2 } }, { ending: 'no_real_copy' }) });
  await hidden.context.pressPlay(hidden.sheet, null, null);
  assert.ok(shown(hidden).some((s) => /fake or not the whole film/.test(s)), shown(hidden).join(' | '));
});

test('#1284 r2: three fakes tried and copies left untried: never "No real copy yet."', async () => {
  const five = answered({ complete: true, sources: 1, choices: ['A', 'B', 'C', 'D', 'E'].map((t, i) => ({ recommended: !i, release: release(t), alternates: [] })) });
  const t = setup({ releases: five, fakes: ['tok-A', 'tok-B', 'tok-C'] });
  await t.context.pressPlay(t.sheet, null, null);
  assert.ok(added(t.calls).length < 5, `the press stopped with copies left: ${added(t.calls)}`);
  assert.ok(!shown(t).includes(NO_REAL), shown(t).join(' | '));
  // #1284 r3 (desk N2), fails on 31120abc3: "Couldn't get a copy just now." blamed the sources for the fakes
  assert.ok(shown(t).includes('No working copy found.'), shown(t).join(' | '));
  assert.ok(!shown(t).join(' ').includes('couldn’t hand over'), shown(t).join(' | '));
});

test('#1284 r2: fakes tried while the public sources were never asked (answered false): never "No real copy yet."', async () => {
  const t = setup({ releases: { ...choices('A', 'B'), answered: false, more: 'available' }, fakes: ['tok-A', 'tok-B'] });
  await t.context.pressPlay(t.sheet, null, null);
  assert.ok(!shown(t).includes(NO_REAL), shown(t).join(' | '));
  assert.ok(shown(t).includes('No working copy found.'), shown(t).join(' | '));
});
