'use strict';
// Day 24 feature: instant search suggestions (docs/PLAY-NOW.md "Day 24: instant suggestions"). Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_suggest.cjs
// L  The local title index (localSuggest, /api/entertainment/suggest) answers each key at once: no SUGGEST_WAIT_MS,
//    no Cinemeta.
// M  Cinemeta's answer merges in without moving a row on screen (U23-8, "suggestions jump"): new rows go below.
// G  Sign-out (day 23's B1): one account's local answers never show for the next.
// P  Family promise 2's first step: a local suggestion opens its title (openSearchHit), a library one too.
// D24_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync(process.env.D24_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };
const text = (node) => node === null || node === undefined ? '' : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join('');

// tests/d23_web_truth.cjs's virtual clock.
function clock(start = 1_700_000_000_000) {
  let now = start, nextId = 1;
  const timers = [];
  const add = (fn, ms) => { const id = nextId++; timers.push({ id, fn, ms, due: now + (ms || 0) }); return id; };
  const remove = (id) => { const at = timers.findIndex((t) => t.id === id); if (at >= 0) timers.splice(at, 1); };
  return {
    now: () => now,
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } },
    setTimeout: (fn, ms = 0) => add(fn, ms), clearTimeout: remove,
    advance: async (ms) => {
      const end = now + ms;
      await flush();
      for (;;) {
        timers.sort((a, b) => a.due - b.due || a.id - b.id);
        const t = timers[0];
        if (!t || t.due > end) break;
        now = t.due;
        timers.shift();
        t.fn(); await flush();
      }
      now = end;
      await flush();
    },
  };
}

// The real attachTypeahead; a fake answer per query and group, and per query from the local index.
function typeahead() {
  const dom = makeDocument(), c = clock();
  dom.El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
  dom.El.prototype.scrollIntoView = () => {};
  const asked = [], locals = [], opened = [];
  const ctx = vm.createContext({
    document: dom.doc, h: dom.h, icon: () => dom.h('svg'), Promise, Map, Set, URLSearchParams, AbortController,
    Date: c.Date, setTimeout: c.setTimeout, clearTimeout: c.clearTimeout,
    $$: (sel, root) => { const out = []; const walk = (e) => e.children.forEach((k) => { if (k.attrs.role === 'option') out.push(k); walk(k); }); walk(root); return out; },
    searchGroup: (key, q, signal) => new Promise((resolve, reject) => {
      asked.push({ key, q, resolve });
      signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    }),
    localSuggest: (q, signal) => new Promise((resolve, reject) => {
      locals.push({ q, resolve, at: c.now() });
      signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    }),
    warmReleases: async () => {},
    openSearchHit: (key, item) => opened.push({ key, item }), submitSearch() {}, clearSearch() {},
    state: { view: 'search' }, sessionGeneration: 0,
  });
  vm.runInContext(`${between('const SEARCH_GROUPS = [', '// Cards a results group shows.')}
    ${between('function librarySplit(', '// The groups\' order')}
    ${between('const SEARCH_MATCH_RANK = ', 'const search = ')}
    const search = { seq: 0, suggestSeq: 0, timer: null };
    ${between('// Typeahead suggestions, for the app bar box', 'function submitSearch(')}
    this.attachTypeahead = attachTypeahead;
    this.forget = typeof typeaheadForget === 'undefined' ? new Set() : typeaheadForget;`, ctx);
  const form = new dom.El('form'), input = new dom.El('input'), list = new dom.El('div', { id: 'search-suggest', role: 'listbox', hidden: true });
  list.id = 'search-suggest';
  form.append(input, list);
  dom.doc.body.append(form);
  input.value = '';
  ctx.attachTypeahead(form, input, list);
  const options = () => ctx.$$('[role=option]', list);
  return {
    c, asked, locals, opened, ctx, input, list, options,
    answer: (q, key, items) => asked.findLast((a) => a.q === q && a.key === key).resolve({ items, corrected: '' }),
    local: (q, groups) => locals.findLast((a) => a.q === q).resolve({ movie: [], series: [], library: [], ...groups }),
    signOut: () => { ctx.sessionGeneration += 1; ctx.forget.forEach((f) => f()); },
    key: (name) => (input.listeners.keydown ?? []).forEach((fn) => fn({ key: name, preventDefault() {}, stopPropagation() {} })),
    // One key every `gap` ms, as a phone types.
    type: async (word, gap, from = 1) => {
      input.focus();
      for (let i = from; i <= word.length; i++) {
        input.value = word.slice(0, i);
        (input.listeners.input ?? []).forEach((fn) => fn({ target: input }));
        await c.advance(gap);
      }
    },
    // Each row as "name · meta" (a row is its name, then its small meta line).
    names: () => options().map((o) => o.children.at(-1).children.map(text).filter(Boolean).join(' · ')),
    shown: () => text(list).replace(/\s+/g, ' ').trim(),
  };
}
const film = (title, year, id, match = 'prefix') => ({ title, year, id, kind: 'movie', match });
const show = (title, year, id, match = 'prefix') => ({ title, year, id, kind: 'series', match });
const DUNE = film('Dune', '2021', 'tt1160419', 'exact');
const DUNE_TWO = film('Dune: Part Two', '2024', 'tt15239678');
const DUNE_1984 = film('Dune', '1984', 'tt0087182', 'exact');
const DUNKIRK = film('Dunkirk', '2017', 'tt5013056', null);
const PROPHECY = show('Dune: Prophecy', '2024–', 'tt10466872');
const OWNED_DUNE = { key: 'movie:tt1160419', kind: 'movie', name: 'Dune', year: '2021', title: DUNE, ready: true };

test('L. the local index is asked on the key itself and its answer shows before SUGGEST_WAIT_MS', async () => {
  const p = typeahead();
  await p.type('du', 0);
  assert.deepEqual(p.locals.map((l) => l.q), ['du'], 'before: no local index (the first ask was 250 ms after the key)');
  assert.equal(p.asked.length, 0, 'Cinemeta still waits SUGGEST_WAIT_MS');
  await p.c.advance(20); // the NAS answers from memory
  p.local('du', { movie: [DUNE, DUNKIRK], series: [PROPHECY], library: [OWNED_DUNE] });
  await p.c.advance(0);
  // Day 30: the library's Dune and the catalog's are one row, the library's (was 'Dune · Movie · 2021', 'Dune · 2021').
  assert.deepEqual(p.names().slice(0, 3), ['Dune · Movie · 2021', 'Dunkirk · 2017', 'Dune: Prophecy · 2024'],
    `the library first, then the catalog groups (${p.shown()})`);
  assert.match(p.shown(), /^In your library ?Dune/);
  assert.ok(p.c.now() - p.locals[0].at < 250 && p.asked.length === 0, 'shown before any Cinemeta lookup started');
});

test('L. the next key narrows the last local answer at once, then asks for its own', async () => {
  const p = typeahead();
  await p.type('du', 10);
  p.local('du', { movie: [DUNE, DUNKIRK], series: [PROPHECY] });
  await p.c.advance(0);
  await p.type('dune', 0, 3);
  // "dun" and "dune": the kept rows that still match stay (Dunkirk goes), before "dune" answers.
  assert.deepEqual(p.names().slice(0, 2), ['Dune · 2021', 'Dune: Prophecy · 2024'], p.shown());
  assert.deepEqual(p.locals.map((l) => l.q), ['du', 'dun', 'dune']);
});

test('M. U23-8: Cinemeta\'s answer adds rows below and never moves the ones on screen', async () => {
  const p = typeahead();
  await p.type('dune', 120);
  p.local('dune', { movie: [DUNE_TWO, DUNE], series: [PROPHECY] });
  await p.c.advance(0);
  const before = p.names();
  assert.deepEqual(before.slice(0, 3), ['Dune: Part Two · 2024', 'Dune · 2021', 'Dune: Prophecy · 2024']);
  const pressed = p.options()[1].attrs.id;
  await p.c.advance(300);
  // Cinemeta ranks Dune (2021) first and brings the 1984 film; the old code redrew the groups in its order.
  p.answer('dune', 'movie', [DUNE, DUNE_1984, DUNE_TWO]);
  await p.c.advance(0);
  const after = p.names();
  assert.deepEqual(after.slice(0, 3), before.slice(0, 3), `before: the rows jumped (${after.join(' | ')})`);
  assert.equal(p.options()[1].attrs.id, pressed, 'the row under the finger is the same option');
  assert.deepEqual(after.slice(3, 4), ['Dune · 1984'], 'the new film is added below');
  p.answer('dune', 'series', [PROPHECY]);
  p.answer('dune', 'library', []);
  await p.c.advance(0);
  assert.deepEqual(p.names().slice(0, 4), after.slice(0, 4));
  assert.doesNotMatch(p.shown(), /Searching…/);
});

test('M. a group still asking says so below the rows, where its rows will come', async () => {
  const p = typeahead();
  await p.type('dune', 120);
  p.local('dune', { movie: [DUNE] });
  await p.c.advance(0);
  assert.match(p.shown(), /^Movies ?Dune ?2021 ?TV Shows · Searching… ?In your library · Searching…/, p.shown());
  await p.c.advance(300);
  p.answer('dune', 'series', [PROPHECY]);
  await p.c.advance(0);
  assert.match(p.shown(), /^Movies ?Dune ?2021 ?TV Shows ?Dune: Prophecy/, p.shown());
});

test('M. the keyboard\'s row stays chosen when rows are added; a full group still takes a name exactly as typed', async () => {
  const p = typeahead();
  await p.type('up', 120);
  const ups = [film('Upgrade', '2018', 'tt6499752'), film('Up in the Air', '2009', 'tt1193138'), film('Uptown Girls', '2003', 'tt0263757')];
  p.local('up', { movie: ups });
  await p.c.advance(0);
  p.key('ArrowDown'); p.key('ArrowDown');
  const chosen = () => p.options().findIndex((o) => o.attrs['aria-selected'] === 'true');
  assert.equal(chosen(), 1);
  await p.c.advance(300);
  p.answer('up', 'movie', [film('Up', '2009', 'tt1049413', 'exact'), ...ups]);
  await p.c.advance(0);
  assert.deepEqual(p.names().slice(0, 4), ['Upgrade · 2018', 'Up in the Air · 2009', 'Uptown Girls · 2003', 'Up · 2009']);
  assert.equal(chosen(), 1, 'still Up in the Air');
  p.key('Enter');
  assert.equal(p.opened[0].item.title, 'Up in the Air');
});

test('G. B1: after a sign-out the next account never sees the last account\'s local answer, nor a late one', async () => {
  const p = typeahead();
  await p.type('dune', 100);
  p.local('dune', { library: [OWNED_DUNE] });
  await p.c.advance(0);
  assert.match(p.shown(), /In your library ?Dune/);
  await p.type('dun', 100, 3); // a newer ask in flight, answered after the sign-out below
  p.signOut();
  p.local('dun', { library: [OWNED_DUNE] });
  await p.type('dune', 100); // the next account, same tab
  assert.doesNotMatch(p.shown(), /In your library ?Dune/, p.shown());
  p.local('dune', { movie: [DUNE] });
  await p.c.advance(0);
  assert.match(p.shown(), /^Movies ?Dune ?2021/);
  assert.doesNotMatch(p.shown(), /In your library ?Dune/);
});

test('P. promise 2: a local suggestion opens its title; a library one opens with the library\'s full answer once in', async () => {
  const p = typeahead();
  await p.type('dune', 120);
  p.local('dune', { movie: [DUNE], library: [OWNED_DUNE] });
  await p.c.advance(0);
  // Day 30: one row, the library's; collectionOpen opens its catalog title (`title`), the same title page.
  p.key('ArrowDown'); p.key('Enter');
  assert.deepEqual(p.opened.map((o) => [o.key, o.item.title.title]), [['library', 'Dune']], 'the title page, where Get & play is');
  // The library's own answer for the same title replaces the local row's details (its files), in place.
  const p2 = typeahead();
  await p2.type('dune', 120);
  p2.local('dune', { library: [OWNED_DUNE] });
  await p2.c.advance(300);
  const full = { ...OWNED_DUNE, ready: undefined, files: [{ media: { id: 7 } }] };
  p2.answer('dune', 'library', [full]);
  await p2.c.advance(0);
  assert.equal(p2.options().length, 2, 'one Dune row and See all');
  p2.key('ArrowDown'); p2.key('Enter');
  assert.deepEqual(p2.opened[0].item.files, full.files);
});

test('P. a local row tapped before SUGGEST_WAIT_MS is up: the list stays closed behind the sheet, nothing more asked', async () => {
  const p = typeahead();
  await p.type('dune', 120);
  p.local('dune', { movie: [DUNE] });
  await p.c.advance(0);
  p.key('ArrowDown'); p.key('Enter'); // ~120 ms after the last key
  assert.deepEqual(p.opened.map((o) => o.item.title), ['Dune']);
  await p.c.advance(1000);
  assert.equal(p.list.hidden, true, 'before the fix: the waiting lookup opened the list again over the title sheet');
  assert.equal(p.asked.filter((a) => a.q === 'dune').length, 0, 'no Cinemeta lookup for a choice already made');
});

test('M. Esc closes the list; a late answer doesn\'t open it again, the next key does', async () => {
  const p = typeahead();
  await p.type('dune', 300);
  p.key('Escape');
  assert.equal(p.list.hidden, true);
  p.local('dune', { movie: [DUNE] });
  p.answer('dune', 'movie', [DUNE]);
  await p.c.advance(0);
  assert.equal(p.list.hidden, true);
  await p.type('dune ', 0, 5);
  assert.equal(p.list.hidden, false);
});

test('S. review of #116: a local "In your library" row goes once /api/library answers without it, and stays gone', async () => {
  const p = typeahead();
  const owned2 = { key: 'movie:tt15239678', kind: 'movie', name: 'Dune: Part Two', year: '2024', title: DUNE_TWO, ready: true };
  await p.type('dune', 120);
  p.local('dune', { library: [OWNED_DUNE, owned2], movie: [DUNE] }); // the index's flags are stale: both were removed
  await p.c.advance(0);
  assert.match(p.shown(), /^In your library ?Dune/);
  await p.c.advance(300);
  p.answer('dune', 'library', []);
  await p.c.advance(0);
  assert.doesNotMatch(p.shown(), /In your library/, `before: the stale rows stayed (${p.shown()})`);
  assert.match(p.shown(), /Movies ?Dune ?2021/);
  // Typing on ("dune p", its own lookups not yet asked): "dune"'s local answer narrowed still says Part Two is in the
  // library, but the library's answer for "dune", which "dune p" extends, held no Part Two.
  await p.type('dune p', 0, 5);
  assert.doesNotMatch(p.shown(), /Part Two/, p.shown());
});
