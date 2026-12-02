// Day 19, web team (docs/FRONTEND-PERFORMANCE.md "Day 19: web").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d19_web.cjs
// N  Play when every copy's name is already in use (day 18's PT-60 409): it said "Your sources couldn't hand over the
//    copy just now. Try again in a moment.", which wasn't true and couldn't help. It now says the name is in use and
//    that an administrator can add it. Mixed failures keep today's words.
// F  the family's favourite path (DAY16.md): a refused copy is skipped and the next one plays (one press).
// R  T19-1's real cause: a tab left open for days kept running its old code. watchRelease reloads an idle page in
//    place when /api/system/status names another release, never with a player or a dialog open or while typing, and
//    first drops the iPhone app's stored shell of the old build so its worker fetches the new one.
// N and F run app.js's real pressPlay block in a vm on the fakes of tests/press_play.cjs; R runs the real watchRelease.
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
const flush = async () => { for (let i = 0; i < 20; i++) await new Promise(setImmediate); };

// ---------- N, F: pressPlay (fakes as in tests/press_play.cjs)

const block = slice('// ---------- press play ----------', '\nfunction renderTitle(');
const IN_USE = 'Files with these names are already in the downloads folder. Only an administrator can add a torrent over them.';
const release = (title, level = 'good', extra = {}) => ({ title, provider: 'catalog_index', torrent_url: `tok-${title}`, availability: { level }, ...extra });
const choices = (...cards) => ({ complete: true, sources: 1, choices: cards });
const hashOf = (url) => ({ 'tok-A': 'a', 'tok-B': 'b', 'tok-C': 'c' }[url] ?? 'f').repeat(40);
const node = (tag = 'div', props = {}, ...children) => ({
  tag, props, children, textContent: '', handlers: {}, classList: { add() {}, remove() {} },
  replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
  showModal() { this.open = true; }, close() { this.open = false; this.handlers.close?.(); }, remove() {},
});

function setup({ releases, availability, refusing = [], failing = [], admin = false }) {
  const calls = [], played = [];
  let clock = 0;
  const later = clockLimit();
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null, admin };
  const context = vm.createContext({
    state, URLSearchParams, navigator: {}, toast() {}, console: { warn() {} },
    presentPlayer: (d) => d.showModal(),
    document: { hidden: false, body: { append() {} } },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms; later(fn, clock); return 0; },
    // The rights question was answered on this device before (press_play.cjs asks it; not this file's subject).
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
        // The server's PT-60 answer for a member (app/routers/torrents.py ALREADY_ON_DISK); ApiError keeps `detail`.
        if (refusing.includes(opts.json.torrent_url)) throw Object.assign(new Error(IN_USE), { status: 409, detail: IN_USE });
        if (failing.includes(opts.json.torrent_url)) throw Object.assign(new Error('Indexer returned HTTP 502'), { status: 502 });
        return { info_hash: hashOf(opts.json.torrent_url), joined: false };
      }
      return null;
    },
  });
  vm.runInContext(block, context);
  // The rights question is remembered per account (rightsRemembered); say it was answered.
  context.rightsAcknowledged = async () => true;
  context.rightsRemembered = () => true;
  return { context, calls, played, sheet, dialog };
}
const added = (calls) => calls.filter((c) => c.startsWith('POST /api/torrents/from-result')).map((c) => c.split(' ').pop());
const words = (t) => {
  const body = t.context.$('#player-slot').children[0].children.at(-1);
  return { text: body.children[0].children[0], buttons: body.children.slice(1).map((b) => b.children[0]) };
};
const nothing = () => ({ local: [], downloads: [] });

test('N: one copy whose name is already in use says so, and that an administrator can add it', async () => {
  const t = setup({ releases: choices({ recommended: true, release: release('A'), alternates: [] }), availability: nothing, refusing: ['tok-A'] });
  await t.context.pressPlay(t.sheet, null, null, () => {});
  assert.deepEqual(added(t.calls), ['tok-A']);
  assert.deepEqual(t.played, []);
  const { text, buttons } = words(t);
  assert.doesNotMatch(text, /couldn’t hand over|Try again in a moment/, 'not the sources\' fault, and trying again won\'t help');
  assert.match(text, /already in the downloads folder/);
  assert.match(text, /administrator can add it/);
  assert.ok(!buttons.includes('Try again'), 'no Try again: the same copy would be refused again');
  assert.ok(buttons.includes('Choose a version'), 'another version stays one press away');
});

test('N: every copy refused (3 of 3) says so for all of them', async () => {
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }, { recommended: false, release: release('C'), alternates: [] }),
    availability: nothing, refusing: ['tok-A', 'tok-B', 'tok-C'],
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B', 'tok-C']);
  const { text, buttons } = words(t);
  assert.match(text, /all 3 copies/i);
  assert.match(text, /already in the downloads folder/);
  assert.match(text, /administrator can add them/);
  assert.ok(!buttons.includes('Try again'));
});

test('N (day 28 round 2): the administrator, whose press is refused too, is told their way, not "only an administrator"', async () => {
  for (const refusing of [['tok-A'], ['tok-A', 'tok-B']]) {
    const t = setup({
      releases: choices(...refusing.map((tok, i) => ({ recommended: !i, release: release(tok.slice(4)), alternates: [] }))),
      availability: nothing, refusing, admin: true,
    });
    await t.context.pressPlay(t.sheet, null, null, () => {});
    const { text, buttons } = words(t);
    assert.match(text, /already in the downloads folder/);
    // Round 3 (the desk's NIT): "them" for several copies
    assert.match(text, refusing.length === 1 ? /Add it in Downloads\./ : /Add them in Downloads\./, 'was: "Only an administrator can add it"');
    assert.doesNotMatch(text, /Only an administrator/);
    assert.ok(!buttons.includes('Try again'));
  }
});

test('N: mixed failures (one name in use, one source error) keep today\'s words and Try again', async () => {
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }),
    availability: nothing, refusing: ['tok-A'], failing: ['tok-B'],
  });
  await t.context.pressPlay(t.sheet, null, null);
  const { text, buttons } = words(t);
  assert.equal(text, 'Your sources couldn’t hand over any of the 2 copies just now. Try again in a moment.');
  assert.ok(buttons.includes('Try again'));
});

test('F: a refused copy is skipped and the next one plays from the same press', async () => {
  const t = setup({
    releases: choices({ recommended: true, release: release('A'), alternates: [] }, { recommended: false, release: release('B'), alternates: [] }),
    availability: (calls) => ({ local: [], downloads: added(calls).includes('tok-B') ? [{ hash: hashOf('tok-B'), phase: 'downloading', progress: 0.02, dlspeed: 2e6, stream: { ready: true, media: { id: 61 } } }] : [] }),
    refusing: ['tok-A'],
  });
  await t.context.pressPlay(t.sheet, null, null);
  assert.deepEqual(added(t.calls), ['tok-A', 'tok-B']);
  assert.deepEqual(t.played, [61]);
});

// ---------- R: watchRelease (a page left open picks up a new release)

const watchBlock = slice('const RELEASE_CHECK_MS', '\n// Painted now, before the session check');
const OLD = 'aaaaaaaaaaaaaaaaaaaa', NEW = 'bbbbbbbbbbbbbbbbbbbb';
const shellPage = (v) => `<!doctype html><script type="module" src="/static/app.js?v=${v}"></script>`;

function page(opts = {}) {
  // frozen: the iPhone Home Screen app, whose timers don't run while it is off screen (iOS suspends the page).
  const { script = `/static/app.js?v=${OLD}`, stores = null, storage = true, frozen = false } = opts;
  const release = 'release' in opts ? opts.release : NEW; // undefined: a server from before day 19
  let clock = 1_000_000;
  const timers = [], listeners = { window: {}, document: {} }, reloads = [], asked = [], logs = [];
  const dialogs = { '#player-dialog': { id: 'player-dialog', open: false }, '#title-dialog': { id: 'title-dialog', open: false }, rights: { id: '', open: false } };
  const session = new Map();
  // Cache Storage as the iPhone app has it: the old build's shell (its worker is in charge), the new worker's
  // (installed, waiting) and the greedy feed's fragments, which are never this code's business.
  const caches = new Map(stores ?? [
    ['clearstream-shell-old', new Map([['/', shellPage(OLD)], [`/static/app.js?v=${OLD}`, '…']])],
    ['clearstream-shell-new', new Map([['/', shellPage(NEW)]])],
    ['clearstream-frag:1', new Map([['/', 'fragment']])],
  ]);
  const document = {
    hidden: false, activeElement: null, body: { dataset: { auth: 'in' } },
    querySelector: (sel) => (sel === 'script[src*="/static/app.js"]' ? (script ? { src: script } : null) : dialogs[sel] ?? null),
    querySelectorAll: (sel) => (sel === 'dialog[open]' ? Object.values(dialogs).filter((d) => d.open) : []),
    addEventListener: (type, fn) => { (listeners.document[type] ??= []).push(fn); },
  };
  const state = { player: null };
  const context = vm.createContext({
    URL, state, document, console: { warn: (...a) => logs.push(a.join(' ')), info: (...a) => logs.push(a.join(' ')) },
    window: { addEventListener: (type, fn) => { (listeners.window[type] ??= []).push(fn); } },
    location: { href: 'https://nas.example/#/movies?title=movie/tt1', reload: () => reloads.push(clock) },
    $: (sel) => document.querySelector(sel),
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { timers.push({ fn, at: clock + ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    sessionStorage: {
      getItem: (k) => { if (!storage) throw new Error('SecurityError'); return session.get(k) ?? null; },
      setItem: (k, v) => { if (!storage) throw new Error('SecurityError'); session.set(k, String(v)); },
    },
    caches: {
      keys: async () => [...caches.keys()],
      open: async (name) => {
        const store = caches.get(name);
        return {
          match: async (url) => (store.has(url) ? { text: async () => store.get(url) } : undefined),
          delete: async (url) => store.delete(url),
        };
      },
    },
    api: async (path) => {
      asked.push(path);
      if (path !== '/api/system/release') throw new Error(`unexpected ${path}`); // day 22: was /api/system/status
      return t.release === undefined ? { version: '1' } : { version: '1', release: t.release };
    },
  });
  vm.runInContext(watchBlock, context);
  const due = async () => {
    for (const timer of timers.filter((x) => x.fn && x.at <= clock)) { const fn = timer.fn; timer.fn = null; fn(); }
    await flush();
  };
  const t = {
    release, context, document, state, dialogs, caches, session, reloads, asked, logs,
    start: () => context.watchRelease(),
    // Move the clock on a minute at a time, running every timer that is due (the watch's own 10-minute check).
    advance: async (ms) => {
      for (const end = clock + ms; clock < end;) {
        clock = Math.min(end, clock + MIN);
        if (!(frozen && document.hidden)) await due();
      }
    },
    touch: (type = 'pointerdown') => (listeners.window[type] ?? []).forEach((fn) => fn({})),
    show: async (hidden = false) => { document.hidden = hidden; (listeners.document.visibilitychange ?? []).forEach((fn) => fn()); await flush(); },
    // The frozen app coming back: overdue timers run, before or after the events that say so (the order isn't promised;
    // `events` null: none at all).
    wake: async (events = ['visibilitychange'], timerFirst = false) => {
      document.hidden = false;
      if (timerFirst) await due();
      for (const type of events ?? []) {
        [...(listeners.document[type] ?? []), ...(listeners.window[type] ?? [])].forEach((fn) => fn({ persisted: true }));
      }
      await flush();
      await due();
    },
    store: (name) => caches.get(name),
  };
  return t;
}
const MIN = 60000;

test('R: an idle page reloads in place once a new release is live, after dropping the old build\'s stored page', async () => {
  const t = page();
  assert.equal(typeof t.start(), 'function');
  await t.advance(9 * MIN);
  assert.deepEqual(t.asked, [], 'asks every 10 minutes, not at once');
  await t.advance(1 * MIN);
  assert.deepEqual(t.asked, ['/api/system/release']);
  assert.equal(t.reloads.length, 1, 'reloaded (the route is in the hash, so it survives)');
  // The iPhone app's worker would answer the reload with this stored page; without it the worker fetches the new one.
  assert.ok(!t.store('clearstream-shell-old').has('/'), 'the old build\'s stored page is gone');
  assert.ok(t.store('clearstream-shell-old').has(`/static/app.js?v=${OLD}`), 'only the page: its files stay for its worker');
  assert.ok(t.store('clearstream-shell-new').has('/'), 'the new build\'s stored page stays');
  assert.ok(t.store('clearstream-frag:1').has('/'), 'the greedy feed\'s caches are never touched');
  assert.equal(t.session.get('clearstream:release-reload'), NEW);
});

test('R: the same release, or a server that names none (before day 19), changes nothing', async () => {
  for (const release of [OLD, undefined, null]) {
    const t = page({ release });
    t.start();
    await t.advance(30 * MIN);
    assert.equal(t.asked.length, 3, 'still asking every 10 minutes');
    assert.deepEqual(t.reloads, []);
    assert.ok(t.store('clearstream-shell-old').has('/'));
  }
});

test('R: a page not served from a versioned shell never watches', async () => {
  for (const script of [null, '/static/app.js']) {
    const t = page({ script });
    assert.equal(t.start(), null);
    await t.advance(30 * MIN);
    assert.deepEqual(t.asked, []);
  }
});

test('R: never with a player open, playing, paused or waiting for a copy; it reloads after the player closes', async () => {
  const t = page();
  t.start();
  t.dialogs['#player-dialog'].open = true; // paused counts: the dialog is open with the player in it
  t.state.player = { paused: true };
  await t.advance(10 * MIN);
  assert.equal(t.asked.length, 1);
  assert.deepEqual(t.reloads, []);
  assert.ok(t.store('clearstream-shell-old').has('/'), 'nothing dropped while waiting');
  t.dialogs['#player-dialog'].open = false; // pressPlay's wait for a copy: the dialog with no player yet
  t.state.player = null;
  t.dialogs['#player-dialog'].open = true;
  await t.advance(10 * MIN);
  assert.deepEqual(t.reloads, []);
  t.dialogs['#player-dialog'].open = false;
  await t.advance(10 * MIN);
  assert.equal(t.reloads.length, 1);
});

test('R: never with another dialog open or text typed; the title sheet alone is in the route and reloads', async () => {
  const t = page();
  t.start();
  t.dialogs.rights.open = true; // the rights question, a release chooser…
  await t.advance(10 * MIN);
  assert.deepEqual(t.reloads, []);
  t.dialogs.rights.open = false;
  t.document.activeElement = { tagName: 'INPUT', type: 'search', value: 'dune' };
  await t.advance(10 * MIN);
  assert.deepEqual(t.reloads, [], 'a search being typed');
  t.document.activeElement = { tagName: 'INPUT', type: 'checkbox', value: 'on' };
  t.dialogs['#title-dialog'].open = true;
  await t.advance(10 * MIN);
  assert.equal(t.reloads.length, 1, 'a focused checkbox is not typing, and the title sheet reopens from the hash');
});

test('R: on screen it waits until the page is untouched for 5 minutes; off screen it goes at once', async () => {
  const t = page();
  t.start();
  await t.advance(8 * MIN);
  t.touch('wheel');
  await t.advance(2 * MIN); // the check, 2 min after a scroll
  assert.equal(t.asked.length, 1);
  assert.deepEqual(t.reloads, []);
  await t.show(true); // off screen (another tab, the phone locked): nobody to interrupt
  await t.advance(10 * MIN);
  assert.equal(t.reloads.length, 1);
});

// Day 19 review fixes: coming back is someone about to use the page. Before, the return itself reloaded it (a check
// on visibilitychange, with the last touch hours old): the first tap after it was lost, and the iPhone app came back
// to a load from the network instead of its own page (the owner's day-17 P0).
test('R: coming back to a forgotten tab never reloads under the viewer; it waits for the next idle stretch', async () => {
  const t = page({ release: OLD });
  t.start();
  await t.show(true);
  await t.advance(6 * 60 * MIN); // six hours away, checked every 10 minutes (a desktop tab's timers run): the same release
  t.release = NEW; // deployed meanwhile
  await t.advance(5 * MIN);
  await t.show(false);
  assert.deepEqual(t.reloads, [], 'back on screen counts as a touch');
  await t.advance(4 * MIN);
  t.touch();
  await t.advance(1 * MIN); // the check 5 minutes after the return: touched a minute ago
  assert.deepEqual(t.reloads, []);
  await t.advance(9 * MIN);
  assert.deepEqual(t.reloads, []);
  await t.advance(1 * MIN);
  assert.equal(t.reloads.length, 1, 'once untouched on screen for 5 minutes (the next check)');
});

test('R: the iPhone app comes back to its own page, not a reload, however its return is told; it reloads once idle', async () => {
  // iOS runs no timers while the Home Screen app is off screen: the overdue check fires on the return itself, before
  // or after visibilitychange/pageshow, or with neither (a page frozen and thawed).
  const ways = [[['visibilitychange'], false], [['visibilitychange'], true], [['pageshow'], false], [['pageshow'], true], [null, true]];
  for (const [events, timerFirst] of ways) {
    const how = `${events ?? 'no event'}, timer ${timerFirst ? 'first' : 'after'}`;
    const t = page({ frozen: true });
    t.start();
    await t.advance(2 * MIN);
    await t.show(true);
    await t.advance(60 * MIN); // locked for an hour; the release went live meanwhile
    assert.deepEqual(t.asked, [], `${how}: nothing runs while frozen`);
    await t.wake(events, timerFirst);
    assert.deepEqual(t.reloads, [], `${how}: no reload on the return`);
    assert.ok(t.store('clearstream-shell-old').has('/'), `${how}: its stored page stays until the page is idle`);
    await t.advance(4 * MIN);
    assert.deepEqual(t.reloads, [], `${how}: not 4 minutes after it`);
    await t.advance(6 * MIN);
    assert.equal(t.reloads.length, 1, `${how}: once untouched on screen`);
    assert.ok(!t.store('clearstream-shell-old').has('/'));
  }
});

test('R: a desktop tab off screen whose timers run still reloads there, out of sight', async () => {
  const t = page();
  t.start();
  await t.show(true);
  await t.advance(10 * MIN);
  assert.equal(t.reloads.length, 1);
});

test('R: a touch while the stored page is being dropped stops the reload; the next check goes', async () => {
  const t = page();
  t.start();
  const keys = t.context.caches.keys;
  t.context.caches.keys = async () => { t.touch('keydown'); return keys(); };
  await t.advance(10 * MIN);
  assert.deepEqual(t.reloads, []);
  assert.equal(t.session.get('clearstream:release-reload'), undefined, 'not counted as tried');
  t.context.caches.keys = keys;
  await t.advance(10 * MIN);
  assert.equal(t.reloads.length, 1);
});

test('R: one reload per release per tab, and none without a place to note it (no reload loop)', async () => {
  const t = page();
  t.start();
  t.session.set('clearstream:release-reload', NEW); // this tab already reloaded for NEW and still runs OLD
  await t.advance(30 * MIN);
  assert.deepEqual(t.reloads, []);
  const blocked = page({ storage: false });
  blocked.start();
  await blocked.advance(30 * MIN);
  assert.deepEqual(blocked.reloads, []);
});

test('R: signed out, nothing is asked', async () => {
  const t = page();
  t.start();
  t.document.body.dataset.auth = 'out';
  await t.advance(30 * MIN);
  assert.deepEqual(t.asked, []);
});

test('R: watchRelease runs once, at the top level after the worker registration', () => {
  const calls = source.match(/^\s*watchRelease\(\);/gm) ?? [];
  assert.equal(calls.length, 1);
  assert.ok(source.indexOf('watchRelease();') > source.indexOf('registerShellWorker());'));
});
