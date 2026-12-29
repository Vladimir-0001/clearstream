'use strict';
// Day 44 (docs/HOME-LIBRARY-BUSY.md): Home's "Your library" row when the library read is busy (429). Before, the row
// quietly went; now a member's last answer stays, else the row says the library is busy with Try again.
// Part 1 runs app.js's own readyToWatch in a vm with a small DOM (no browser). Part 2 runs the real web app in Chrome
// (tests/sheet_browser.js); set CS_NO_BROWSER=1 to skip it (as the author did: the desk runs the browser part).
// Run: nice -n 19 node --test tests/d44_home_library_busy.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { launch, chrome, reply } = require('./sheet_browser.js');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
const PATH = '/api/library?page_size=24';
const item = (id, name) => ({ kind: 'movie', mtime: 1, files: [{ id }], title: { kind: 'movie', id: `tt${id}`, title: name, year: '2020' } });
const busy = () => Object.assign(new Error('Too many requests'), { status: 429 });

// ---------- part 1: a small DOM ----------
class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = {}; this.children = []; this.parent = null; this.text = '';
    for (const [k, v] of Object.entries(attrs)) if (v != null) k.startsWith('on') ? (this[k] = v) : (this.attrs[k] = String(v));
    const el = this;
    this.classList = { add: (...c) => { el.attrs.class = [...new Set([...el.classes(), ...c])].join(' '); }, contains: (c) => el.classes().includes(c) };
  }
  classes() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
  matches(sel) { return sel.split(',').some((s) => this.classes().includes(s.trim().slice(1))); }
  get firstElementChild() { return this.children[0] ?? null; }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(''); }
  append(...nodes) { for (const n of nodes.flat()) if (n != null) { if (typeof n === 'string') this.text += n; else { n.remove(); n.parent = this; this.children.push(n); } } }
  replaceChildren(...nodes) { this.children.forEach((c) => { c.parent = null; }); this.children = []; this.text = ''; this.append(...nodes); }
  prepend(n) { n.remove(); n.parent = this; this.children.unshift(n); }
  after(n) { n.remove(); n.parent = this.parent; this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, n); }
  remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  closest(sel) { for (let n = this; n; n = n.parent) if (n.matches(sel)) return n; return null; }
  contains(n) { for (; n; n = n.parent) if (n === this) return true; return false; }
  all(sel) { return this.children.flatMap((c) => [...(c.matches(sel) ? [c] : []), ...c.all(sel)]); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  focus() { doc.activeElement = this; }
  click() { return this.onclick?.(); }
}
const doc = { activeElement: null };

function home({ answer }) {
  const shelves = new El('div', { id: 'home-shelves' });
  // Counts what the row reads and builds, so a test can tell nothing was touched after Home went.
  const seen = { reads: 0, cards: 0 };
  const responses = new (class extends Map { get(k) { seen.reads++; return super.get(k); } })();
  const asked = [];
  let here = true;
  const h = (tag, attrs, ...kids) => { const el = new El(tag, attrs); el.append(...kids); return el; };
  const ctx = vm.createContext({
    Date, Promise, document: doc, responses, h,
    icon: (name) => new El('svg', { 'data-icon': name }),
    $: (sel, root) => root.all(sel)[0] ?? null,
    $$: (sel, root) => root.all(sel),
    routeSignal: () => ({ aborted: false }),
    cachedApi: async (path) => {
      asked.push(path);
      const data = await answer(asked.length);
      responses.set(path, { data, at: Date.now() });
      return data;
    },
    // The real shelf draws rails and arrows; the row's head (h2, See all) and its cards are what this test reads.
    shelf: (label, cards, href) => h('section', { class: 'shelf', 'aria-label': label },
      h('div', { class: 'shelf-head' }, h('h2', {}, label), href ? h('a', { class: 'shelf-link', href }, 'See all') : null), ...cards),
    librarySearchCard: (t) => (seen.cards++, h('div', { class: 'card' }, t.title ?? '')),
    titleCard: (t) => (seen.cards++, Object.assign(h('div', { class: 'card' }, t.title), { _title: t })),
    markOwned() {},
    // The row's draw waits for a press that is down (app.js whenFree, Day 48); none is down here, so it draws at once.
    // Off Home's view (state.view), homeMoved measures nothing: d48_home_keep_tap_browser covers the held case.
    state: { tap: null }, sessionGeneration: 0, performance,
  });
  vm.runInContext(between('function emptyState(', 'function skeletonCard('), ctx);
  // readyRow and readyToWatch, whole, as app.js has them.
  vm.runInContext(between('function readyRow(', '// The first discovery row'), ctx);
  // The app's own whenFree and free, not a stand-in: #1046 made readyToWatch `await free(shelves)`, and this page
  // lacked it (every vm case here went red in CI run 6273, the row never drawn).
  vm.runInContext(between('const cardKey = (c)', "// Day 48 (the desk's c-shift case)"), ctx);
  vm.runInContext(between('function whenFree(', '// Before the session check'), ctx);
  const run = ctx.readyToWatch;
  const current = () => here;
  return {
    shelves, asked, responses, seen,
    leave: () => { here = false; },
    ready: () => run(shelves, current),
    row: () => shelves.all('.shelf-ready')[0] ?? null,
    pending: () => new Promise((r) => setImmediate(r)),
  };
}

test('vm: a 429 with no answer yet says the library is busy, and Try again brings the row', async () => {
  const answers = [busy(), { items: [item(1, 'Arrival'), item(2, 'Kilnfire')] }];
  const t = home({ answer: (n) => (answers[n - 1] instanceof Error ? Promise.reject(answers[n - 1]) : answers[n - 1]) });
  t.shelves.append(new El('section', { class: 'shelf picks' }));
  await t.ready();
  const note = t.row();
  assert.ok(note, 'a row where the library row goes');
  assert.match(note.textContent, /Your library is busy/);
  assert.equal(note.all('.is-error')[0].getAttribute('role'), 'alert', 'said once to a screen reader');
  assert.equal(t.shelves.children.indexOf(note), 1, 'second, after the first row of picks');
  const again = note.all('.btn')[0];
  assert.match(again.textContent, /Try again/);
  again.focus();
  await again.click();
  assert.equal(t.asked.length, 2, 'one press, one ask');
  const row = t.row();
  assert.notEqual(row, note, 'the busy note went');
  assert.equal(row.all('.card').length, 2);
  assert.equal(doc.activeElement, row.all('.shelf-link')[0], 'the focus moved to the row\'s See all, not to the page');
});

test('vm: a 429 after an answer keeps this member\'s last row; nothing more is asked', async () => {
  let n = 0;
  const t = home({ answer: () => (++n === 1 ? { items: [item(1, 'Arrival')] } : Promise.reject(busy())) });
  await t.ready();
  t.shelves.replaceChildren(); // the next Home load redraws its rows
  await t.ready();
  assert.equal(t.row().all('.card').length, 1, 'the row from the last answer');
  assert.ok(!/busy/.test(t.row().textContent));
  assert.equal(t.asked.length, 2);
});

test('vm: another failure stays quiet (Home without the row), as before', async () => {
  const t = home({ answer: () => Promise.reject(Object.assign(new Error('boom'), { status: 500 })) });
  await t.ready();
  assert.equal(t.row(), null);
  assert.equal(t.shelves.children.length, 0);
});

test('vm: an answer that lands after leaving Home draws nothing, and Try again off Home asks nothing', async () => {
  let release;
  const t = home({ answer: (n) => (n === 1 ? Promise.reject(busy()) : new Promise((r) => { release = r; })) });
  await t.ready();
  const again = t.row().all('.btn')[0];
  const late = t.ready();
  await t.pending();
  t.leave();
  release({ items: [item(1, 'Arrival')] });
  await late;
  assert.ok(t.row() && /busy/.test(t.row().textContent), 'the late answer drew nothing');
  await again.click();
  assert.equal(t.asked.length, 2, 'a press off Home asks nothing');
});

// ---------- part 2: the real web app in Chrome ----------
const skip = (process.env.CS_NO_BROWSER && 'CS_NO_BROWSER set') || (!chrome() && 'no Chrome or Chromium');
const PICKS = { hero: null, for_you: [{ kind: 'movie', id: 'tt9', title: 'A Pick', year: '2021' }], explore: [] };
const LIBRARY = { items: [item(1, 'Arrival'), item(2, 'Kilnfire')], total: 2, page: 1, page_size: 24 };

function nas(library) {
  const asked = [];
  let first;
  return {
    asked,
    firstAsk: new Promise((r) => { first = r; }), // Home paints picks before it reads saved titles and asks
    answers: {
      '/api/entertainment/recommendations': PICKS,
      '/api/library?page_size=48': { items: [], total: 0, page: 1, page_size: 48 }, // the hero's fallback (no hero)
      [PATH]: (req) => { asked.push(req.path); first(); return library(asked.length); },
    },
  };
}
const busyNote = () => [...document.querySelectorAll('#view-home .shelf-ready')].map((s) => s.textContent).join('');

test('browser: 429, then Try again shows the row, keeps the focus and logs no error', { skip, timeout: 60000 }, async () => {
  const server = nas((n) => (n === 1 ? reply(429, { detail: 'Too many requests' }) : LIBRARY));
  const b = await launch({ answers: server.answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => /Your library is busy/.test([...document.querySelectorAll('#view-home .shelf-ready')].map((s) => s.textContent).join('')),
      { what: 'the busy note' });
    assert.equal(server.asked.length, 1, 'nothing retried by itself');
    await b.click('#view-home .shelf-ready .btn');
    await b.waitFor(() => document.querySelectorAll('#view-home .shelf-ready .card').length === 2, { what: 'the library row' });
    assert.equal(server.asked.length, 2);
    assert.ok(await b.evaluate(() => !!document.activeElement?.closest('#view-home .shelf-ready')), 'the focus stays in the row');
    assert.ok(!/busy/.test(await b.evaluate(busyNote)));
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('browser: a 500 leaves Home without the row and without a note', { skip, timeout: 60000 }, async () => {
  const server = nas(() => reply(500, { detail: 'boom' }));
  const b = await launch({ answers: server.answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#view-home .picks-refresh'), { what: 'the picks' });
    await new Promise((r) => setTimeout(r, 1000));
    assert.equal(await b.evaluate(() => document.querySelectorAll('#view-home .shelf-ready').length), 0);
    assert.equal(server.asked.length, 1, 'nothing more asked off Home');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('browser: a library answer that lands after leaving Home draws nothing there', { skip, timeout: 60000 }, async () => {
  let release;
  const server = nas(() => new Promise((r) => { release = () => r(LIBRARY); }));
  const b = await launch({ answers: server.answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#view-home .picks-refresh'), { what: 'the picks' });
    await server.firstAsk;
    assert.equal(server.asked.length, 1, 'the library read is out');
    await b.evaluate(() => { location.hash = '#/watchlist'; }); // in-page, as a tap on My List (open() would reload)
    await b.waitFor(() => !document.querySelector('#view-home:not([hidden])'), { what: 'off Home' });
    release();
    await new Promise((r) => setTimeout(r, 1000));
    assert.equal(await b.evaluate(() => document.querySelectorAll('#view-home .shelf-ready').length), 0);
    assert.equal(server.asked.length, 1, 'nothing more asked off Home');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('vm: a 429 that lands after leaving Home (or a member switch) reads no saved answer and builds no cards', async () => {
  let fail;
  const t = home({ answer: (n) => (n === 1 ? { items: [item(1, 'Arrival')] } : new Promise((_, no) => { fail = () => no(busy()); })) });
  await t.ready();
  const before = { ...t.seen }, row = t.row();
  const late = t.ready();
  await t.pending();
  t.leave(); // current() is false: another route, another Home load or another member (its csrf changed)
  fail();
  await late;
  assert.deepEqual(t.seen, before, 'no read of the last answer, no cards built');
  assert.equal(t.row(), row, 'the drawn row stays as it was');
});

test('vm: an answer that lands after leaving Home builds no cards', async () => {
  let release;
  const t = home({ answer: () => new Promise((r) => { release = r; }) });
  const late = t.ready();
  await t.pending();
  t.leave();
  release({ items: [item(1, 'Arrival'), item(2, 'Kilnfire')] });
  await late;
  assert.equal(t.seen.cards, 0);
  assert.equal(t.row(), null);
});

test('vm: a 429 when the last answer had nothing to play still offers Try again', async () => {
  const unplayable = { items: [{ kind: 'movie', mtime: 1, files: [], title: { kind: 'movie', id: 'tt1', title: 'No file' } }] };
  for (const last of [{ items: [] }, unplayable]) {
    let n = 0;
    const t = home({ answer: () => (++n === 1 ? last : n === 2 ? Promise.reject(busy()) : { items: [item(1, 'Arrival')] }) });
    await t.ready();
    assert.equal(t.row(), null, 'an empty library has no row');
    await t.ready();
    assert.match(t.row()?.textContent ?? '', /Your library is busy/);
    await t.row().all('.btn')[0].click();
    assert.equal(t.row().all('.card').length, 1, 'Try again brings the row');
    assert.equal(t.asked.length, 3);
  }
});

test('vm: an answer with nothing to play removes an old row, as before', async () => {
  let n = 0;
  const t = home({ answer: () => (++n === 1 ? { items: [item(1, 'Arrival')] } : { items: [] }) });
  await t.ready();
  assert.ok(t.row());
  await t.ready();
  assert.equal(t.row(), null);
});
