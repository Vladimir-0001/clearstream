'use strict';
// Bugfinder #274 (docs/UI.md, "New in your library"): a person back after a while sees on Home what arrived since
// their last visit, films and shows mixed newest first, as the TV's row. Only when something is new; no badge, no
// counter; gone once seen (the next visit). Runs app.js's own readyToWatch in a vm with a small DOM (no browser).
// Run: nice -n 19 node --test tests/home_new_since_visit.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
const HOUR = 3600;
const T0 = 1_900_000_000; // seconds: the clock of the first visit
// A library group as /api/library answers it (synthetic names only).
const group = (id, kind, mtime, extra = {}) => ({ kind, mtime, files: [{ id }], resume: null,
  title: { kind, id: `tt${id}`, title: `Title ${id}`, year: '2020' }, ...extra });

class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = {}; this.children = []; this.parent = null; this.text = '';
    for (const [k, v] of Object.entries(attrs)) if (v != null) this.attrs[k] = String(v);
    const el = this;
    this.classList = { add: (...c) => { el.attrs.class = [...new Set([...el.classes(), ...c])].join(' '); }, contains: (c) => el.classes().includes(c) };
  }
  classes() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
  matches(sel) { return sel.split(',').some((s) => this.classes().includes(s.trim().slice(1))); }
  get firstElementChild() { return this.children[0] ?? null; }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(''); }
  append(...nodes) { for (const n of nodes.flat()) if (n != null) { if (typeof n === 'string') this.text += n; else { n.remove(); n.parent = this; this.children.push(n); } } }
  prepend(n) { n.remove(); n.parent = this; this.children.unshift(n); }
  after(n) { n.remove(); n.parent = this.parent; this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, n); }
  before(n) { n.remove(); n.parent = this.parent; this.parent.children.splice(this.parent.children.indexOf(this), 0, n); }
  remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  closest(sel) { for (let n = this; n; n = n.parent) if (n.matches(sel)) return n; return null; }
  contains(n) { for (; n; n = n.parent) if (n === this) return true; return false; }
  all(sel) { return this.children.flatMap((c) => [...(c.matches(sel) ? [c] : []), ...c.all(sel)]); }
  focus() { doc.activeElement = this; }
}
const doc = { activeElement: null };

// One device: its storage outlives page loads (a new `page` is a reload in the same tab, which keeps sessionStorage;
// `newTab` starts a tab with none); the clock is the test's.
function device({ storageOff = false } = {}) {
  const store = new Map();
  const clock = { now: T0 * 1000 };
  const storage = (map) => (storageOff
    ? { getItem() { throw new Error('off'); }, setItem() { throw new Error('off'); } }
    : { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => map.set(k, String(v)) });
  const localStorage = storage(store);
  let sessionStorage = storage(new Map());
  return {
    store, clock, localStorage,
    page: (user) => page(user, { clock, localStorage, sessionStorage }),
    newTab() { sessionStorage = storage(new Map()); },
  };
}
function page(user, { clock, localStorage, sessionStorage }) {
  const h = (tag, attrs, ...kids) => { const el = new El(tag, attrs); el.append(...kids); return el; };
  const newShelf = { _shown: [] }; // Home's New episodes row (loadNewEpisodes): what it lists
  const FakeDate = class extends Date { static now() { return clock.now; } };
  const ctx = vm.createContext({
    Date: FakeDate, Promise, Math, Number, String, Set, JSON, document: doc, h, localStorage, sessionStorage, responses: new Map(),
    $: (sel, root) => (sel === '#new-shelf' ? newShelf : root.all(sel)[0] ?? null),
    $$: (sel, root) => root.all(sel),
    routeSignal: () => ({ aborted: false }),
    shelf: (label, cards, href) => h('section', { class: 'shelf', 'aria-label': label },
      h('div', { class: 'shelf-head' }, h('h2', {}, label), href ? h('a', { class: 'shelf-link', href }, 'See all') : null), ...cards),
    librarySearchCard: (t) => h('div', { class: 'card' }, t.name ?? ''),
    titleCard: (t) => Object.assign(h('div', { class: 'card' }, t.title, t.ribbon ? h('span', { class: 'ribbon' }, t.ribbon) : null), { _title: t }),
    markOwned() {}, free: async () => {}, report() {},
    state: { username: user },
  });
  vm.runInContext(between('function readyRow(', '// The first discovery row'), ctx);
  const home = async (items, shelves = null) => { // the same `shelves` again: Home redrawn in place
    if (!shelves) {
      shelves = new El('div', { id: 'home-shelves' });
      shelves.append(new El('section', { class: 'shelf picks' }));
    }
    ctx.cachedApi = async () => ({ items });
    await ctx.readyToWatch(shelves, () => true);
    const row = (cls) => shelves.all(cls)[0] ?? null;
    const names = (el) => (el ? el.all('.card').map((c) => c.children[0] ?? c.text).map((x) => (typeof x === 'string' ? x : x.text)) : null);
    return {
      shelves, since: row('.shelf-since'), ready: row('.shelf-ready'),
      sinceNames: names(row('.shelf-since')), readyNames: names(row('.shelf-ready')),
      order: shelves.children.map((c) => c.attrs['aria-label'] ?? c.attrs.class),
    };
  };
  return { home, newShelf };
}
const LIB = [group(1, 'movie', T0 - 2 * HOUR), group(2, 'series', T0 - 3 * HOUR), group(3, 'movie', T0 - 50 * HOUR)];

test('a first visit draws no new row; it only sets the mark', async () => {
  const d = device();
  const home = await d.page('sbx-member').home(LIB);
  assert.equal(home.since, null, 'no New in your library on a first visit');
  assert.ok(home.ready, 'Your library as before');
  assert.equal(d.store.get('clearstream.library-since.sbx-member'), String(T0 - 2 * HOUR), 'the mark is the newest arrival');
});

test('back after a while: what arrived since, films and shows mixed newest first, before Your library, once', async () => {
  const d = device();
  await d.page('sbx-member').home(LIB);
  // A day later, a film and a show arrived; the page was reloaded (a new visit).
  d.clock.now += 24 * HOUR * 1000;
  const now = d.clock.now / 1000;
  const later = [group(10, 'movie', now - HOUR), group(11, 'series', now - 2 * HOUR), ...LIB];
  const p = d.page('sbx-member');
  const home = await p.home(later);
  assert.ok(home.since, 'the New in your library row');
  assert.deepEqual(home.sinceNames, ['Title 10', 'Title 11'], 'newest first, film and show mixed');
  assert.deepEqual(home.order, ['shelf picks', 'New in your library', 'Your library'], 'right before Your library');
  assert.ok(!home.readyNames.includes('Title 10') && !home.readyNames.includes('Title 11'), 'not a second time in Your library');
  // No badge, no counter: the heading is the words alone, and the cards carry no ribbon.
  assert.equal(home.since.all('.shelf-head')[0].textContent, 'New in your library');
  assert.equal(home.since.all('.ribbon').length, 0, 'no ribbon on the new cards');
  assert.doesNotMatch(home.since.textContent, /\d+ new|\(\d+\)/, 'no counter');
  // The same visit: Home again a few minutes later keeps the row.
  d.clock.now += 5 * 60 * 1000;
  assert.deepEqual((await p.home(later)).sinceNames, ['Title 10', 'Title 11'], 'the row stays through this visit');
  // The next visit (30 min later, or a new tab): it was seen, so it is gone.
  d.clock.now += 31 * 60 * 1000;
  assert.equal((await p.home(later)).since, null, 'gone once seen (30 min on)');
  assert.equal((await d.page('sbx-member').home(later)).since, null, 'gone once seen (a reload 30 min on)');
  d.newTab();
  assert.equal((await d.page('sbx-member').home(later)).since, null, 'gone once seen (a new tab)');
});

test('a reload in the same tab keeps the visit (iOS drops a page left in the background)', async () => {
  // Review of #1120 r1: the row was gone 2 minutes later after a reload, before the person tapped anything.
  const d = device();
  await d.page('sbx-member').home(LIB);
  d.clock.now += 24 * HOUR * 1000;
  const now = d.clock.now / 1000;
  const later = [group(60, 'movie', now - HOUR), ...LIB];
  assert.deepEqual((await d.page('sbx-member').home(later)).sinceNames, ['Title 60']);
  d.clock.now += 2 * 60 * 1000; // back from another app: the page reloads
  assert.deepEqual((await d.page('sbx-member').home(later)).sinceNames, ['Title 60'], 'still there after a reload');
  d.clock.now += 29 * 60 * 1000; // 31 min after this visit's first Home
  assert.equal((await d.page('sbx-member').home(later)).since, null, 'the visit still ends 30 min on');
  // Another account in the same tab gets its own visit, and back again starts a new one (the mark moved).
  await d.page('sbx-admin').home(later);
  assert.equal((await d.page('sbx-member').home(later)).since, null);
});

test('a title this account played after it arrived is not new', async () => {
  // Review of #1120 r1: a film fetched with Get & play and watched to the end showed as "New" the next day.
  const d = device();
  await d.page('sbx-member').home(LIB);
  d.clock.now += 24 * HOUR * 1000;
  const now = d.clock.now / 1000;
  const later = [
    group(50, 'movie', now - 3 * HOUR, { files: [{ id: 50, played_at: now - 2 * HOUR }] }), // watched to the end
    group(51, 'series', now - 4 * HOUR, { files: [{ id: 51, played_at: T0 - 5 * HOUR }, { id: 52, played_at: 0 }] }), // an older episode played, a new one arrived
    ...LIB];
  assert.deepEqual((await d.page('sbx-member').home(later)).sinceNames, ['Title 51']);
});

test('focus stays in the row it was in when Home redraws', async () => {
  // Review of #1120 r1 (nit): a card in the New row had focus; the redraw moved it to Your library's See all.
  const d = device();
  await d.page('sbx-member').home(LIB);
  d.clock.now += 24 * HOUR * 1000;
  const later = [group(70, 'movie', d.clock.now / 1000 - HOUR), ...LIB];
  const p = d.page('sbx-member');
  const first = await p.home(later);
  first.since.all('.card')[0].focus();
  const again = await p.home(later, first.shelves);
  assert.ok(again.since.contains(doc.activeElement), 'focus on a New in your library card');
  again.ready.all('.shelf-link')[0].focus();
  const third = await p.home(later, first.shelves);
  assert.ok(third.ready.contains(doc.activeElement), 'and in Your library when it was there');
});

test('nothing new since the last visit: no row at all', async () => {
  const d = device();
  await d.page('sbx-member').home(LIB);
  d.clock.now += 24 * HOUR * 1000;
  const home = await d.page('sbx-member').home(LIB);
  assert.equal(home.since, null);
  assert.deepEqual(home.order, ['shelf picks', 'Your library']);
});

test('each account has its own mark; a resumed or adult-unnamed group is never in the row', async () => {
  const d = device();
  await d.page('sbx-member').home(LIB);
  await d.page('sbx-admin').home(LIB);
  d.clock.now += 24 * HOUR * 1000;
  const now = d.clock.now / 1000;
  const later = [group(20, 'movie', now - HOUR, { resume: { position: 60 } }), group(21, 'movie', now - HOUR, { title: null, name: 'x', adult: true }),
    group(22, 'movie', now - 2 * HOUR), ...LIB];
  assert.deepEqual((await d.page('sbx-member').home(later)).sinceNames, ['Title 22']);
  // The admin's visit is the admin's: the member's seeing it doesn't take it from the admin.
  assert.deepEqual((await d.page('sbx-admin').home(later)).sinceNames, ['Title 22']);
  // A third account on this device never had a first visit: no row, only its mark.
  assert.equal((await d.page('sbx-guest').home(later)).since, null);
});

test('a show the New episodes row lists is not a second card here', async () => {
  const d = device();
  await d.page('sbx-member').home(LIB);
  d.clock.now += 24 * HOUR * 1000;
  const now = d.clock.now / 1000;
  const p = d.page('sbx-member');
  p.newShelf._shown = [{ title_id: 'tt31', count: 2, in_continue: false }];
  const home = await p.home([group(30, 'movie', now - HOUR), group(31, 'series', now - 2 * HOUR), ...LIB]);
  assert.deepEqual(home.sinceNames, ['Title 30']);
});

test('storage off: Home as before, no new row, no error', async () => {
  const d = device({ storageOff: true });
  await d.page('sbx-member').home(LIB);
  d.clock.now += 24 * HOUR * 1000;
  const home = await d.page('sbx-member').home([group(40, 'movie', d.clock.now / 1000 - HOUR), ...LIB]);
  assert.equal(home.since, null);
  assert.ok(home.ready);
});
