'use strict';
// #248 (docs/UI.md "#248: one build for a typed name"): the search box's as-you-type list asked /api/library without
// `typing=1`, so the server built the whole library once a letter; on the test iPhone 7 letters took 3.5-6.2 s each,
// overlapping. The list now asks `typing=1` (the server reuses or waits for this account's one build), a tapped
// suggestion's lookup does too, the results page still reads fresh, and a letter no longer wanted is aborted. Run:
//   LANG=en_US.UTF-8 TZ=UTC node --test tests/lib_typing_248.cjs
// L248_APP: another app.js to run these against (the code before this change, to see them fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDocument } = require('./downloads_dom.js');

const source = fs.readFileSync(process.env.L248_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};
const settle = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };

// The real typeahead; every request waits for the test, and keeps its signal.
function typeahead() {
  const dom = makeDocument();
  dom.El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
  dom.El.prototype.scrollIntoView = () => {};
  dom.El.prototype.replaceWith = function (n) { this.parent.insertBefore(n, this); this.remove(); };
  Object.defineProperty(dom.El.prototype, 'id', { get() { return this.attrs.id; }, set(v) { this.attrs.id = v; }, configurable: true });
  const pending = [];
  class Image { set src(v) { setImmediate(() => this.onload()); } }
  const ctx = vm.createContext({
    URLSearchParams, encodeURIComponent, artSrc: (u) => u, AbortController, AbortSignal, h: dom.h, document: dom.doc, globalThis: {}, Image,
    $$: () => [], sessionGeneration: 0, typeaheadForget: new Set(),
    setTimeout: (fn, ms) => { if (ms !== 800) fn(); return 0; }, clearTimeout() {},
    icon: () => dom.h('svg', {}), state: { view: 'home' }, warmReleases: async () => {}, location: { hash: '' },
    collectionOpen() {}, openTitle() {}, dropStaleSearch() {}, submitSearch() {}, clearSearch() {},
    cachedApi: (path, ttl, opts = {}) => new Promise((resolve) => pending.push({ path, resolve, signal: opts.signal })),
  });
  vm.runInContext(`${between('const SEARCH_GROUPS =', '// Full results page.')}
    ${between('function attachTypeahead(', 'function submitSearch(')}`, ctx);
  const form = dom.h('form', {}), input = dom.h('input', {}), list = dom.h('div', { hidden: true });
  list.id = 'suggest';
  dom.doc.body.append(form);
  form.append(input, list);
  ctx.attachTypeahead(form, input, list);
  return {
    ctx, pending,
    type: async (q) => { input.focus(); input.value = q; input.dispatch('input'); await settle(); },
    library: () => pending.filter((p) => p.path.startsWith('/api/library?')),
  };
}

test('each typed letter asks the library with typing=1', async () => {
  const t = typeahead();
  for (const q of ['in', 'int', 'inte', 'inter', 'inters', 'interst']) await t.type(q);
  const asked = t.library().map((p) => new URLSearchParams(p.path.split('?')[1]));
  assert.ok(asked.length >= 2, `the list asked the library ${asked.length} times`);
  for (const p of asked) assert.equal(p.get('typing'), '1', `a typed letter read the whole library fresh: ${p}`);
});

test('a letter no longer wanted is aborted: at most this one and one older lookup stay open', async () => {
  const t = typeahead();
  for (const q of ['in', 'int', 'inte', 'inter', 'inters', 'interst']) await t.type(q);
  const open = t.library().filter((p) => !p.signal?.aborted).map((p) => new URLSearchParams(p.path.split('?')[1]).get('q'));
  assert.ok(open.includes('interst'), `the last letter's lookup was aborted: ${open}`);
  assert.ok(open.length <= 2, `letters no longer wanted still open: ${open}`);
  assert.ok(t.library().every((p) => p.signal), 'a library lookup has no signal to abort it with');
});

test('a tapped suggestion\'s lookup is a typed read; the results page reads fresh', async () => {
  const t = typeahead();
  t.ctx.openSearchHit('library', { name: 'Groundhog Day', key: 'movie:1' }, {});
  t.ctx.searchGroup('library', 'groundhog_day', new AbortController().signal); // the results page (loadSearch)
  const [hit, page] = t.library().map((p) => new URLSearchParams(p.path.split('?')[1]));
  assert.equal(hit.get('typing'), '1', 'a tapped suggestion built the whole library again');
  assert.equal(page.get('typing'), null, 'the results page reused a build');
});
