// Day 20 review fixes, server and security (docs/STREAMING.md "Day 20: review fixes").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d20_reviewfix_server.cjs
// P  Get & play when a member's magnet copy meets PT-68's cap (429, "You have 30 downloads still looking for their
//    details…"): it said "Your sources couldn't hand over the copy just now", which wasn't true. It now says the
//    cap's words, with Try again. A .torrent copy (no cap) is still tried and plays from the same press (the family's
//    path).
// S  Get missing episodes: a row past the cap waited for nothing and showed "Too many requests"; it now says the
//    server's words, waits the Retry-After (Close usable meanwhile) and adds the row again. Closing stops the adds.
// Both run app.js's real code in a vm: P on tests/d19_web.cjs's pressPlay fakes, S on openCompletionPlan.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};
const flush = async () => { for (let i = 0; i < 40; i++) await new Promise(setImmediate); };
const CAP = (n) => `You have ${n} downloads still looking for their details. Try again once one has started.`;
const capped = (n) => Object.assign(new Error('Too many requests. Try again in a moment.'), { status: 429, detail: CAP(n), retryAfter: 60 });

// ---------- P: pressPlay (fakes as in tests/d19_web.cjs)

const block = slice('// ---------- press play ----------', '\nfunction renderTitle(');
const release = (title, extra = {}) => ({ title, provider: 'catalog_index', torrent_url: `tok-${title}`, availability: { level: 'good' }, ...extra });
const magnet = (title) => release(title, { torrent_url: null, magnet_url: `magnet:?xt=urn:btih:${'c'.repeat(40)}&dn=${title}` });
const choices = (...cards) => ({ complete: true, sources: 1, choices: cards.map((r, i) => ({ recommended: !i, release: r, alternates: [] })) });
const hashOf = (r) => ({ A: 'a', B: 'b', C: 'c' }[r.title] ?? 'f').repeat(40);
const node = (tag = 'div', props = {}, ...children) => ({
  tag, props, children, textContent: '', handlers: {}, classList: { add() {}, remove() {} },
  replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
  showModal() { this.open = true; }, close() { this.open = false; this.handlers.close?.(); }, remove() {},
});

function setup({ releases, availability, capping = [] }) {
  const calls = [], played = [];
  let clock = 0;
  const later = clockLimit();
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null };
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
      if (path.includes('/releases/')) return releases;
      if (path === '/api/torrents/from-result') {
        const title = opts.json.title;
        calls.push(title);
        if (capping.includes(title)) throw capped(30); // the server's 429 for a member's magnet past the cap
        return { info_hash: hashOf({ title }), joined: false };
      }
      return null;
    },
  });
  vm.runInContext(block, context);
  context.rightsAcknowledged = async () => true;
  context.rightsRemembered = () => true;
  return { context, calls, played, sheet };
}
const words = (t) => {
  const body = t.context.$('#player-slot').children[0].children.at(-1);
  return { text: body.children[0].children[0], buttons: body.children.slice(1).map((b) => b.children[0]) };
};
const nothing = () => ({ local: [], downloads: [] });

test('P: a magnet copy past the cap says the cap\'s words, not "couldn\'t hand over", and keeps Try again', async () => {
  const t = setup({ releases: choices(magnet('A')), availability: nothing, capping: ['A'] });
  await t.context.pressPlay(t.sheet, null, null, () => {});
  assert.deepEqual(t.calls, ['A']);
  assert.deepEqual(t.played, []);
  const { text, buttons } = words(t);
  assert.equal(text, CAP(30), 'was "Your sources couldn’t hand over the copy just now. Try again in a moment."');
  assert.ok(buttons.includes('Try again'), 'a place comes free when one of them starts');
});

test('P (family path): past the cap, the next copy (a .torrent link, no cap) plays from the same press', async () => {
  const t = setup({
    releases: choices(magnet('A'), release('B')),
    availability: (calls) => ({ local: [], downloads: calls.includes('B') ? [{ hash: hashOf({ title: 'B' }), phase: 'downloading', progress: 0.02, dlspeed: 2e6, stream: { ready: true, media: { id: 61 } } }] : [] }),
    capping: ['A'],
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(t.calls, ['A', 'B']);
  assert.deepEqual(t.played, [61]);
});

// ---------- S: openCompletionPlan's adds

// addRelease moved next to Play's own add (day 27b: Play's add carries `play`), so it is taken from there.
// Day 37 lean (docs/FRONTEND-PERFORMANCE.md "Day 37: #550 payback"): the dialog is completion.js's, and app.js's helpers
// come with its call; here they are the context's globals, as they were when it was app.js's.
const COMPLETION = fs.readFileSync('app/static/completion.js', 'utf8');
const dialogBlock = COMPLETION.slice(COMPLETION.indexOf('export default async function openCompletionPlan('))
  .replace(/^export default async function openCompletionPlan\(\{[^}]*\}, /, 'async function openCompletionPlan(');
assert.ok(dialogBlock.startsWith('async function openCompletionPlan(title, '), 'completion.js keeps its call shape');
const sheetBlock = dialogBlock + slice('function addRelease(', '\nfunction playCandidates(')
  + slice('function plural(', '// A season pack'); // day 29 lean: the page's count helper

function sheetSetup({ rows: count, cap }) {
  const timers = [], adds = [], requests = [], nodes = [], events = new Map();
  let waiting = 0; // the server's count of this member's magnets still waiting for their details
  const inputs = [], buttons = [];
  const el = (tag = 'div', props = {}, ...children) => {
    const n = {
      tag, props, children: children.flat().filter((c) => c != null), textContent: '', listeners: {},
      checked: !!props.checked, disabled: !!props.disabled, open: false,
      append(...c) { this.children.push(...c); }, replaceChildren(...c) { this.children = c; }, remove() {},
      addEventListener(name, fn, opts) { (this.listeners[name] ??= []).push({ fn, once: !!opts?.once }); },
      dispatch(name, e = {}) { const l = this.listeners[name] ?? []; this.listeners[name] = l.filter((x) => !x.once); l.forEach((x) => x.fn(e)); },
      showModal() { this.open = true; }, close() { if (!this.open) return; this.open = false; this.dispatch('close'); },
      focus() {},
    };
    if (typeof children[0] === 'string' && children.length === 1) n.textContent = children[0];
    nodes.push(n);
    if (tag === 'input') inputs.push(n);
    if (tag === 'button') buttons.push(n);
    return n;
  };
  const entries = Array.from({ length: count }, (_, i) => ({
    episodes: [{ season: 1, episode: i + 1 }],
    release: { provider: 'local_index', torrent_url: null, magnet_url: `magnet:?xt=urn:btih:${String(i).padStart(40, '0')}`, title: `Show.S01E${i + 1}`, kind: 'episode', seasons: [1], size_bytes: 1, availability: { label: 'Fast' } },
  }));
  const state = { admin: false, view: 'title', sheet: null };
  const context = vm.createContext({
    state, console, Promise, Set, Math, Number, Array, String,
    history: { state: {}, pushState(s) { this.state = s; }, back() { this.state = {}; } },
    addEventListener: (n, fn) => events.set(n, fn), removeEventListener: (n) => events.delete(n),
    document: { body: { append() {} } },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    h: el, icon: () => el('span'), fmtBytes: (n) => `${n} B`, memberLabel: () => '1080p', epShort: (s, e) => `S${s}E${e}`,
    refreshAvailability() {}, loadLibrary() {},
    api: async (path, opts = {}) => {
      requests.push(path);
      if (path.includes('/plan')) return { downloads: entries, missing: count, covered: count, size: count, note: '', notes: [], unresolved: [], errors: [] };
      if (path.endsWith('/episodes')) return { episodes: entries.map((e) => ({ ...e.episodes[0], status: 'missing' })) };
      if (path === '/api/torrents/from-result') {
        if (waiting >= cap) throw capped(waiting);
        waiting++;
        adds.push(opts.json.title);
        return { info_hash: String(adds.length).padStart(40, '0') };
      }
      throw new Error(`unexpected ${path}`);
    },
  });
  vm.runInContext(`${sheetBlock}\nglobalThis.openCompletionPlan = openCompletionPlan;`, context);
  return {
    context, timers, adds, inputs, buttons, requests, nodes, events,
    arrive() { waiting = 0; }, // the magnets' details came in: their places are free
    async fire() { const due = timers.splice(0); due.forEach((t) => t.fn()); await flush(); },
  };
}

async function openAndSubmit(t) {
  t.context.openCompletionPlan({ id: 1, title: 'Show' }, 1, null);
  await flush();
  const rights = t.inputs.at(-1);
  rights.checked = true;
  rights.dispatch('change');
  const submit = t.buttons.find((b) => b.listeners.click);
  submit.dispatch('click');
  await flush();
  return { submit, close: t.buttons[0] }; // the sheet's first button is Close
}

const status = (t, i) => {
  // Each row's status is the last <small role=status> of its label: found through the row checkboxes' labels.
  const smalls = [];
  const walk = (n) => { if (!n || typeof n !== 'object') return; if (n.tag === 'small' && n.props?.role === 'status') smalls.push(n); (n.children ?? []).forEach(walk); };
  walk(t.root);
  return smalls[i]?.textContent;
};

test('S: a 13-episode season past a cap of 10 waits the Retry-After, says the server\'s words, then adds every row', async () => {
  const t = sheetSetup({ rows: 13, cap: 10 });
  let root = null;
  t.context.document.body.append = (d) => { root = d; };
  const { submit, close } = await openAndSubmit(t);
  t.root = root;
  assert.deepEqual(t.adds.length, 10, 'ten in, the eleventh met the 429');
  assert.equal(status(t, 10), `${CAP(10)} Trying again in 60 s…`, 'the server\'s words, not "Too many requests"');
  assert.equal(t.timers.length, 1);
  assert.equal(t.timers[0].ms, 60000, 'the Retry-After');
  assert.equal(close.disabled, false, 'Close works while it waits');
  t.arrive();
  await t.fire();
  assert.equal(t.adds.length, 13, 'rows 11-13 added after the wait (was: "Too many requests" on each, no retry)');
  assert.equal(status(t, 12), 'Added to downloads');
  assert.equal(submit.textContent, 'Downloads added');
  assert.equal(close.disabled, false);
});

test('S: closing while it waits stops the adds; a cap that stays full says its words after three waits', async () => {
  let t = sheetSetup({ rows: 13, cap: 10 });
  let root = null;
  t.context.document.body.append = (d) => { root = d; };
  let { close } = await openAndSubmit(t);
  t.root = root;
  assert.equal(t.adds.length, 10);
  close.props.onclick(); // the viewer presses Close while it waits
  assert.equal(root.open, false);
  await flush();
  t.arrive();
  await t.fire();
  assert.equal(t.adds.length, 10, 'closed: nothing more is added unseen');
  // Never a free place: three waits, then the row says the cap's words and Retry is offered.
  t = sheetSetup({ rows: 11, cap: 10 });
  t.context.document.body.append = (d) => { root = d; };
  ({ close } = await openAndSubmit(t));
  t.root = root;
  for (let i = 0; i < 3; i++) await t.fire();
  assert.equal(t.timers.length, 0, 'at most three waits');
  assert.equal(status(t, 10), CAP(10));
  assert.equal(t.adds.length, 10);
});


test('S: bulk scope is deliberate; choosing a season or whole show only reviews, and Back cancels before lookup', async () => {
  for (const [value, suffix] of [['2', '?season=2'], ['all', '']]) {
    const t = sheetSetup({ rows: 2, cap: 10 });
    t.context.openCompletionPlan({ id: 1, title: 'Show', episodes: [{ season: 1 }, { season: 2 }] }, 1, null, true);
    await flush();
    assert.deepEqual(t.requests, [], 'opening scope choice makes no source request');
    const scope = t.nodes.find(n => n.tag === 'select');
    const review = t.buttons.find(n => n.textContent === 'Review downloads');
    assert.equal(review.disabled, true, 'no implicit whole-show or season selection');
    scope.value = value; scope.dispatch('change'); review.dispatch('click');
    await flush();
    assert.deepEqual(t.requests, ['/api/library/series/1/plan' + suffix]);
    assert.deepEqual(t.adds, [], 'reviewing does not consent or download');
    assert.equal(t.inputs.at(-1).checked, false, 'rights remain an explicit choice');
  }
  const t = sheetSetup({ rows: 2, cap: 10 });
  let focus = 0;
  const pending = t.context.openCompletionPlan({ id: 1, title: 'Show', episodes: [{ season: 1 }] }, 1, { focus() { focus++; } }, true);
  t.events.get('popstate')();
  await pending;
  assert.deepEqual(t.requests, []);
  assert.equal(focus, 1, 'Back restores the opener');
  assert.equal(t.events.has('popstate'), false, 'no stale Back listener');
});
