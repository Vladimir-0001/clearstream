'use strict';
// Day 16, web team (docs/IOS-PLAYBACK.md "Day 16: web").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_web.cjs
// H  Library health's "Check again" took 83 s with only a greyed button. It now keeps the button disabled with a
//    spinner, says what is happening from /api/health's `checking` (waiting for another file, or this one now) with
//    the time so far, never a percentage, and says when it finished and what changed.
// N  the title sheet's main button reads the server's `next_status` for the episode after the one watched to the end
//    (the day-15 Up next rules): downloading plays what is playable with true words, missing is Get & play, not aired
//    says so.
// F  the family's favourite path (DAY16.md): a search result's sheet → Get & play → the player opens on the copy; and a
//    resume point one screen saves opens the other screen's player at that point.
// H runs loadSystem's real Library health code; N and F run app.js's real openTitle, renderPrimary, primaryTarget,
// localFor, downloadFor, playButton, pressing and pressPlay in a vm; F's hand-off runs the real openPlayer twice
// (tests/player_harness.js).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const harness = require('./player_harness.js');
const { pinnedDate, pinnedIntl } = require('./fixed_locale.js'); // day 30: "airs Jan 1, 2999" in any locale (fixed_locale.js)

const SOURCE = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
// Day 37 lean: Settings' page (Library health's panel) is system.js's.
const SYSTEM = fs.readFileSync('app/static/system.js', 'utf8');
const sysBetween = (from, to) => SYSTEM.slice(SYSTEM.indexOf(from), SYSTEM.indexOf(to, SYSTEM.indexOf(from)));
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };

// ---------- a small DOM: compound selectors (tag, .class, [attr="v"]), parents, isConnected, focus

function dom() {
  const document = { activeElement: null, body: null, createElement: () => ({ canPlayType: () => '' }) };
  const parse = (sel) => {
    const tag = /^[a-z]+/.exec(sel)?.[0] ?? null;
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map((m) => m[1]);
    const attrs = [...sel.matchAll(/\[([\w-]+)(?:="([^"]*)"|=([^\]]*))?\]/g)].map((m) => [m[1], m[2] ?? m[3]]);
    return (n) => (!tag || n.tag === tag) && classes.every((c) => n.classes().includes(c))
      && attrs.every(([k, v]) => (v === undefined ? k in n.attrs : String(n.attrs[k]) === v));
  };
  class El {
    constructor(tag, attrs = {}, kids = []) {
      this.tag = tag; this.attrs = {}; this.listeners = {}; this.parent = null; this.kids = []; this.style = {};
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      for (const [k, v] of Object.entries(attrs ?? {})) {
        if (v === null || v === undefined || v === false) continue;
        if (k.startsWith('on')) this.addEventListener(k.slice(2), v);
        else this.attrs[k] = v === true ? '' : String(v);
      }
      this.append(...kids);
    }
    classes() { return String(this.attrs.class ?? '').split(/\s+/).filter(Boolean); }
    get hidden() { return 'hidden' in this.attrs; }
    set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get disabled() { return 'disabled' in this.attrs; }
    set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
    get dataset() { return Object.fromEntries(Object.entries(this.attrs).filter(([k]) => k.startsWith('data-')).map(([k, v]) => [k.slice(5), v])); }
    get children() { return this.kids.filter((k) => k instanceof El); }
    get childNodes() { return [...this.kids]; }
    get textContent() { return this.kids.map((k) => (k instanceof El ? k.textContent : String(k))).join(''); }
    set textContent(v) { this.replaceChildren(...(v === '' || v == null ? [] : [String(v)])); }
    get isConnected() { return this.root || !!this.parent?.isConnected; }
    append(...kids) {
      for (const k of kids.flat()) {
        if (k === null || k === undefined || k === false) continue;
        if (k instanceof El) { k.parent?.kids.splice(k.parent.kids.indexOf(k), 1); k.parent = this; }
        this.kids.push(k instanceof El ? k : String(k));
      }
    }
    replaceChildren(...kids) { for (const k of this.kids) if (k instanceof El) k.parent = null; this.kids = []; this.append(...kids); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
    removeEventListener(name, fn) { this.listeners[name] = (this.listeners[name] ?? []).filter((f) => f !== fn); }
    click() { for (const fn of this.listeners.click ?? []) fn({ target: this, preventDefault() {} }); }
    all(sel, test = parse(sel), out = []) { for (const k of this.children) { if (test(k)) out.push(k); k.all(sel, test, out); } return out; }
    querySelector(sel) { return this.all(sel)[0] ?? null; }
    querySelectorAll(sel) { return this.all(sel); }
    closest(sel) { const test = parse(sel); let n = this; while (n && !test(n)) n = n.parent; return n ?? null; }
    contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
    focus() { document.activeElement = this; }
    scrollIntoView() {}
  }
  const h = (tag, attrs, ...kids) => new El(tag, attrs, kids);
  return { document, El, h };
}

// ---------- H: Library health's Check again

const KINFALL = { id: 34004, title: 'Kinfall', subtitle: '', status: 'bad', size: 1, checked_at: 1,
  issues: [{ code: 'truncated', severity: 'bad', message: 'The file stops at 12:04 of 2:07:40; the rest is missing' }],
  replace: { kind: 'movie', title_id: 'tt8100020' }, played: [] };
const VESPER = { ...KINFALL, id: 501, title: 'Vesper', status: 'warning',
  issues: [{ code: 'audio_ends', severity: 'warning', message: 'Audio stops at 1:58:01 of 2:00:12, near the end' }] };

function healthPage({ items = [KINFALL, VESPER] } = {}) {
  const { document, h } = dom();
  const START = 1_700_000_000_000;
  let clock = START, nextId = 1;
  const timers = [];
  const answer = { counts: { ok: 70, bad: 1, warning: 1 }, total: 72, checked: 72, checking: null, items };
  const asked = [], checks = [];
  const ctx = vm.createContext({
    document, h, icon: () => h('svg'), state: { admin: true },
    Date: class extends pinnedDate(Date) { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
    setInterval: (fn, ms) => { const id = nextId++; timers.push({ id, fn, ms, due: clock + ms }); return id; },
    clearInterval: (id) => { const at = timers.findIndex((t) => t.id === id); if (at >= 0) timers.splice(at, 1); },
    api: (url, opts = {}) => {
      asked.push(`${opts.method ?? 'GET'} ${url}`);
      if (url === '/api/health') return Promise.resolve(JSON.parse(JSON.stringify(answer)));
      if (url.endsWith('/health/check')) return new Promise((resolve, reject) => checks.push({ url, resolve, reject }));
      return Promise.resolve(null);
    },
    libraryHealth: () => Promise.resolve(JSON.parse(JSON.stringify(answer))),
    toast() {}, openTitle() {}, timeEl: () => h('time'), playerReportsList: () => [],
  });
  vm.runInContext(`const HEALTH_URL = "/api/health";
    ${between('const healthWords = ', 'const warmedPlayback')}
    ${between('function fmtClock(', 'function sheetFor(')}
    function panel() {
      ${sysBetween('  const healthBox = h("div", { class: "health-list" }', '  if (state.admin && !state.playerOnly) showHealth();')}
      return { healthBox, showHealth };
    }
    this.panel = panel;`, ctx);
  const { healthBox, showHealth } = ctx.panel();
  healthBox.root = true; // on the page
  const row = (id) => healthBox.querySelector(`.health-row[data-id="${id}"]`);
  const again = (id) => row(id)?.querySelector('.health-actions')?.children.at(-1);
  return {
    answer, asked, checks, healthBox, document,
    draw: async (fresh = false) => { await showHealth(fresh); await flush(); },
    row, again,
    progress: (id) => {
      const p = row(id)?.querySelector('.health-progress');
      return p && { hidden: p.hidden, words: p.querySelector('.health-progress-words').textContent, time: p.querySelector('.health-progress-time').textContent };
    },
    done: () => { const d = healthBox.querySelector('.health-done'); return d && !d.hidden ? d.textContent : null; },
    summary: () => healthBox.children[0].textContent,
    polls: () => asked.filter((a) => a === 'GET /api/health').length,
    timers: () => timers.length,
    // Move the virtual clock on, running due intervals in order.
    advance: async (ms) => {
      const end = clock + ms;
      for (;;) {
        timers.sort((a, b) => a.due - b.due || a.id - b.id);
        const t = timers[0];
        if (!t || t.due > end) break;
        clock = t.due; t.due += t.ms;
        t.fn(); await flush();
      }
      clock = end;
      await flush();
    },
  };
}

test('H. Check again: spinner, disabled, true words from the checker and the time so far; never a percentage', async () => {
  const p = healthPage();
  await p.draw();
  assert.equal(p.progress(34004).hidden, true, 'nothing said before a press');
  p.again(34004).click();
  await flush();
  const btn = p.again(34004);
  assert.equal(btn.disabled, true);
  assert.equal(btn.getAttribute('aria-busy'), 'true');
  assert.ok(btn.querySelector('.btn-spinner'), 'a spinner, not just a greyed button (the owner\'s recording)');
  assert.equal(btn.textContent, 'Checking…');
  assert.deepEqual(p.progress(34004), { hidden: false, words: 'Checking… this can take a minute or two.', time: ' · 0:00 so far' });
  // The background pass holds the checker on another file (one at a time): the row says so, naming it.
  p.answer.checking = 501;
  await p.advance(5000);
  assert.equal(p.progress(34004).words, 'Waiting for the check of “Vesper” to finish first: one file is checked at a time.');
  assert.equal(p.progress(34004).time, ' · 0:05 so far');
  // A file the list doesn't show: "another file", never its id.
  p.answer.checking = 77777;
  await p.advance(5000);
  assert.equal(p.progress(34004).words, 'Waiting for the check of another file to finish first: one file is checked at a time.');
  // This one now.
  p.answer.checking = 34004;
  await p.advance(10000);
  assert.equal(p.progress(34004).words, 'Checking now: this can take a minute or two.'); // day 28 words
  // Between two files (`checking` null for a moment): the last words still hold.
  p.answer.checking = null;
  await p.advance(63000);
  assert.equal(p.progress(34004).time, ' · 1:23 so far');
  assert.match(p.progress(34004).words, /^Checking now/);
  for (const words of [p.progress(34004).words, p.progress(34004).time]) assert.doesNotMatch(words, /%/, 'no made-up percentage');
  assert.equal(p.checks.length, 1, 'one check asked for');
  assert.equal(p.again(34004).disabled, true, 'still busy after 83 s');
});

test('H. finished: says when and what changed, stops asking, and the button is back', async () => {
  const p = healthPage();
  await p.draw();
  p.again(34004).click();
  await p.advance(83000);
  const polls = p.polls();
  assert.ok(polls >= 16, `asked the checker every 5 s (${polls})`);
  p.answer.items = [VESPER]; // it checks out: the list no longer has it
  p.checks[0].resolve({ status: 'ok', issues: [] });
  await flush();
  assert.equal(p.done(), '“Kinfall” checked in 1:23: no problems found now (was damaged).');
  assert.equal(p.row(34004), null, 'the file left the list');
  assert.equal(p.document.activeElement, p.healthBox.querySelector('.health-done'), 'the focus goes to the outcome, not the top of the page');
  assert.equal(p.timers(), 0, 'no ticking or asking left behind');
  await p.advance(30000);
  assert.equal(p.polls(), polls, 'no more /api/health asks');
  // Still damaged, or changed: the words say which, with the checker's line.
  const q = healthPage();
  await q.draw();
  q.again(34004).click();
  await q.advance(12000);
  q.checks[0].resolve({ status: 'bad', issues: KINFALL.issues });
  await flush();
  assert.equal(q.done(), '“Kinfall” checked in 0:12: still damaged. The file stops at 12:04 of 2:07:40; the rest is missing.');
  assert.equal(q.again(34004).disabled, false);
  assert.equal(q.again(34004).textContent, 'Check again');
  q.again(501).click();
  await q.advance(4000);
  q.checks[1].resolve({ status: 'bad', issues: [{ severity: 'bad', message: 'Audio stops at 8:13 of 2:00:12' }] });
  await flush();
  assert.equal(q.done(), '“Vesper” checked in 0:04: now damaged (was a possible problem). Audio stops at 8:13 of 2:00:12.');
});

test('H. a check that fails says so with its time; a redraw meanwhile keeps the spinner and words', async () => {
  const p = healthPage();
  await p.draw();
  p.again(34004).click();
  p.answer.checking = 34004;
  await p.advance(20000);
  await p.draw(true); // a Confirm or Clear elsewhere draws the list afresh
  assert.equal(p.again(34004).disabled, true);
  assert.ok(p.again(34004).querySelector('.btn-spinner'));
  assert.equal(p.progress(34004).hidden, false);
  assert.match(p.progress(34004).words, /^Checking now/);
  assert.equal(p.progress(34004).time, ' · 0:20 so far');
  p.again(34004).click(); // the redrawn busy button takes no presses
  assert.equal(p.checks.length, 1);
  await p.advance(25000);
  p.checks[0].reject(Object.assign(new Error('The check could not run: ffprobe timed out'), { status: 503 }));
  await flush();
  assert.equal(p.done(), 'The check of “Kinfall” didn’t finish after 0:45: The check could not run: ffprobe timed out');
  assert.equal(p.again(34004).disabled, false);
  assert.equal(p.timers(), 0);
});

test('H. the summary names the file being checked, never its media id', async () => {
  const p = healthPage();
  p.answer.checking = 34004;
  await p.draw();
  assert.match(p.summary(), /checking “Kinfall” now/, 'before: checking “34004” now');
  p.answer.checking = 99;
  await p.draw(true);
  assert.match(p.summary(), /checking a file now$/);
  assert.doesNotMatch(p.summary(), /99/);
  p.answer.checking = null;
  await p.draw(true);
  assert.doesNotMatch(p.summary(), /checking/);
});

// ---------- N and F: the title sheet (the real functions in a vm, the page faked as in tests/d12_player.cjs)

const words = (n) => (n == null ? '' : typeof n === 'string' ? n : (n.kids ?? []).map(words).join(''));

// `display`: /api/media/ID/display answers by id. `real`: run the real pressing and pressPlay (F) instead of fakes.
function sheetPage({ title, local, downloads = [], display = {}, partial = true, releases = null, refresh = null, real = false }) {
  const { document, El, h } = dom();
  const asked = [], played = [], stored = { 'clearstream.rights.ana': '1' };
  let clock = 1_700_000_000_000;
  const later = clockLimit();
  const playerDialog = new El('dialog');
  Object.assign(playerDialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
  const titleDialog = new El('dialog');
  Object.assign(titleDialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
  const nodes = { '#player-dialog': playerDialog, '#title-dialog': titleDialog };
  for (const id of ['#player-title', '#player-sub', '#player-slot', '#player-note', '#title-content']) nodes[id] = new El('div');
  nodes['#title-content'].root = true;
  const ctx = vm.createContext({
    URLSearchParams, Promise, Map, Set, console: { warn() {}, log() {} }, Intl: pinnedIntl(),
    Date: class extends pinnedDate(Date) { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
    setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; }, clearTimeout() {},
    localStorage: { getItem: (k) => stored[k] ?? null, setItem: (k, v) => { stored[k] = v; }, removeItem: (k) => { delete stored[k]; } },
    api: async (url, opts = {}) => {
      asked.push(`${opts.method ?? 'GET'} ${url}`);
      if (url.startsWith('/api/playback/')) return { position: 0, duration: 0, updated_at: 0 };
      if (url.includes('/releases/')) return releases;
      if (url === '/api/torrents/from-result') return { info_hash: 'a'.repeat(40) };
      return {};
    },
    cachedApi: (url) => {
      asked.push(`cached ${url}`);
      const id = /^\/api\/media\/(\d+)\/display$/.exec(url)?.[1];
      return Promise.resolve(id ? display[id] ?? { title: title.title } : title);
    },
    h, icon: () => h('svg'), document, $: (sel) => nodes[sel] ?? new El('div'),
    navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test' }, greedyWanted: () => false, ensureHls: () => Promise.resolve(), hevcParam: () => '',
    getUnavailable: () => null, GET_WAIT: 'Plays while it downloads.', getWait: () => '', openChooser() {}, renderEpisodes() {},
    prepareTitle: (sheet, target) => { asked.push(`prepareTitle ${target ? `S${target.season}E${target.episode}` : 'film'}`); return Promise.resolve(); },
    openPlayer: (media, opener, series) => { played.push({ id: media.id, series: series && `S${series.season}E${series.episode}` }); },
    showOverlay() {}, toast() {}, requestAnimationFrame() {}, stopCardPreview() {}, presentPlayer: (d) => d.showModal(),
    fmtSpeed: (n) => `${n} B/s`, preloadPlayerEngine() {},
    healthProblem: () => null, // day 16, web 2: no damaged copy here (tests/d16_web2.cjs)
    refreshAvailability: async (sheet) => { asked.push('availability'); if (refresh) sheet.avail = refresh(sheet); },
    ...(real ? {} : { pressing() {}, pressPlay() {} }),
  });
  const pieces = real
    // F: everything from localFor to renderTitle (localFor, downloadFor, playButton, pressing, primaryTarget, the
    // press play block), as one script.
    ? [between('function localFor(', '\nfunction renderTitle(')]
    : [between('function localFor(', '// "Resume" / "Stopped at"'), between('function episodeView(', 'const rightsKey = '), between('function isResumable(', '// An episode row\'s watch state'),
      between('function playButton(', '// A slow action says so'), between('function primaryTarget(', '// The aired episode after'),
      // Day 20 (U20-5): a download under way is Play unless Play gives up on it (downloadDead).
      between('const PLAY_DEAD_ON_ARRIVAL', '// `guard` (the player\'s Next)')];
  vm.runInContext(`const responses = new Map(); let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: false, titleSeq: 0, username: 'ana', tracked: new Map() };
    ${between('const savedKey = ', '// Public release searches are expensive')}
    ${between('const RESUME_FROM = ', '\n')}
    ${between('const epShort = ', '\n')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('const DAY_FORMAT = ', '\n}\n')}\n}
    ${pieces.join('\n')}
    ${between('function downloadingWords(', '// Get & play can\'t start anything')}
    ${between('const warmStarts = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple")')}
    ${between('async function openTitle(', '// The sheet\'s close button sits')}
    function page(title, sheet, isSeries, detailsPending, primarySlot, playHint, content, main, section) {
      ${between('\n  main.append(section);\n', '  // A damaged copy says so where it is offered')}
      return renderPrimary;
    }
    this.page = page; this.state = state; this.openTitle = openTitle;`, ctx);
  ctx.renderTitle = () => {};
  const content = nodes['#title-content'];
  const slot = h('span', { class: 'primary-slot' });
  const hint = h('p', { class: 'play-hint', role: 'status', hidden: true });
  content.append(slot, hint);
  const sheet = { key: `${title.kind}/${title.id}`, title, avail: { local, downloads, partial }, failed: false, listeners: new Set(), tracked: new Set() };
  ctx.state.sheet = sheet;
  const renderPrimary = ctx.page(title, sheet, title.kind === 'series', false, slot, hint, content, { append() {} }, null);
  sheet.listeners.add(() => renderPrimary());
  const button = () => slot.children[0];
  return {
    asked, sheet, played, ctx,
    open: async () => { await ctx.openTitle(title, null); await flush(); },
    render: async () => { renderPrimary(); await flush(); },
    button: () => words(button()?.children.find((k) => k.tag === 'span')),
    hint: () => (hint.hidden ? '' : hint.textContent),
    press: async () => { button().click(); await flush(); await flush(); },
    displays: () => asked.filter((u) => /^cached \/api\/media\/\d+\/display$/.test(u)),
    releases: () => asked.filter((u) => u.includes('/releases/') || u.startsWith('prepareTitle')),
  };
}

// A catalog show: S1 E1-E3 aired, S1 E4 aired by the catalog's date unless a test says otherwise.
const showWith = (e4 = '2020-01-04') => ({ kind: 'series', id: 'tt9001', title: 'Sandbox Show', episodes: [
  { season: 1, episode: 1, released: '2020-01-01', title: 'One' }, { season: 1, episode: 2, released: '2020-01-02', title: 'Two' },
  { season: 1, episode: 3, released: '2020-01-03', title: 'Three' }, { season: 1, episode: 4, released: e4, title: 'Four' }] });
const copy = (id, s, e, position, played_at, duration = 1800) => ({ media: { id, title: `Show.S0${s}E0${e}.mkv`, browser_playable: true, size: 1 },
  season: s, episodes: [e], position, duration, played_at, hidden: false });
const status = (state, extra = {}) => ({ title: 'Sandbox Show', next_status: { season: 1, episode: 4, title: 'Four', state, media_id: null, progress: null, released: '', ...extra } });
// S1 E3 watched to the end (the file the server's next_status is about), S1 E1 on the NAS too.
const watched = () => [copy(31, 1, 1, 1800, 900), copy(33, 1, 3, 1795, 1000)];
const pack = (progress, ready) => ({ hash: 'b'.repeat(40), phase: 'downloading', label: 'Downloading', progress, dlspeed: 5e5, season: 1, episodes: [4], seasons: [1],
  files: [], stream: { ready, media: { id: 34 }, fraction: progress } });

test('N. not aired (next_status "upcoming"): the button starts over as before, and the sheet says why', async () => {
  const p = sheetPage({ title: showWith('2999-01-01'), local: watched(), display: { 33: status('upcoming', { released: '2999-01-01' }) } });
  await p.render();
  // Day 17 (U17-10, tests/d17_web.cjs): the main button says when, disabled, with Start over beside it.
  assert.equal(p.button(), 'S1 E4 airs Jan 1, 2999');
  assert.equal(p.hint(), 'S1 E4 hasn’t aired yet: it airs on Jan 1, 2999. Start over plays the show again from S1 E1.', 'before: no word on why S1 E1');
  assert.deepEqual(p.displays(), ['cached /api/media/33/display'], 'asked once, for the file watched to the end');
  await p.render(); await p.render();
  assert.equal(p.displays().length, 1, 'no loop of asks');
});

test('N. missing (aired, not on the NAS) in a catalog show: Get & play that episode, even when the catalog\'s date says not yet', async () => {
  // The catalog list on the sheet is behind (S1 E4 dated in the future); the server knows it aired.
  const p = sheetPage({ title: showWith('2999-01-01'), local: watched(), display: { 33: status('missing') } });
  await p.render();
  assert.equal(p.button(), 'Get & play S1 E4', 'before: Play S1 E1');
  assert.equal(p.hint(), 'S1 E4 isn’t in your library yet.');
});

test('N. downloading and playable now: Play, with how far it is in words', async () => {
  const p = sheetPage({ title: showWith(), local: watched(), downloads: [pack(0.4, true)], partial: false,
    display: { 33: status('downloading', { media_id: 34, progress: 0.38 }) } });
  await p.render();
  assert.equal(p.button(), 'Play S1 E4');
  assert.equal(p.hint(), 'S1 E4 is still downloading: 40% so far. It plays now, and the rest arrives as it plays.');
});

test('N. downloading, start not here yet: Play waits on that download and says so (no new copy\'s lookup)', async () => {
  const p = sheetPage({ title: showWith(), local: watched(), downloads: [pack(0.02, false)], partial: false,
    display: { 33: status('downloading', { media_id: 34, progress: 0.02 }) } });
  await p.render();
  // Day 20 (U20-5, docs/BRAND.md "Day 20: feels bought, not built"): Play, as its hint says, not "Get & play" again.
  assert.equal(p.button(), 'Play S1 E4');
  assert.equal(p.hint(), 'S1 E4 is downloading: 2% so far. Play opens it as soon as its start is here.');
  assert.deepEqual(p.releases(), [], 'a download is under way: nothing asks the sources for another copy');
});

// Bugfinder 223: the hint promised Play would open a half-done pack nothing was arriving for; Play then gave up.
test('N. downloading but stalled: the hint promises nothing Play then takes back', async () => {
  const stalled = { ...pack(0.5, false), phase: 'stalled', dlspeed: 0, wait: { stage: 'stalled', connected: false, age: 600 } };
  const p = sheetPage({ title: showWith(), local: watched(), downloads: [stalled], partial: false,
    display: { 33: status('downloading', { media_id: 34, progress: 0.5 }) } });
  await p.render();
  assert.equal(p.button(), 'Play S1 E4');
  assert.equal(p.hint(), 'S1 E4 is downloading: 50% so far, but nothing is arriving right now. Play gives it a moment, then looks for another copy.');
  assert.doesNotMatch(p.hint(), /as soon as its start is here/);
});

test('N. guards: an older server (no next_status), an episode part-watched, and a film change nothing', async () => {
  const old = sheetPage({ title: showWith('2999-01-01'), local: watched(), display: { 33: { title: 'Sandbox Show' } } });
  await old.render();
  // Day 17 (U17-10): the catalog's future date alone says when too, with Start over beside it (was Play S1 E1).
  assert.equal(old.button(), 'S1 E4 airs Jan 1, 2999');
  assert.equal(old.hint(), 'S1 E4 hasn’t aired yet: it airs on Jan 1, 2999. Start over plays the show again from S1 E1.');
  const part = sheetPage({ title: showWith(), local: [copy(33, 1, 3, 600, 1000)] });
  await part.render();
  assert.equal(part.button(), 'Resume S1 E3 · 10:00');
  assert.deepEqual(part.displays(), [], 'resuming: nothing to ask');
  const film = sheetPage({ title: { kind: 'movie', id: 'tt9002', title: 'Sandbox Film' }, local: [{ ...copy(7, 0, 0, 0, 0, 6000), season: null, episodes: [] }] });
  await film.render();
  assert.equal(film.button(), 'Play');
  assert.deepEqual(film.displays(), []);
  // The answer is about another file than the one watched last since (the viewer watched more): not used.
  const moved = sheetPage({ title: showWith('2999-01-01'), local: watched(), display: { 33: status('missing') } });
  await moved.render();
  moved.sheet.avail.local.push(copy(32, 1, 2, 1799, 2000));
  await moved.render();
  assert.equal(moved.button(), 'Play S1 E3', 'S1 E2 was watched last: the one after it, not the stale S1 E4');
});

// ---------- F: the family's favourite path (DAY16.md): search → Get & play → player; resume point carried across screens

test('F. favourite path: a search result\'s sheet offers Get & play, and one press opens the player on the copy', async () => {
  const film = { kind: 'movie', id: 'tt9002', title: 'Sandbox Film', episodes: [] };
  let n = 0;
  const p = sheetPage({
    title: film, local: [], partial: false, real: true,
    releases: { complete: true, sources: 1, choices: [{ recommended: true, alternates: [],
      release: { title: 'Sandbox.Film.1080p', provider: 'catalog_index', torrent_url: 'tok-A', availability: { level: 'good' } } }] },
    // The NAS: nothing yet; once the copy is added, its start arrives (the sequential download's stream).
    refresh: () => (++n < 2 ? { local: [], downloads: [] }
      : { local: [], downloads: [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.02, label: 'Downloading', episodes: [], seasons: [], files: [],
        stream: { ready: true, media: { id: 9 } } }] }),
  });
  await p.open(); // the search result's card opens its sheet (openTitle with the result's preview)
  await p.render();
  assert.equal(p.button(), 'Get & play');
  await p.press();
  for (let i = 0; i < 20 && !p.played.length; i++) await flush();
  assert.deepEqual(p.played, [{ id: 9, series: null }], 'the player opened on the copy being fetched');
  assert.ok(p.asked.includes('POST /api/torrents/from-result'), 'one press fetched it');
  assert.equal(p.asked.filter((a) => a === 'POST /api/torrents/from-result').length, 1, 'one copy, not two');
});

test('F. favourite path: the episode after one watched on the phone is Get & play on the laptop\'s sheet, and plays', async () => {
  let n = 0;
  const p = sheetPage({
    title: showWith(), local: watched(), partial: false, real: true, display: { 33: status('missing') },
    releases: { complete: true, sources: 1, choices: [{ recommended: true, alternates: [],
      release: { title: 'Sandbox.Show.S01E04', provider: 'catalog_index', torrent_url: 'tok-E4', availability: { level: 'good' } } }] },
    refresh: (sheet) => (++n < 2 ? { ...sheet.avail, downloads: [] }
      : { ...sheet.avail, downloads: [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.02, label: 'Downloading', season: 1, episodes: [4], seasons: [1], files: [],
        stream: { ready: true, media: { id: 34 } } }] }),
  });
  await p.render();
  assert.equal(p.button(), 'Get & play S1 E4');
  await p.press();
  for (let i = 0; i < 20 && !p.played.length; i++) await flush();
  assert.deepEqual(p.played, [{ id: 34, series: 'S1E4' }], 'the player opened on S1 E4, with its show for Up next');
});

test('F. favourite path: the point the phone saves is where the laptop\'s player opens', async () => {
  // The phone plays to 12:34 and closes: its player saves the point to the NAS (PUT /api/playback/1).
  const phone = harness.player({ position: 0, info: { mode: 'transcode' } });
  const saves = [];
  const api = phone.ctx.api;
  phone.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') saves.push(opts.json);
    return api(url, opts);
  };
  await phone.open(); await phone.answer();
  await phone.plays(0);
  const v = phone.video();
  v.currentTime = 754; v.emit('timeupdate');
  await phone.advance(2000);
  v.paused = true; v.emit('pause');
  await phone.flush();
  assert.ok(saves.length >= 1, 'the phone saved its point');
  const last = saves.at(-1);
  assert.ok(Math.abs(last.position - 754) < 1, `saved at 12:34 (${last.position})`);
  // The laptop opens the same film: its player asks the NAS for the point and starts there.
  const laptop = harness.player({ info: { mode: 'transcode' },
    saved: { position: last.position, duration: last.duration, updated_at: last.observed_at, server_time: last.observed_at + 5 } });
  await laptop.open();
  assert.equal(laptop.requests.length, 1);
  assert.ok(Math.abs(laptop.start(laptop.requests[0]) - 754) < 1, `the session starts at 12:34 (${laptop.requests[0].path})`);
  await laptop.answer();
  await laptop.plays(0);
  assert.equal(laptop.resumed(), 'Resumed at 12:34');
});
