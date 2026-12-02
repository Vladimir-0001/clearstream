// Catalog UX round 3 (docs/CATALOG.md "Round 3"): search results on a phone, failed release answers not cached,
// greyed-out picture subtitles, and the TV sign-in no longer pre-filling "admin". Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};

test('a phone shows a group\'s exact and prefix matches only, when it has any', () => {
  const ctx = vm.createContext({});
  vm.runInContext(slice('function searchShown(', 'const search = {'), ctx);
  const films = [{ id: 'a', match: 'exact' }, { id: 'b', match: 'prefix' }, ...Array.from({ length: 14 }, (_, i) => ({ id: `x${i}`, match: null }))];
  assert.deepEqual(ctx.searchShown(films, true).map((t) => t.id), ['a', 'b']);
  assert.equal(ctx.searchShown(films, false).length, 12); // wide screens: as before
  const weak = films.slice(2);
  assert.equal(ctx.searchShown(weak, true).length, 12); // nothing strong: the first 12 as before
  assert.equal(ctx.searchShown([{ name: 'Library title' }], true).length, 1); // library items carry no match
});

function releases(answers) {
  const calls = [];
  const ctx = vm.createContext({
    URLSearchParams, Date, Set,
    responses: new Map(),
    releaseUrl: (title) => `/api/entertainment/releases/${title.kind}/${title.id}?`,
    api: async (path) => { calls.push(path); return answers.shift(); },
  });
  vm.runInContext(slice('function startCost(', '// Opening a title is intent'), ctx);
  return { ctx, calls };
}
const film = { kind: 'movie', id: 'tt0072000' };
const outage = { complete: true, choices: [], packs: [], errors: [{ provider: 'Rackett', message: 'timed out' }] };
const found = { complete: true, choices: [], packs: [], errors: [] };

test('a release answer with errors is not cached: "Try again" asks the server again', async () => {
  const { ctx, calls } = releases([outage, found, { ...found, choices: ['late'] }]);
  assert.equal(await ctx.releaseChoices(film, null), outage);
  assert.equal(ctx.responses.size, 0);
  assert.equal(await ctx.releaseChoices(film, null), found);
  assert.equal(calls.length, 2); // asked again
  assert.equal(await ctx.releaseChoices(film, null), found); // a clean answer is reused for 5 minutes
  assert.equal(calls.length, 2);
});

test('a later failed answer drops the cached one instead of keeping it', () => {
  const { ctx } = releases([]);
  ctx.keepReleases('/x', found);
  assert.equal(ctx.responses.get('/x').data, found);
  ctx.keepReleases('/x', outage);
  assert.equal(ctx.responses.has('/x'), false);
});

test('picture subtitles are disabled menu items, greyed by the player menu CSS', () => {
  assert.match(source, /pictures\.map\(\(track\) => h\("button", \{ class: "player-menu-item", type: "button", disabled: true/);
  const css = fs.readFileSync('app/static/styles.css', 'utf8');
  const rule = /\.player-menu-item:disabled\s*\{([^}]*)\}/.exec(css);
  assert.ok(rule, 'a .player-menu-item:disabled rule');
  assert.match(rule[1], /color:\s*rgb\(255 255 255 \/ 0\.5\)/);
  assert.match(rule[1], /cursor:\s*default/);
  assert.match(css, /\.player-menu-item:not\(:disabled\):hover/); // no hover highlight on a disabled item
});

test('the TV sign-in starts empty and remembers the last user who signed in', () => {
  const tv = fs.readFileSync('apps/tv-web/www/js/app.js', 'utf8');
  const part = (from, to) => tv.slice(tv.indexOf(from), tv.indexOf(to, tv.indexOf(from)));
  const store = new Map();
  const localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
  const ctx = vm.createContext({ localStorage });
  // Day 27 (TV trims): the sign-in screen reads the field's first value inline; the test runs that very expression.
  const first = /this\.values = \{ user: (.+?), password: "" \};/.exec(tv);
  assert.ok(first, "the sign-in screen sets the user field's first value");
  vm.runInContext(`const LS = "cs-tv:";\n${part('function lsGet(', '// ---------- DOM helpers')}\nfunction lastUser() { return ${first[1]}; }`, ctx);
  assert.equal(ctx.lastUser(), '');
  ctx.lsSet('user', 'robin');
  assert.equal(ctx.lastUser(), 'robin');
  assert.match(tv, /this\.editing = this\.values\.user \? "password" : "user";/); // empty: the username field first
  assert.doesNotMatch(tv, /lsGet\("user", "admin"\)/);
});
