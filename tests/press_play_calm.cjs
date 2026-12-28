// #1127 (docs/UI.md "The wait's 8 s line"): the Get & play wait's calm/trouble split as drawn, on press_play.cjs's harness
// (copied here so each file stands alone). Run: node --test tests/press_play_calm.cjs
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
  tag, props, children, checked: !!props?.checked, textContent: children.length === 1 && typeof children[0] === 'string' ? children[0] : '', handlers: {}, classList: { add() {}, remove() {} },
  replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
  showModal() { this.open = true; }, close() { this.open = false; this.handlers.close?.(); }, remove() {},
});

// `away(path, ms)`: true while the NAS can't be reached (day 23 review, S3): that ask fails with no answer (status 0),
// availability's too (refreshAvailability then keeps the last answer and sets `failed`, as app.js's does).
function setup({ releases, availability, rightsAnswer = true, stored = {}, failing = [], flakyReleases = 0, joins = [], away = () => false }) {
  const calls = [], played = [], asked = [], forms = [];
  let clock = 0;
  const later = clockLimit();
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null };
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

const stalled = (u) => ({ hash: hashOf(u), phase: 'downloading', progress: 0, dlspeed: 0, stream: { ready: false }, wait: { stage: 'metadata', connected: false, age: 10 } });
const readyCopy = (u, id) => ({ hash: hashOf(u), phase: 'downloading', progress: 0.05, dlspeed: 2e6, stream: { ready: true, media: { id } } });
const threeCopies = () => choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }, { recommended: false, release: release('C'), alternates: [] });
const AWAY = 'Can’t reach your library right now. Asking again…';

// #1127 review should-fix: the wait's calm/trouble split as drawn. A calm step (a wait going as it should) hides the
// trouble words and goes to the 8 s line (`.prep-slow`, its "…" dropped) and behind Details (`.prep-step`); an
// unmarked step is trouble, words at once, with the 8 s line empty. The free film's fetch is calm (free.js).
const byClass = (root, cls) => {
  if (!root || typeof root !== 'object') return null;
  if (root.props?.class === cls) return root;
  for (const kid of root.children ?? []) { const found = byClass(kid, cls); if (found) return found; }
  return null;
};
const drawn = (root) => {
  const seen = byClass(root, 'prep-caption prep-seen'), fold = byClass(root, 'prep-more');
  return {
    trouble: (seen.hidden ?? seen.props.hidden) ? '' : seen.textContent,
    slow: byClass(root, 'prep-slow').textContent,
    step: byClass(root, 'prep-step').textContent,
    fold: !(fold.hidden ?? fold.props.hidden),
  };
};

test('#1127: a free film being fetched is a calm wait: no trouble words, its step on the 8 s line and behind Details', async () => {
  const t = setup({});
  t.sheet.avail.free = { id: 'tt1', state: 'available', size: 200000000, licence: 'CC BY' };
  const seen = [];
  t.context.api = async (path) => {
    if (path === '/api/free/tt1/fetch') return { state: 'fetching', pct: 40 };
    if (path === '/api/free/tt1') { seen.push(drawn(t.nodes['#player-slot'])); return { state: 'ready' }; }
    return { local: [{ media: { id: 9 } }] };
  };
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.played, [9]);
  assert.deepEqual(seen, [{ trouble: '', slow: 'Getting the film from the Internet Archive',
    step: 'Getting the film from the Internet Archive…', fold: true }]);
});

test('#1127: a going wait is calm (the 8 s line), the NAS away is trouble (words at once, the 8 s line empty)', async () => {
  const said = [];
  const t = setup({
    releases: threeCopies(),
    availability: (calls) => {
      said.push(drawn(t.nodes['#player-slot']));
      return { local: [], downloads: added(calls).map((u) => (t.now() >= 30000 ? readyCopy(u, 41) : stalled(u))) };
    },
    away: (path, ms) => path === 'availability' && ms >= 10000 && ms < 20000 && (said.push(drawn(t.nodes['#player-slot'])), true),
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.played, [41]);
  const calm = said.filter((d) => !d.trouble), trouble = said.filter((d) => d.trouble);
  assert.ok(calm.length && trouble.length, `both kinds drawn (${JSON.stringify([...new Set(said.map((d) => JSON.stringify(d)))])})`);
  for (const d of calm) {
    assert.ok(d.slow && d.step && d.fold, `calm: the step on the 8 s line and behind Details (${JSON.stringify(d)})`);
    assert.equal(d.slow, d.step.replace(/…$/, ''));
  }
  for (const d of trouble) assert.deepEqual({ slow: d.slow, step: d.step }, { slow: '', step: '' }, `trouble: words only (${JSON.stringify(d)})`);
  assert.ok(trouble.some((d) => d.trouble === AWAY), `the away words as trouble (${[...new Set(trouble.map((d) => d.trouble))]})`);
});
