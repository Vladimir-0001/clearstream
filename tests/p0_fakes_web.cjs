// #997 (docs/notes/get-and-play/997-fakes.md): with no change to app.js, a press moves past a fake by itself. The
// server refuses a listed fake with 409 "That copy was a fake." at the add, and shows an unfinished copy listed
// later (a magnet's file list) as dead: phase "error", wait.dead "fake", no stream, as it does wrong colours. Play
// then takes the next copy and plays it. Runs app.js's real pressPlay block in a vm. Every title is invented.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/p0_fakes_web.cjs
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

test('a copy refused as a fake at the add: the next copy plays from the same press', async () => {
  const t = setup({
    releases: choices('A', 'B'), fakes: ['tok-A'],
    availability: (calls) => ({ local: [], downloads: added(calls).includes('tok-B') ? [{ hash: hashOf('tok-B'), phase: 'downloading', progress: 0.02, dlspeed: 2e6, stream: { ready: true, media: { id: 61 } } }] : [] }),
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.deepEqual(t.played, [61]);
  assert.ok(!t.said.some((s) => /[0-9a-f]{40}/i.test(s)), 'nothing about hashes');
});

test('a copy shown dead as a fake after its add: let go, the next copy plays, never the decoy', async () => {
  const t = setup({
    releases: choices('A', 'B'),
    availability: (calls) => {
      const got = added(calls), rows = [];
      if (got.includes('tok-A')) rows.push({ hash: hashOf('tok-A'), phase: 'error', label: 'That copy was a fake', progress: 0.1, dlspeed: 3e6, stream: null, wait: { stage: 'downloading', connected: true, age: 4, dead: 'fake', metadata: true } });
      if (got.includes('tok-B')) rows.push({ hash: hashOf('tok-B'), phase: 'downloading', progress: 0.02, dlspeed: 2e6, stream: { ready: true, media: { id: 62 } } });
      return { local: [], downloads: rows, fakes: got.includes('tok-A') ? [hashOf('tok-A')] : [] };
    },
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.deepEqual(t.played, [62]);
  assert.ok(t.said.some((s) => /that copy was a fake/i.test(s)), t.said.join(' | '));
});
