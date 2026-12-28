// Web experience, round-2 audit: member-safe release words, per-account sign-in pauses, route aliases, scroll
// restore, Home's library row, row keyboard, dates and Library copy. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `slice ${from} … ${to}`);
  return source.slice(start, end);
};
const plain = (x) => JSON.parse(JSON.stringify(x));

function storage() {
  const data = new Map();
  return { getItem: (k) => (data.has(k) ? data.get(k) : null), setItem: (k, v) => data.set(k, String(v)), removeItem: (k) => data.delete(k), data };
}

// ---------- sign-in ----------
test('a wrong password warns before the try that pauses sign-in (security "Sign-in error fields")', () => {
  const ctx = vm.createContext({});
  vm.runInContext(slice('function authMessage(', 'function authProblem('), ctx);
  const wrong = (n) => ctx.authMessage({ status: 401, message: 'Invalid username or password', body: { tries_left: n } });
  assert.equal(wrong(5), 'Invalid username or password'); // plenty left: no nagging
  assert.equal(wrong(2), 'Wrong password. 2 more tries before a short pause.');
  assert.equal(wrong(1), 'Wrong password. 1 more try before a short pause.');
  assert.equal(wrong(0), 'Wrong password. Sign-in for this name is paused for about 15 minutes.');
  assert.match(ctx.authMessage({ status: 429, retryAfter: 600, body: { reason: 'account', retry_after: 600 } }),
    /paused for this account .* Try again in 10 minutes, or use a device you’ve signed in on before\./);
  // The old wording still holds for the address pause and the request rate.
  assert.equal(ctx.authMessage({ status: 429, retryAfter: 42, body: { reason: 'rate' } }), 'Too many attempts. Try again in 42 seconds.');
});

function signIn() {
  const fields = { '#login-user': { value: '' } };
  const session = storage();
  const ctx = vm.createContext({ $: (id) => fields[id], sessionStorage: session, Date });
  vm.runInContext(`${slice('const LOCKS_KEY', 'let lockTimer')}\nObject.assign(this, { lockKey, lockLeft });`, ctx);
  const left = (user, now) => { fields['#login-user'].value = user; return ctx.lockLeft(ctx.lockKey(false), now); };
  return { ctx, fields, session, left };
}

test('a sign-in pause holds only the username it was issued for, and survives a reload', () => {
  const { ctx, fields, session, left } = signIn();
  const now = 1_000_000;
  fields['#login-user'].value = ' Rowan ';
  ctx.lockAccount(ctx.lockKey(false), 900, now);
  assert.equal(left('rowan', now + 1000), 899); // same account, any case or spacing
  assert.equal(left('admin', now + 1000), 0); // another username on the same form isn't held
  assert.equal(left('ROWAN', now + 1000), 899); // going back resumes the countdown
  assert.equal(left('rowan', now + 900_001), 0); // and it lifts on time
  // A reload: a fresh page reads the same tab storage.
  const again = vm.createContext({ $: (id) => fields[id], sessionStorage: session, Date });
  vm.runInContext(`${slice('const LOCKS_KEY', 'let lockTimer')}\nObject.assign(this, { lockKey, lockLeft });`, again);
  fields['#login-user'].value = 'rowan';
  assert.equal(again.lockLeft(again.lockKey(false), now + 1000), 899);
});

test('the request-rate limit is per address, so it holds every username', () => {
  const { ctx, left } = signIn();
  ctx.lockAccount('*', 30, 0);
  assert.equal(left('admin', 1000), 29);
  assert.equal(left('rowan', 1000), 29);
  assert.equal(ctx.lockLeft(ctx.lockKey(true), 1000), 29); // setup form too
});

test('storage failures never break sign-in: the pause still holds for this page', () => {
  const fields = { '#login-user': { value: 'rowan' } };
  const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); } };
  const ctx = vm.createContext({ $: (id) => fields[id], sessionStorage: broken, Date });
  vm.runInContext(`${slice('const LOCKS_KEY', 'let lockTimer')}\nObject.assign(this, { lockKey, lockLeft });`, ctx);
  ctx.lockAccount('rowan', 60, 0);
  assert.equal(ctx.lockLeft('rowan', 1000), 59);
  assert.equal(ctx.lockLeft('admin', 1000), 0);
});

// ---------- member-safe release words ----------
function words() {
  const ctx = vm.createContext({ Intl, Date });
  vm.runInContext(slice('function plural(', '// A season pack'), ctx); // day 29 lean: the page's count helper
  vm.runInContext(slice('function startCost(', 'async function releaseChoices('), ctx);
  vm.runInContext(`${slice('function firstSentence(', 'function releaseMeta(')}\nObject.assign(this, { seedersText, localName, fmtDay, GET_WAIT });`, ctx);
  return ctx;
}

test('members get the catalog label, never a release name, group or indexer', () => {
  const ctx = words();
  assert.equal(ctx.memberLabel({ member_label: 'Full HD 1080p · Blu-ray', title: 'Night.Of.The.Living.Dead.1968.1080p.BluRay.x264-[YTS.AM]' }), 'Full HD 1080p · Blu-ray');
  // Before catalog's field: tier and source in plain words, still nothing from the name.
  const fallback = ctx.memberLabel({ tier_label: '4K Ultra HD', quality: { source: 'webdl', group: 'FLUX' }, title: 'X.2160p.WEB-DL-FLUX' });
  assert.equal(fallback, '4K Ultra HD · Web release'); // not "Streaming", which read as "streaming now" (day 2)
  assert.doesNotMatch(fallback, /FLUX|WEB-DL/);
  assert.equal(ctx.memberLabel({}), 'Quality not stated');
  assert.equal(ctx.seedersText(1), '1 seeder');
  assert.equal(ctx.seedersText(12), '12 seeders');
});

test('a library copy is named by the catalog title and its quality, not its file name', () => {
  const ctx = words();
  const title = { title: 'Night of the Living Dead', year: '1968' };
  assert.equal(ctx.localName(title, {}, 0), 'Night of the Living Dead (1968)');
  assert.equal(ctx.localName(title, {}, 2), 'Night of the Living Dead (1968) · copy 2');
  assert.equal(ctx.fileQuality('Night Of The Living Dead 1968 1080p BluRay x264-[YTS AM]'), 'Full HD 1080p');
  assert.equal(ctx.fileQuality('Movie.2160p.UHD.mkv'), '4K Ultra HD');
  assert.equal(ctx.fileQuality('Movie.720p.mkv'), 'HD 720p');
  assert.equal(ctx.fileQuality('home video.mp4'), null);
});

test('"Get & play" says it downloads first, with the wait the best version suggests', () => {
  const ctx = words();
  const release = (level) => ({ torrent_url: 'u', availability: { level }, confidence: {}, compat: { level: 'browser' }, quality: { resolution: 1080 }, title: level });
  const choices = (level) => ({ complete: true, choices: [{ recommended: true, release: release(level), alternates: [] }] });
  // Day 18 (U18-8): it plays while it downloads; seconds for a widely shared copy, minutes only for a rare one.
  assert.equal(ctx.getWait(null), 'Plays while it downloads.'); // day 28 words
  assert.match(ctx.getWait(choices('fast')), /starts in seconds/);
  assert.equal(ctx.getWait(choices('good')), 'Plays while it downloads.'); // day 22: not "within a minute"
  assert.match(ctx.getWait(choices('slow')), /may take minutes/);
  assert.equal(ctx.getWait({ complete: true, choices: [] }), 'Not available to download right now.');
  assert.equal(ctx.getWait({ complete: false, choices: [] }), 'Plays while it downloads.'); // still looking
});

test('member copy names no torrent internals; the episode button says what it does', () => {
  // Settings, the chooser and the sheet: these words were what members saw (live audit round 2).
  for (const phrase of ['download and share', 'In the app, not in a browser tab', 'Nobody is sharing', 'until someone shares it']) {
    assert.ok(!source.includes(phrase), phrase);
  }
  assert.match(source, /"Get & play"/);
  const system = fs.readFileSync('app/static/system.js', 'utf8'); // day 37 lean: Settings' page's own file
  const completion = fs.readFileSync('app/static/completion.js', 'utf8'); // and Get missing episodes' dialog's
  for (const phrase of ['download and share', 'In the app, not in a browser tab', 'Nobody is sharing', 'until someone shares it']) {
    assert.ok(!system.includes(phrase) && !completion.includes(phrase), phrase);
  }
  assert.match(system, /state\.admin \|\| state\.playerOnly \? s\.legal_notice : MEMBER_NOTICE/);
  const notice = vm.runInContext(`${system.slice(system.indexOf('const MEMBER_NOTICE'), system.indexOf('export default function draw('))}; MEMBER_NOTICE`, vm.createContext({}));
  assert.doesNotMatch(notice, /seed|index|torrent|Cinemeta/i);
});

test('the sheet header shows the synopsis\'s first sentence', () => {
  const ctx = words();
  const doc = `A documentary series about Earth. ${'Narrated by David Attenborough. '.repeat(7)}`;
  assert.equal(ctx.firstSentence(doc), 'A documentary series about Earth.');
  // Day 22 (U22-8): 220 characters or less is all in the header.
  assert.equal(ctx.firstSentence('A documentary series about Earth. Narrated by David Attenborough.'), 'A documentary series about Earth. Narrated by David Attenborough.');
  assert.equal(ctx.firstSentence(''), '');
  const long = 'word '.repeat(60);
  assert.ok(ctx.firstSentence(long).length <= 221);
  // A one-sentence synopsis up to ~200 characters comes back whole, so the body doesn't repeat it.
  const notld = 'A ragtag group of Pennsylvanians barricade themselves in an old farmhouse to remain safe from a horde of flesh-eating ghouls that are ravaging the Northeast of the United States.';
  assert.equal(ctx.firstSentence(notld), notld);
  assert.match(ctx.firstSentence(long), /…$/);
});

test('air dates: relative within a week, then one locale date', () => {
  const ctx = words();
  const now = new Date(2026, 10, 20, 15, 0);
  assert.equal(ctx.fmtDay('2026-11-20', now), 'Today');
  assert.equal(ctx.fmtDay('2026-11-19', now), 'Yesterday');
  assert.equal(ctx.fmtDay('2026-11-21', now), 'Tomorrow');
  assert.equal(ctx.fmtDay('2026-11-17', now), '3 days ago');
  assert.equal(ctx.fmtDay('2026-11-24', now), 'In 4 days');
  const far = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date('2008-01-20'));
  assert.equal(ctx.fmtDay('2008-01-20', now), far);
  assert.equal(ctx.fmtDay('nonsense', now), '');
});

// ---------- routes ----------
function routes(hash) {
  const ctx = vm.createContext({ location: { hash }, history: {}, URLSearchParams, ROUTES: { home: 1, movies: 1, series: 1, watchlist: 1, library: 1, system: 1 } });
  vm.runInContext(slice('const OVERLAYS', 'const hashFor'), ctx);
  return ctx;
}

test('"#/settings" and other names people type open the page they mean, not a silent Home', () => {
  const ctx = routes('');
  const r = (hash) => plain(vm.runInContext(`(({ view, alias }) => ({ view, alias }))(parseHash(${JSON.stringify(hash)}))`, ctx));
  assert.deepEqual(r('#/settings'), { view: 'system', alias: true });
  assert.deepEqual(r('#/tv?q=larkspur'), { view: 'series', alias: true }); // Settings' "Search for it" link used #/tv
  assert.deepEqual(r('#/my-list'), { view: 'watchlist', alias: true });
  assert.deepEqual(r('#/system'), { view: 'system', alias: false });
  assert.deepEqual(r('#/nowhere'), { view: 'home', alias: false });
  // A member following an admin link is told why they landed on Home.
  assert.match(slice('function route()', 'if (alias)'), /toast\("That page is for the administrator\."\)/);
});

// ---------- scroll restore ----------
function scrollCtx() {
  const entries = [{ hash: '#/library', state: null }];
  let index = 0;
  const location = { hash: '#/library' };
  const history = {
    get state() { return entries[index].state; },
    replaceState(state, _t, url) { entries[index] = { hash: url, state }; },
    pushState(state, _t, url) { entries.splice(index + 1); entries.push({ hash: url, state }); index++; location.hash = url; },
    back() { index--; location.hash = entries[index].hash; },
  };
  const session = storage();
  const ctx = vm.createContext({ history, location, sessionStorage: session, Date, Math, Number, String, Promise, setTimeout, globalThis: {},
    state: { username: 'sbx-member' } });
  vm.runInContext(slice('const SCROLL_PREFIX', 'const ADMIN_ROUTES'), ctx);
  // Day 26: route() gives a new entry its id, in its account check (the lines before parseHash); scrollEntry reads it.
  vm.runInContext(`this.scrollEntry = () => { (() => { ${slice('const was = history.state?.who;', 'const { view, params, key, alias } = parseHash();')} })(); return scrollEntry(); };`, ctx);
  return { ctx, history, session };
}

test('each page entry keeps its own scroll position across Back and reload', () => {
  const { ctx, history } = scrollCtx();
  const library = ctx.scrollEntry();
  assert.ok(library);
  assert.equal(ctx.scrollEntry(), library); // stable for the entry
  ctx.saveScroll(2400);
  history.pushState(null, '', '#/movies'); // nav click: a new entry starts at the top
  const movies = ctx.scrollEntry();
  assert.notEqual(movies, library);
  assert.equal(ctx.savedScroll(movies), 0);
  ctx.saveScroll(800);
  history.pushState({ overlay: 'title' }, '', '#/movies?title=movie/1'); // the sheet's own entry
  assert.equal(ctx.scrollEntry(), null);
  ctx.saveScroll(5); // ignored: the page beneath keeps 800
  history.back();
  assert.equal(ctx.savedScroll(ctx.scrollEntry()), 800);
  history.back();
  assert.equal(ctx.savedScroll(ctx.scrollEntry()), 2400);
});

test('restore waits until the page is tall enough, and gives way to the person scrolling', async () => {
  const { ctx } = scrollCtx();
  let height = 300, at = null;
  const grow = async () => { height += 1000; };
  await ctx.restoreScroll(2400, { pageHeight: () => height, scrollTo: (y) => (at = y), wait: grow, busy: () => true });
  assert.equal(at, 2400); // after the content arrived, not clamped to the skeleton's height
  at = null;
  height = 300;
  await ctx.restoreScroll(2400, { pageHeight: () => height, scrollTo: (y) => (at = y), wait: async () => {}, budget: 300, busy: () => true });
  assert.equal(at, null); // day 18 (U18-1): too short once the budget runs out: it stays put, no late jump to 300
  at = null;
  await ctx.restoreScroll(2400, { pageHeight: () => 0, scrollTo: (y) => (at = y), wait: async () => {}, alive: () => false });
  assert.equal(at, null); // left the page meanwhile
});

// ---------- Home ----------
test('"In library" badges cover every library page, not only the first 100 titles', async () => {
  const asked = [];
  const ctx = vm.createContext({ savedKey: (t) => `${t.kind}:${t.id}`, Math, Promise, Array, Set });
  vm.runInContext(slice('async function ownedTitles', 'async function markOwned'), ctx);
  const page = (n) => ({ total: 230, items: Array.from({ length: n === 3 ? 30 : 100 }, (_, i) => ({ title: { kind: 'movie', id: `p${n}-${i}` }, files: [{}] })) });
  const owned = await ctx.ownedTitles({ get: async (path) => { asked.push(path); return page(Number(/page=(\d+)/.exec(path)?.[1] ?? 1)); } });
  assert.equal(owned.size, 230);
  assert.ok(owned.has('movie:p3-29'));
  assert.deepEqual(asked, ['/api/library?page_size=100', '/api/library?page_size=100&page=2', '/api/library?page_size=100&page=3']);
});

test('"Ready to watch" lists what is on the NAS and not already in Continue watching', () => {
  const ctx = vm.createContext({ savedKey: (t) => `${t.kind}:${t.id}` });
  vm.runInContext(slice('function readyRow', 'async function readyToWatch'), ctx);
  const g = (id, extra = {}) => ({ title: { kind: 'movie', id }, files: [{}], resume: null, ...extra });
  const row = ctx.readyRow({ items: [g('a'), g('b', { resume: { position: 60 } }), g('c', { files: [] }), { title: null, files: [{}] }, g('d')] });
  assert.deepEqual(plain(row.map((t) => t.id)), ['a', 'd']);
  assert.deepEqual(plain(ctx.readyRow(null)), []);
});

// ---------- rows and keyboard ----------
function fakeRail(n) {
  const cards = [], wraps = [];
  const listeners = {};
  const rail = { children: wraps, addEventListener: (type, fn) => (listeners[type] = fn), querySelectorAll: () => wraps.flatMap((w) => w.buttons) };
  let focused = null;
  for (let i = 0; i < n; i++) {
    const card = { id: i, tabIndex: 0, matches: (s) => s === '.card', focus() { focused = this; }, scrollIntoView() {} };
    const remove = { tabIndex: 0, clicked: 0, disabled: false, click() { this.clicked++; } };
    const wrap = { buttons: [remove], matches: () => false, querySelector: () => card, remove };
    card.parentElement = wrap;
    cards.push(card);
    wraps.push(wrap);
  }
  const key = (target, k, extra = {}) => { let prevented = false; listeners.keydown({ target, key: k, preventDefault: () => (prevented = true), ...extra }); return prevented; };
  return { rail, cards, wraps, listeners, key, focused: () => focused };
}

test('a row is one Tab stop: arrows, Home and End move between cards; Delete offers the card\'s action', () => {
  const t = fakeRail(8);
  const ctx = vm.createContext({ $: (sel, root) => (sel.includes('card-remove') ? root.remove : null) });
  vm.runInContext(`${slice('const railCards', 'function shelf(')}\nObject.assign(this, { railCards });`, ctx);
  ctx.railKeys(t.rail);
  t.listeners.focusin({ target: t.cards[0] });
  assert.deepEqual(t.cards.map((c) => c.tabIndex), [0, -1, -1, -1, -1, -1, -1, -1]);
  assert.ok(t.wraps.every((w) => w.remove.tabIndex === -1)); // no per-card × Tab stops
  for (let i = 0; i < 7; i++) t.key(t.focused() ?? t.cards[0], 'ArrowRight');
  assert.equal(t.focused().id, 7); // the 8th card: 1 Tab + 7 arrows, not 24 Tabs
  t.key(t.cards[7], 'Home');
  assert.equal(t.focused().id, 0);
  t.key(t.cards[0], 'End');
  assert.equal(t.focused().id, 7);
  t.key(t.cards[7], 'ArrowRight'); // stays at the end
  assert.equal(t.focused().id, 7);
  assert.equal(t.key(t.cards[3], 'Delete'), true);
  assert.equal(t.wraps[3].remove.clicked, 1);
  assert.equal(t.key(t.cards[3], 'ArrowRight', { altKey: true }), false); // browser shortcuts left alone
});

test('touch: web-owned controls are at least 44 px; the phone-landscape sheet is full screen', () => {
  const coarse = css.slice(css.indexOf('Touch: every web-owned control'));
  for (const sel of ['.primary-nav a', '.brand', '.shelf-link', '.picks-refresh', '.hero-dismiss']) assert.ok(coarse.slice(0, 900).includes(sel), sel);
  // The account cards' buttons: the administrator's own file since the lean pass (day 31).
  assert.match(fs.readFileSync('app/static/accounts.js', 'utf8'), /@media \(pointer:coarse\)\{\.account \.account-actions>\.btn,\.account \.btn-sm\{min-height:44px\}\}/);
  const landscape = css.slice(css.indexOf('@media (max-height: 500px) and (orientation: landscape)'));
  assert.match(landscape.slice(0, 400), /\.title-sheet \{[^}]*height:\s*100dvh/);
  assert.match(landscape, /\.title-hero \{[^}]*min-height:\s*0/);
});

// ---------- Library ----------
test('a show with extra copies says so instead of an unexplained file count', () => {
  const ctx = vm.createContext({});
  vm.runInContext(slice('function plural(', '// A season pack'), ctx);
  vm.runInContext(slice('function filesNote', 'function collectionShow'), ctx);
  assert.equal(ctx.filesNote({ file_count: 37, metadata_available: true, summary: { ready: 32 } }), '37 files, incl. 5 extra copies of episodes you have');
  assert.equal(ctx.filesNote({ file_count: 33, metadata_available: true, summary: { ready: 32 } }), '33 files, incl. 1 extra copy of episodes you have');
  assert.equal(ctx.filesNote({ file_count: 8, metadata_available: true, summary: { ready: 10 } }), '8 files'); // multi-episode files
  assert.equal(ctx.filesNote({ file_count: 1, metadata_available: false }), '1 file');
});

// ---------- downloads from search, Connections ----------
test('a search result already downloading offers no second Download', () => {
  const ctx = vm.createContext({ Map, Date });
  vm.runInContext(slice('const startedReleases', 'function releaseState('), ctx);
  vm.runInContext(`${slice('const magnetHash', '// ---------- downloads ----------')}\nObject.assign(this, { magnetHash });`, ctx);
  const hash = 'a'.repeat(40);
  const r = { magnet_url: `magnet:?xt=urn:btih:${hash.toUpperCase()}&dn=x`, title: 'X' };
  assert.equal(ctx.magnetHash(r.magnet_url), hash);
  assert.equal(ctx.alreadyAdded(r, new Set([hash])), true);
  assert.equal(ctx.alreadyAdded(r, new Set()), false);
  vm.runInContext('startedReleases.set("https://t/1", { hash: null, at: Date.now() })', ctx);
  assert.equal(ctx.alreadyAdded({ torrent_url: 'https://t/1' }, new Set()), true); // added from this tab
  // The confirm button is busy at once and says so.
  const submit = slice('$("#release-form")?.addEventListener("submit"', 'const magnetHash');
  assert.match(submit, /"Adding…"/);
  assert.match(submit, /stillWorking\(label\)/);
  assert.match(submit, /joined \? "That’s already in your downloads\."/);
});

test('Connections names a source\'s health in words; one slow answer is not an outage', () => {
  const ctx = vm.createContext({});
  vm.runInContext(`${slice('const healthStatus', 'async function loadSystem(')}\nObject.assign(this, { healthStatus });`, ctx);
  assert.equal(ctx.sourceHealthText({ status: 'unknown' }), 'Not checked since restart');
  assert.equal(ctx.sourceHealthText({}), 'Not checked since restart');
  assert.equal(ctx.sourceHealthText({ status: 'ok' }), 'Working');
  assert.equal(ctx.sourceHealthText({ status: 'ok', failing: ['Bitmagnet'] }), 'Working, but Bitmagnet isn’t answering');
  assert.equal(ctx.sourceHealthText({ status: 'ok', slow: ['A', 'B'] }), 'Working, but A, B are slow');
  assert.equal(ctx.sourceHealthText({ status: 'slow', error: 'Took too long' }), 'Working, but slow to answer');
  assert.equal(ctx.sourceHealthText({ status: 'failing', error: 'HTTP 502' }), 'Having trouble: HTTP 502');
  assert.equal(ctx.sourceHealthText({ status: 'down', error: 'refused' }), 'Not answering: refused');
  assert.equal(ctx.sourceHealthText({ ok: false, error: 'refused' }), 'Not answering: refused'); // older payloads
});

test('the sheet\'s Availability block never prints "null", and hides its chooser link while the chooser is open', () => {
  // Seen in the round-2 check: append(…, null) printed the word "null" under "Not in your library yet."
  const local = slice('const renderLocal = () => {', 'const update = () => {');
  // Day 21 (U21-4, tests/d21_polish.cjs): and only while nothing is on its way (`coming`).
  // Day 32 (docs/FREE-FILMS.md): and not beside a free copy, which is the only way to this film (`sheet.avail.free`).
  // Round 10 area 2: and only with something to choose (not "no sources" or "no copy").
  // Not one regex over the whole expression: each rule is its own check, so a new condition or a comment line between
  // them can't break this (CI 4380), while the chooser link still has to be gated by every rule above.
  const from = local.indexOf('...(section.hidden');
  const link = local.slice(from, local.indexOf('"Choose a version"', from));
  assert.ok(link.startsWith('...(section.hidden'), 'the link is spread in only while the chooser is closed');
  assert.match(link, /&& !coming\.length/, 'only while nothing is on its way');
  assert.match(link, /\(!found \|\| others > 0 \|\| none\?\.choose\)/, 'only with something to choose');
  assert.match(link, /&& !sheet\.avail\.free/, 'not beside a free copy, the only way to the film');
  assert.match(link, /\? \[h\("button"/);
  assert.doesNotMatch(local, /section\.hidden \? h\(/);
  assert.match(slice('const openChooser = (target) => {', 'const renderStatus'), /renderLocal\(\)/);
});

// ---------- step-up re-authentication ----------
function apiCtx(responses, prompt) {
  const calls = [];
  const response = (status, body, headers = {}) => ({ status, ok: status < 400, headers: { get: (k) => headers[k] ?? null }, json: async () => body });
  const ctx = vm.createContext({
    state: { csrf: 't' }, console: { warn() {} }, JSON, DOMException, HOME_WRITES: /^$/, forgetHome() {}, takePrefetch: () => null,
    sessionGeneration: 1, // day 41 r4: api() keeps each request to its session
    showAuth() {}, reauthPrompt: async () => { calls.push('prompt'); return prompt; },
    fetch: async (path, init) => { calls.push(`${init.method} ${path}`); const [s, b, h] = responses.shift(); return response(s, b, h); },
  });
  vm.runInContext(`${slice('class ApiError', '\n}\n')}\n}\nfunction friendlyError(s, d) { return d || String(s); }\n${slice('async function api(', '// One controller per rendered page')}\nObject.assign(this, { api });`, ctx);
  return { ctx, calls };
}

test('a protected admin action asks for the password once, then is retried; Cancel leaves it undone', async () => {
  const marker = { 'X-Reauth-Required': 'password' };
  const ok = apiCtx([[403, { detail: 'Confirm your password to continue.' }, marker], [200, { done: true }]], true);
  assert.deepEqual(plain(await ok.ctx.api('/api/admin/accounts/x', { method: 'DELETE' })), { done: true });
  assert.deepEqual(ok.calls, ['DELETE /api/admin/accounts/x', 'prompt', 'DELETE /api/admin/accounts/x']);
  const cancelled = apiCtx([[403, { detail: 'Confirm your password to continue.' }, marker]], false);
  await assert.rejects(cancelled.ctx.api('/api/admin/accounts/x', { method: 'DELETE' }), (ex) => ex.status === 403);
  // Never twice: a second 403 after the retry is an error, not another prompt.
  const twice = apiCtx([[403, {}, marker], [403, {}, marker]], true);
  await assert.rejects(twice.ctx.api('/api/catalogs/1', { method: 'DELETE' }), (ex) => ex.status === 403);
  assert.equal(twice.calls.filter((c) => c === 'prompt').length, 1);
  // A plain 403 (no marker) never prompts.
  const plain403 = apiCtx([[403, { detail: 'Administrator only' }]], true);
  await assert.rejects(plain403.ctx.api('/api/admin/x', { method: 'POST' }));
  assert.deepEqual(plain403.calls, ['POST /api/admin/x']);
});
