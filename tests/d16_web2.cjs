'use strict';
// Day 16, web 2 team (docs/IOS-PLAYBACK.md "Day 16: web 2"): the day-16 user team's findings.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_web2.cjs
// E  U16-5: the end card of an episode whose next one isn't on the NAS said "S1 E4 isn't on your NAS yet" with only
//    Watch again and Close; Get & play was only the control bar's small icon. The card now offers a tap's "Get & play
//    S1 E4" (no autoplay, ring empty: the day-15 review rules); a playable or words-only next episode is as before.
// D  U16-7: the title sheet Library health's "Find another copy" opens said a green "In library" with Play on the
//    damaged S1 E1, and "Play S1 E1" said nothing. The row now says what the check found with that episode's Find
//    another copy, and the main button's words say the copy is damaged, with Find another copy beside it.
// S  U16-8: in WebKit a finger tap on a search suggestion blurred the box before its click, so the list closed and the
//    click landed on the page behind. A tap now chooses on touchend; mouse, keyboard and swipes are unchanged. The
//    owner's favourite path starts here: a tap opens the right title.
// E runs the real openPlayer (tests/player_harness.js); D runs renderTitle's real episode rows and renderPrimary in a
// vm; S runs the real attachTypeahead in a vm with WebKit's and Chrome's tap event orders.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const harness = require('./player_harness.js');

// D16_APP: another app.js to run these against (the code before this change, to see them fail there).
const SOURCE = fs.readFileSync(process.env.D16_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(setImmediate); };

// ---------- E: the end card (U16-5)

const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));

// S1 E3 of Mr Halfway (30 min), as tests/d15_review_next.cjs plays it. `status`: /display's next_status for S1 E4.
// pressPlay (Get & play's own path) waits until the test calls `t.started()`.
async function episode({ status = null, library = false } = {}) {
  const played = [], opened = [];
  let release = null;
  const t = harness.player({ position: 0, info: { mode: 'remux', duration: 1800 }, nas: harness.fakeNas({ others: [] }), context: {
    nextEpisodeAfter: () => ({ season: 1, episode: 4, title: 'Four', released: '2018-04-01' }), epShort: (s, e) => `S${s} E${e}`,
    sheetFor: () => ({ avail: {} }), refreshAvailability: async () => {}, localFor: () => null, downloadFor: () => ({ phase: 'downloading' }),
    pressPlay: (...a) => { played.push(a); return new Promise((resolve) => { release = resolve; }); },
    cachedApi: async () => ({ items: [{ name: 'Mr Halfway', title: null, files: [
      { media: { id: 1, rel_path: 'Mr Halfway/S01E03.mkv' }, season: 1, episodes: [3] }] }] }) } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx);
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => {
    if (url.endsWith('/credits')) return Promise.resolve({});
    if (!url.endsWith('/display')) return api(url, opts);
    return Promise.resolve({ title: 'Mr Halfway', subtitle: 'S1 · E3 · Three', kind: 'series', title_id: library ? null : 'tt7', season: 1,
      episode: 3, next_status: status });
  };
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...a) => (a[0]?.id === 1 && !opened.length ? realOpen(...a) : void opened.push(a));
  const series = library ? null : { title: { title: 'Mr Halfway', episodes: [] }, season: 1, episode: 3 };
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S01E03', kind: 'video', mtime: 1 }, null, series, {});
  await t.flush(); await t.answer(); await t.plays(0);
  const go = byClass(t, 'upnext-go');
  t.fills = [];
  go.style = { setProperty: (name, value) => { if (name === '--fill') t.fills.push(value); } };
  t.played = played; t.opened = opened;
  t.started = async () => { release?.(); await t.flush(); };
  t.at = async (at) => { const v = t.video(); v.currentTime = at; v.emit('timeupdate'); await t.flush(); };
  t.end = () => {
    const card = byClass(t, 'player-end'), btn = byClass(t, 'player-end-go'), next = byClass(t, 'player-end-next');
    return { shown: !card.hidden, go: btn && !btn.hidden ? t.text(btn) : null, label: btn && !btn.hidden ? btn.getAttribute('aria-label') : null,
      words: next && !next.hidden ? next.textContent : null,
      buttons: card.children.filter((b) => b.tag === 'button' && !b.hidden).map((b) => t.text(b)) };
  };
  t.goBtn = () => byClass(t, 'player-end-go');
  return t;
}
const status = (state, mediaId, progress = null) => ({ season: 1, episode: 4, title: 'Four', state, media_id: mediaId, progress, released: '2018-04-01' });

test('E. a missing next episode: the end card offers a tap\'s "Get & play S1 E4" beside Watch again and Close', async () => {
  const t = await episode({ status: status('missing', null) });
  for (const at of [1700, 1712, 1730, 1790]) await t.at(at);
  await t.toEnd();
  assert.equal(t.played.length, 0, 'the end fetched nothing by itself');
  assert.ok(t.fills.every((f) => f === '0%'), `the ring never filled (${[...new Set(t.fills)].join(', ')})`);
  assert.deepEqual(t.end(), { shown: true, go: 'Get & play S1 E4', label: 'Get & play S1 E4 · Four', words: 'S1 E4 isn’t in your library yet',
    buttons: ['Get & play S1 E4', 'Watch again', 'Close'] }, 'before: only Watch again and Close');
  t.goBtn().emit('click', { detail: 1 });
  await t.flush();
  assert.equal(t.played.length, 1, 'a tap looks for a copy (pressPlay, the title page\'s Get & play)');
  assert.deepEqual({ ...t.played[0][1] }, { season: 1, episode: 4 });
  assert.equal(t.end().go, 'Starting…', 'the tap answers at once');
  assert.equal(t.goBtn().getAttribute('aria-busy'), 'true');
  t.goBtn().emit('click', { detail: 1 }); // a second tap while it starts
  await t.flush();
  assert.equal(t.played.length, 1, 'one look for a copy, not two');
  await t.started(); // refused or nothing found: this player stays
  assert.equal(t.end().go, 'Get & play S1 E4', 'the label comes back');
  assert.equal(t.goBtn().getAttribute('aria-busy'), null);
});

test('E. the other end cards are as before: a playable download moves on, words alone stay words, a ready episode moves on', async () => {
  const dl = await episode({ status: status('downloading', 4, 0.4) });
  await dl.toEnd();
  assert.equal(dl.played.length, 1, 'a playable download: the end moves on into it (day 15 review)');
  assert.equal(dl.end().go, null);
  for (const [what, opts, words] of [
    ['another account\'s download (no media_id)', { status: status('downloading', null, 0.3) }, 'S1 E4 is still downloading to your library… 30% so far'],
    ['a show the catalog doesn\'t know, E4 missing', { status: status('missing', null), library: true }, 'S1 E4 isn’t in your library yet'],
  ]) {
    const t = await episode(opts);
    await t.toEnd();
    assert.deepEqual(t.end(), { shown: true, go: null, label: null, words, buttons: ['Watch again', 'Close'] }, what);
    assert.equal(t.played.length + t.opened.length, 0, `${what}: nothing started`);
  }
  const ready = await episode({ status: null });
  await ready.toEnd();
  assert.equal(ready.played.length, 1, 'S1 E4 on the NAS: the end moves on as before');
  assert.equal(ready.end().go, null);
});

// ---------- D: a damaged copy on its title sheet (U16-7)

// A small DOM: compound selectors (tag, .class, [attr], [attr="v"], [attr=v]), parents, dataset, select values, focus.
function dom() {
  const document = { activeElement: null, body: null, createElement: () => ({ canPlayType: () => '' }) };
  const parse = (sel) => {
    const tag = /^[a-z]+/.exec(sel)?.[0] ?? null;
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map((m) => m[1]);
    const attrs = [...sel.matchAll(/\[([\w-]+)(?:="([^"]*)"|=([^\]]*))?\]/g)].map((m) => [m[1], m[2] ?? m[3]]);
    const not = /:not\(\[disabled\]\)/.test(sel);
    return (n) => (!tag || n.tag === tag) && classes.every((c) => n.classes().includes(c))
      && attrs.every(([k, v]) => (v === undefined ? k in n.attrs : String(n.attrs[k]) === v)) && (!not || !n.disabled);
  };
  const kebab = (k) => k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);
  class El {
    constructor(tag, attrs = {}, kids = []) {
      this.tag = tag; this.attrs = {}; this.listeners = {}; this.parent = null; this.kids = []; this.style = {};
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      for (const [k, v] of Object.entries(attrs ?? {})) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'dataset') Object.assign(this.dataset, v);
        else if (k.startsWith('on')) this.addEventListener(k.slice(2), v);
        else this.attrs[k] = v === true ? '' : String(v);
      }
      this.append(...kids);
    }
    classes() { return String(this.attrs.class ?? '').split(/\s+/).filter(Boolean); }
    get hidden() { return 'hidden' in this.attrs; }
    set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get disabled() { return 'disabled' in this.attrs; }
    set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
    get dataset() {
      const el = this;
      return new Proxy({}, {
        get: (_, k) => el.attrs[`data-${kebab(String(k))}`],
        set: (_, k, v) => { el.attrs[`data-${kebab(String(k))}`] = String(v); return true; },
      });
    }
    get value() { return this.tag === 'select' ? this.attrs.value ?? this.children[0]?.attrs.value ?? '' : this.attrs.value ?? ''; }
    set value(v) { this.attrs.value = String(v); }
    get selectedOptions() { return this.children.filter((o) => o.attrs.value === this.value); }
    get children() { return this.kids.filter((k) => k instanceof El); }
    get childNodes() { return [...this.kids]; } // round 11: the sheet's one main button takes a redraw's words from them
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
    matches(sel) { return parse(sel)(this); }
    closest(sel) { const test = parse(sel); let n = this; while (n && !test(n)) n = n.parent; return n ?? null; }
    contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
    focus() { document.activeElement = this; }
    scrollIntoView() {}
  }
  const h = (tag, attrs, ...kids) => new El(tag, attrs, kids);
  return { document, El, h };
}

// The health check's answer (/api/health) for S1 E1 of the show, or the film: the sandbox's faked damaged row.
const TRUNCATED = { id: 31, title: 'Sandbox Show', subtitle: 'S1 E1', status: 'bad', size: 1, checked_at: 1,
  issues: [{ code: 'truncated', severity: 'bad', message: 'The file stops at 12:04 of 45:00; the rest is missing' }],
  replace: { kind: 'series', title_id: 'tt9001', season: 1, episode: 1 }, played: [] };
const AUDIO = { ...TRUNCATED, id: 32, subtitle: 'S1 E2', status: 'warning',
  issues: [{ code: 'audio_ends', severity: 'warning', message: 'Audio stops at 40:01 of 45:00, near the end (the credits may be silent)' }] };
const copy = (id, s, e, position = 0, played_at = 0) => ({ media: { id, title: `Show.S0${s}E0${e}.mkv`, browser_playable: true, size: 1 },
  season: s, episodes: [e], position, duration: 2700, played_at, hidden: false });
const ep = (n) => ({ season: 1, episode: n, title: ['One', 'Two', 'Three'][n - 1], released: `2020-01-0${n}` });
const SHOW = { kind: 'series', id: 'tt9001', title: 'Sandbox Show', episodes: [ep(1), ep(2), ep(3)] };

// The shared helpers both D pages need: the real localFor, playButton, primaryTarget, the health words.
const commonScript = () => `const responses = new Map(); const HEALTH_URL = "/api/health";
    ${between('const epShort = ', '\n')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('function localFor(', '// "Resume" / "Stopped at"')}
    ${between('function episodeView(', 'const rightsKey = ')}
    ${between('const RESUME_FROM = ', '\n')}
    ${between('function isResumable(', '// An episode row\'s watch state')}
    ${between('function resumeLeft(', '// Hiding keeps the resume point')}
    ${between('function episodeSeen(', 'function playButton(')}
    ${between('function playButton(', '// A slow action says so')}
    ${between('function primaryTarget(', '// The aired episode after')}
    ${between('function healthProblem(', 'const warmedPlayback')}`;

// renderTitle's episode list as it is (the block from `let renderEpisodes` to the details skeleton), the rest stubbed.
// `admin`: bugfinder #273, only the administrator hears of a copy that plays but may glitch (healthProblem).
function episodeRows({ local, health, show = SHOW, unfinished, admin = false }) {
  const { document, El, h } = dom();
  const chooser = [], plays = [];
  const ctx = vm.createContext({
    document, h, icon: () => h('svg'), Map, Set, Promise, URLSearchParams,
    openPlayer: (media) => plays.push(media.id), pressing: () => {}, pressPlay: async () => {}, warmOnIntent() {}, openCompletionPlan() {}, warmCompletion() {},
    followState: () => null, fmtWhen: () => '', fmtDay: () => 'Jan 1, 2020', libraryEpisodes: () => ({ episodes: local.length, specials: 0 }),
    episodeCount: (n) => `${n} episodes`, releaseUrl: (title, t) => `/releases/${t.season}/${t.episode}`, rightsRemembered: () => true,
    releaseChoices: async () => null, PLAY_LOOK_MS: 1, $: () => null, renderPrimary() {},
    RESUME_FROM: 10, resumeLeft: () => '20 min left', // #298: a started row shows where the person is (episodeSeen)
  });
  vm.runInContext(`${commonScript()}
    ${between('function startCost(', 'async function releaseChoices(')}
    ${between('const GET_WAIT', '// A release in a member')}
    ${between('function plural(', '// A season pack')}
    const state = { admin: ${admin} };
    function rows(title, sheet, openChooser) {
      state.sheet = sheet;
      const isSeries = true, detailsPending = false, content = h('div'), main = h('div');
      content.root = true; content.append(main);
      ${between('  let renderEpisodes = () => {};', '  } else if (isSeries && detailsPending) {')}
      }
      return { main, renderEpisodes };
    }
    this.rows = rows; this.responses = responses; this.HEALTH_URL = HEALTH_URL;`, ctx);
  if (health) ctx.responses.set(ctx.HEALTH_URL, { data: { items: health }, at: Date.now() });
  const sheet = { avail: { partial: false, local, downloads: [], summary: { ready: local.length, downloading: 0, missing: 3 - local.length, total: 3, seasons: 1 },
    episodes: [1, 2, 3].map((n) => ({ season: 1, episode: n, status: local.some((m) => m.episodes.includes(n)) ? 'ready' : 'missing' })), unfinished } };
  const { main } = ctx.rows(show, sheet, (target) => chooser.push({ ...target }));
  const row = (n) => main.querySelector(`[data-ep="1:${n}"]`);
  return {
    chooser, plays, row,
    look: (n) => {
      const state = row(n).querySelector('.episode-state');
      return { state: state?.textContent ?? null, cls: state?.classes().find((c) => c.startsWith('is-')) ?? null,
        buttons: row(n).querySelectorAll('button').map((b) => b.getAttribute('aria-label')) };
    },
    replace: (n) => row(n).querySelector('[data-row="replace"]'),
  };
}

// Day 28 round 2 (docs/UI.md; the blind judges preferred rival episode lists for their pictures and synopses).
test('day 28: an episode here shows its frame and synopsis; one not here has neither frame nor a state line; names stay', () => {
  const show = { ...SHOW, episodes: SHOW.episodes.map((e) => ({ ...e, overview: `What happens in ${e.title}.` })) };
  const p = episodeRows({ local: [{ ...copy(31, 1, 1), media: { ...copy(31, 1, 1).media, mtime: 7 } }], health: [], show });
  const img = p.row(1).querySelector('.episode-thumb').querySelector('img');
  assert.ok(img, 'before: no picture in an episode row');
  assert.equal(img.getAttribute('src'), '/api/media/31/thumbnail?v=7', 'the cached frame Continue cards use');
  assert.equal(img.getAttribute('loading'), 'lazy');
  assert.equal(p.row(1).querySelector('.episode-overview').textContent, 'What happens in One.');
  assert.equal(p.row(3).querySelector('.episode-thumb'), null, 'nothing to show for an episode not on the NAS');
  assert.equal(p.row(3).querySelector('.episode-overview').textContent, 'What happens in Three.');
  assert.deepEqual(p.look(1).buttons, ['Play S1 E1 One']);
  assert.ok(p.look(3).buttons.some((b) => /^Get and play S1 E3 Three/.test(b)), p.look(3).buttons.join());
  // Guard: an episode with no synopsis draws no empty paragraph.
  assert.equal(episodeRows({ local: [copy(31, 1, 1)], health: [] }).row(1).querySelector('.episode-overview'), null);
});

test('D. the damaged episode\'s row says Damaged (day 32: plain, once), with its own Find another copy', () => {
  const p = episodeRows({ local: [copy(31, 1, 1), copy(32, 1, 2)], health: [TRUNCATED, AUDIO], admin: true });
  assert.deepEqual(p.look(1), { state: 'Damaged', cls: 'is-damaged',
    buttons: ['Find another copy of S1 E1 One', 'Play S1 E1 One'] }, 'before: a green "In library" and Play only');
  assert.deepEqual(p.look(2), { state: 'Possible problem', cls: 'is-damaged',
    buttons: ['Find another copy of S1 E2 Two', 'Play S1 E2 Two'] });
  p.replace(1).click();
  assert.deepEqual(p.chooser, [{ season: 1, episode: 1 }], 'the chooser opens on that episode (its strip says the copy has a problem)');
  // Play stays: the damage may be minutes in.
  assert.match(p.look(1).buttons.at(-1), /^Play S1 E1/); // day 26: episode Play buttons name the episode
  // Bugfinder #273: anyone else sees a copy that plays to its end as just ready (here sound that stops in the credits),
  // with no damage word and no Find another copy. A copy that stops short is everyone's news (desk review r1, below).
  const member = episodeRows({ local: [copy(31, 1, 1), copy(32, 1, 2)], health: [TRUNCATED, AUDIO] });
  assert.deepEqual(member.look(1), p.look(1), 'the copy that stops at 12:04: the same row as the administrator\'s');
  assert.deepEqual(member.look(2), { state: 'Ready', cls: 'is-ready', buttons: ['Play S1 E2 Two'] });
});

// Desk review r1 of #1126: a flaw that spoils the evening stays everyone's, with its words and Find another copy: a
// copy that stops short, has no sound (either finding app/health.py makes), no picture, or is empty (0 bytes, which the
// check also calls unreadable). One render per reason, a member's episode row and Play.
for (const [reason, status, message, label, words] of [
  ['truncated', 'bad', 'The file stops at 12:04 of 45:00; the rest is missing', 'Damaged', 'This copy of S1 E1 stops at 12:04.'],
  ['no_audio', 'bad', 'There is no sound in this file', 'Damaged', 'This copy of S1 E1 is damaged.'],
  ['no_audio', 'warning', 'This video has no sound track', 'Possible problem', 'This copy of S1 E1 may have a problem.'],
  ['no_video', 'bad', 'There is no picture in this video file', 'Damaged', 'This copy of S1 E1 is damaged.'],
  ['empty', 'unreadable', 'The file is empty (0 bytes)', 'Unreadable', 'This copy of S1 E1 can’t be read.'],
]) {
  test(`#1126 r1: a member still sees a copy with ${reason} (${status}): its words and Find another copy`, () => {
    const health = [{ ...TRUNCATED, status, issues: [{ code: reason, severity: status === 'unreadable' ? 'bad' : status, message }] }];
    const row = episodeRows({ local: [copy(31, 1, 1)], health });
    assert.deepEqual(row.look(1), { state: label, cls: 'is-damaged', buttons: ['Find another copy of S1 E1 One', 'Play S1 E1 One'] });
    row.replace(1).click();
    assert.deepEqual(row.chooser, [{ season: 1, episode: 1 }], 'that episode\'s chooser');
    const play = primary({ title: SHOW, local: [copy(31, 1, 1)], health });
    assert.deepEqual(play.buttons(), ['Play S1 E1', 'Find another copy']);
    assert.equal(play.hint(), words);
  });
}

test('day 33: decoding errors are said calmly, once, with no clocks and none of the check\'s technical words (the check\'s line stays on the line\'s title)', () => {
  const glitchy = { ...TRUNCATED, status: 'bad', issues: [{ code: 'decode_errors', severity: 'bad',
    message: '3 decoding errors in short samples at 9:49, 49:07, 1:28:25; the picture or sound may glitch there' }] };
  const p = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [glitchy], admin: true });
  assert.equal(p.hint(), 'This copy of S1 E1 may glitch briefly in a few places.');
  assert.match(p.hintTitle(), /short samples at 9:49, 49:07, 1:28:25/, 'the check\'s own line, with the times, is one hover away');
  const one = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [{ ...glitchy, issues: [{ ...glitchy.issues[0], message: '1 decoding error in short samples at 9:49; the picture or sound may glitch there' }] }], admin: true });
  assert.equal(one.hint(), 'This copy of S1 E1 may glitch briefly in one place.');
  assert.match(one.hintTitle(), /short samples at 9:49;/);
  const two = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [{ ...glitchy, issues: [{ ...glitchy.issues[0], message: '2 decoding errors in short samples at 9:49, 49:07; the picture or sound may glitch there' }] }], admin: true });
  assert.equal(two.hint(), 'This copy of S1 E1 may glitch briefly in a couple of places.');
  assert.ok(!/decoding|samples|Damaged|\d:\d\d/.test(p.hint()), 'no clocks, no technical words');
  // Bugfinder #273: the administrator's detail is a tap away too (a phone has no hover), and a second tap goes back.
  p.tapHint();
  assert.match(p.hint(), /short samples at 9:49, 49:07, 1:28:25/);
  p.tapHint();
  assert.equal(p.hint(), 'This copy of S1 E1 may glitch briefly in a few places.');
  // Anyone else: no line at all, the copy plays (a viewer thought the TV was broken).
  const member = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [glitchy] });
  assert.equal(member.hint(), '');
  assert.equal(member.hintTitle(), '');
  assert.deepEqual(member.buttons(), ['Play S1 E1']);
});

test('day 32 round 2: a copy that stops short says where; an "info" finding is no problem; the versions list tags a damaged copy', () => {
  const decode = { code: 'decode_errors', severity: 'bad', message: '3 decoding errors in short samples at 9:49, 49:07, 1:28:25; the picture or sound may glitch there' };
  const both = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [{ ...TRUNCATED, issues: [decode, ...TRUNCATED.issues] }], admin: true });
  assert.equal(both.hint(), 'This copy of S1 E1 stops at 12:04.', 'the film ends there; the glitches before it are not the news');
  const info = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [{ ...TRUNCATED, status: 'warning', issues: [{ ...TRUNCATED.issues[0], severity: 'info' }] }], admin: true });
  assert.equal(info.hint(), 'This copy of S1 E1 may have a problem.', 'healthLine skips "info"; so do the words');
  const tag = vm.runInNewContext(`${between('function healthProblem(', 'const warmedPlayback')}; damageTag`, { responses: new Map() });
  assert.equal(tag(TRUNCATED), 'Incomplete');
  assert.equal(tag({ ...TRUNCATED, issues: [decode] }), 'May glitch');
  assert.equal(tag({ ...TRUNCATED, issues: [decode, ...TRUNCATED.issues] }), 'Incomplete');
  assert.equal(tag({ status: 'unreadable', issues: [] }), 'Can’t be read');
  assert.equal(tag(AUDIO), 'May have a problem');
  // (The version list itself is drawn and checked in real Chrome: tests/d32_ui_sheet_browser.cjs G4.)
  assert.ok(!SOURCE.includes('health-note'), 'no second card');
});

test('D. guards: a healthy copy, a member or a server without the health answer, and a missing episode are as before', () => {
  // Day 28 (docs/UI.md): a healthy row has no state line; its button (Play, Get & play) says which it is.
  const fine = episodeRows({ local: [copy(31, 1, 1)], health: [] });
  assert.deepEqual(fine.look(1), { state: 'Ready', cls: 'is-ready', buttons: ['Play S1 E1 One'] }); // round 10 area 5: a row here says so (one ▶ for all)
  const unknown = episodeRows({ local: [copy(31, 1, 1)], health: null }); // not loaded yet, or refused
  assert.deepEqual(unknown.look(1), { state: 'Ready', cls: 'is-ready', buttons: ['Play S1 E1 One'] });
  const other = episodeRows({ local: [copy(31, 1, 1)], health: [{ ...TRUNCATED, id: 99 }] }); // another file's problem
  assert.equal(other.look(1).state, 'Ready', 'its own copy is fine (round 10 area 5: a row here says so)');
  // Day 37 (every row had the same ▶): a row not here in a show partly here says so, in quiet grey; #309: in the
  // words of what its ▶ does (before: "Not downloaded", no hint that a tap starts it).
  assert.equal(other.look(3).state, 'Get & play');
  assert.equal(other.look(3).cls, 'is-absent', 'no warning colour');
  assert.ok(other.look(3).buttons.some((b) => /^Get and play S1 E3/.test(b)), other.look(3).buttons.join());
  assert.equal(other.replace(3), null);
});

// renderPrimary in a vm, as tests/d16_web.cjs's sheetPage runs it.
function primary({ title, local, health, unfinished, wait = '', admin = false }) {
  const { document, El, h } = dom();
  const chooser = [];
  const content = new El('div');
  content.root = true;
  const ctx = vm.createContext({
    URLSearchParams, Promise, Map, Set, console: { warn() {}, log() {} },
    api: async (url) => (url.startsWith('/api/playback/') ? { position: 0, duration: 0, updated_at: 0 } : {}),
    cachedApi: async () => title, h, icon: () => h('svg'), document, $: () => new El('div'),
    navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test' }, greedyWanted: () => false, ensureHls: () => Promise.resolve(), hevcParam: () => '',
    preloadPlayerEngine() {}, // day 29: warmPlayback's script head start is this one call now
    getUnavailable: () => null, GET_WAIT: 'Plays while it downloads.', getWait: () => wait, openChooser: (target) => chooser.push(target && { ...target }), renderEpisodes() {}, lateEpisodes() {},
    whenFree: (draw) => draw(), // day 48: no press in progress here
    prepareTitle: () => Promise.resolve(), openPlayer() {}, pressing() {}, pressPlay() {}, toast() {}, requestAnimationFrame() {},
  });
  vm.runInContext(`${commonScript()}
    let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: ${admin}, titleSeq: 0 };
    ${between('const savedKey = ', '// Public release searches are expensive')}
    ${between('const DAY_FORMAT = ', '\n}\n')}\n}
    ${between('const warmStarts = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple")')}
    function page(title, sheet, isSeries, detailsPending, primarySlot, playHint, content, main, section) {
      ${between('\n  main.append(section);\n', '  // A damaged copy says so where it is offered')}
      return renderPrimary;
    }
    this.page = page; this.state = state; this.responses = responses; this.HEALTH_URL = HEALTH_URL;`, ctx);
  if (health) ctx.responses.set(ctx.HEALTH_URL, { data: { items: health }, at: Date.now() });
  const slot = h('span', { class: 'primary-slot' });
  const hint = h('p', { class: 'play-hint', role: 'status', hidden: true });
  content.append(slot, hint);
  const sheet = { key: `${title.kind}/${title.id}`, title, avail: { local, downloads: [], partial: false, unfinished }, failed: false, listeners: new Set(), tracked: new Set() };
  ctx.state.sheet = sheet;
  const renderPrimary = ctx.page(title, sheet, title.kind === 'series', false, slot, hint, content, { append() {} }, null);
  renderPrimary();
  return {
    chooser,
    buttons: () => slot.children.map((b) => b.querySelector('span')?.textContent ?? b.textContent),
    hint: () => (hint.hidden ? '' : hint.textContent),
    hintTitle: () => hint.title ?? '',
    tapHint: () => hint.onclick?.(),
    replace: () => slot.querySelector('[data-row="replace"]'),
  };
}

test('D. "Play S1 E1" on a damaged copy says so, with Find another copy for that episode beside it', () => {
  const p = primary({ title: SHOW, local: [copy(31, 1, 1), copy(32, 1, 2)], health: [TRUNCATED], admin: true });
  assert.deepEqual(p.buttons(), ['Play S1 E1', 'Find another copy'], 'before: Play S1 E1 alone');
  assert.equal(p.hint(), 'This copy of S1 E1 stops at 12:04.',
    'before: no word');
  p.replace().click();
  assert.deepEqual(p.chooser, [{ season: 1, episode: 1 }]);
  // A film's possible problem, in its own words.
  const film = { kind: 'movie', id: 'tt9002', title: 'Sandbox Film', episodes: [] };
  const f = primary({ title: film, local: [{ ...copy(7, 0, 0), season: null, episodes: [] }],
    health: [{ ...AUDIO, id: 7, subtitle: '' }], admin: true });
  assert.deepEqual(f.buttons(), ['Play', 'Find another copy']);
  assert.equal(f.hint(), 'This copy may have a problem.');
  f.replace().click();
  assert.deepEqual(f.chooser, [null], 'the film\'s chooser');
  // Bugfinder #273: anyone else's Play on a copy that plays to its end (sound that stops in the credits) says nothing.
  const member = primary({ title: SHOW, local: [copy(31, 1, 1), copy(32, 1, 2)], health: [{ ...AUDIO, id: 31, subtitle: 'S1 E1' }] });
  assert.deepEqual(member.buttons(), ['Play S1 E1']);
  assert.equal(member.hint(), '');
});

// Day 47 PR B (docs/PLAY-NOW.md "Day 47: an unfinished copy isn't yours yet"): the server leaves a copy that never
// finished downloading out of `local` and names its episodes in `unfinished`; the page says why Play gets it again.
test('day 47: a copy that never finished says so on the main button and its episode row; a copy here wins', () => {
  const half = [{ season: 1, episodes: [1] }];
  const p = primary({ title: SHOW, local: [], health: [], unfinished: half });
  assert.equal(p.hint(), 'S1 E1 didn’t finish downloading. Play gets it again.', 'before: no word, as if it were never here');
  // Day 47 R2 (the lead): the one line stands in for "Plays while it downloads." (a contradiction next to it); a
  // different wait is still said. #309 (fewer words): a plain Get & play has no line either.
  const waits = (wait, unfinished) => primary({ title: SHOW, local: [], health: [], unfinished, wait }).hint();
  assert.equal(waits('Plays while it downloads.', half), 'S1 E1 didn’t finish downloading. Play gets it again.');
  assert.equal(waits('Usually starts in seconds.', half), 'S1 E1 didn’t finish downloading. Play gets it again. Usually starts in seconds.');
  assert.equal(waits('Plays while it downloads.', []), '', '#309: the usual wait is only the tooltip');
  assert.ok(/^Get/.test(p.buttons()[0]), p.buttons().join());
  const rows = episodeRows({ local: [], health: [], unfinished: half });
  assert.equal(rows.look(1).state, 'Didn’t finish. Get it again.', 'before: "Not downloaded"');
  assert.equal(rows.look(1).cls, 'is-absent', 'quiet grey, not a warning');
  assert.ok(rows.look(1).buttons.some((b) => /^Get and play S1 E1/.test(b)), rows.look(1).buttons.join());
  assert.equal(rows.look(2).state, null, 'another episode keeps its words (none: nothing of the show is here)');
  // Guards: another good copy of S1 E1 is here (it plays), and a film's unfinished copy has no season.
  const both = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [], unfinished: half });
  assert.deepEqual(both.buttons(), ['Play S1 E1']);
  assert.equal(both.hint(), '');
  assert.equal(episodeRows({ local: [copy(31, 1, 1)], health: [], unfinished: half }).look(1).state, 'Ready');
  const film = { kind: 'movie', id: 'tt9002', title: 'Sandbox Film', episodes: [] };
  const f = primary({ title: film, local: [], health: [], unfinished: [{ season: null, episodes: [] }] });
  assert.equal(f.hint(), 'This film didn’t finish downloading. Play gets it again.');
  assert.equal(primary({ title: film, local: [], health: [], unfinished: [{ season: null, episodes: [] }], wait: 'Plays while it downloads.' }).hint(),
    'This film didn’t finish downloading. Play gets it again.');
});

// Round 3 of #1053 (desk r1, point 2): the lookup's answer redraws the hint one event-loop turn later; it put "Plays
// while it downloads." back next to "didn't finish downloading". Awaited here, so the redraw is what's read.
test('day 47: the lookup\'s redraw keeps the one line (no "Plays while it downloads." beside it)', async () => {
  const half = [{ season: 1, episodes: [1] }];
  const turn = () => new Promise((resolve) => setImmediate(resolve));
  const p = primary({ title: SHOW, local: [], health: [], unfinished: half, wait: 'Plays while it downloads.' });
  await turn();
  assert.equal(p.hint(), 'S1 E1 didn’t finish downloading. Play gets it again.');
  const other = primary({ title: SHOW, local: [], health: [], unfinished: half, wait: 'Usually starts in seconds.' });
  await turn();
  assert.equal(other.hint(), 'S1 E1 didn’t finish downloading. Play gets it again. Usually starts in seconds.', 'other waits stay');
  const plain = primary({ title: SHOW, local: [], health: [], unfinished: [], wait: 'Plays while it downloads.' });
  await turn();
  assert.equal(plain.hint(), '', '#309: a plain Get & play has no line (the wait is its tooltip)');
});

test('D. guards: a healthy copy, no health answer, and an unreadable copy\'s plain words', () => {
  const fine = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [] });
  assert.deepEqual(fine.buttons(), ['Play S1 E1']);
  assert.equal(fine.hint(), '');
  const none = primary({ title: SHOW, local: [copy(31, 1, 1)], health: null });
  assert.deepEqual(none.buttons(), ['Play S1 E1']);
  const unreadable = primary({ title: SHOW, local: [copy(31, 1, 1)], health: [{ ...TRUNCATED, status: 'unreadable', issues: [] }] });
  assert.equal(unreadable.hint(), 'This copy of S1 E1 can’t be read.', 'no "Unreadable: Unreadable"');
  // (A member's page, bugfinder #273: a copy that can't be read at all is everyone's news, in one short sentence.)
});

// ---------- S: a finger tap on a search suggestion (U16-8), the owner's favourite path's first step

// The real attachTypeahead on a fake box. `tap(option, engine)` sends what the engine sends for a finger tap and does
// what it does by default: WebKit (the user team's 3/3 log) pointerdown, touchstart, pointerup, touchend, then the
// compatibility mousedown, whose default moves the focus (the box blurs: focusout), then click on what is under the
// finger then (the page behind if the list has closed). A cancelled touchend sends no mouse events and no click. Chrome
// sends no compatibility mouse events after a cancelled pointerdown, only the click.
function typeahead() {
  const { document, El, h } = dom();
  const opened = [], searched = [];
  const pending = [];
  const ctx = vm.createContext({
    document, h, icon: () => h('svg'), Promise, Map, Set, URLSearchParams, AbortController,
    setTimeout: (fn) => { pending.push(fn); return pending.length; }, clearTimeout() {},
    localSuggest: () => new Promise(() => {}), // day 24's local index never answers here (tests/d24_suggest.cjs)
    searchGroup: async (key, q) => ({ items: key === 'movie' ? [{ title: 'The Matrix', year: '1999', id: 'tt0133093', kind: 'movie', match: 'exact' },
      { title: 'The Matrix Reloaded', year: '2003', id: 'tt0234215', kind: 'movie', match: 'prefix' }] : [], corrected: '' }),
    openSearchHit: (key, item) => opened.push(`${key}:${item.title}`), submitSearch: (q) => searched.push(q), clearSearch() {},
    state: { view: 'home' }, sessionGeneration: 0,
  });
  vm.runInContext(`const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
    ${between('const SEARCH_GROUPS = [', '// Cards a results group shows.')}
    ${between('function librarySplit(', '// The groups\' order')}
    ${between('const SEARCH_MATCH_RANK = ', 'const search = ')}
    const search = { seq: 0, suggestSeq: 0, timer: null };
    ${between('// Typeahead suggestions, for the app bar box', 'function submitSearch(')}
    this.attachTypeahead = attachTypeahead;`, ctx);
  const form = new El('form'), input = new El('input'), list = new El('div', { id: 'search-suggest', role: 'listbox', hidden: true });
  form.append(input, list);
  input.focus = () => { document.activeElement = input; };
  ctx.attachTypeahead(form, input, list);
  const send = (node, name, event = {}) => {
    let prevented = false;
    const e = { target: node, touches: [], changedTouches: [], preventDefault() { prevented = true; }, ...event };
    for (let n = node; n; n = n.parent) for (const fn of n.listeners[name] ?? []) fn(e); // bubbles
    return prevented;
  };
  const behind = [];
  const at = (x, y) => [{ clientX: x, clientY: y }];
  return {
    opened, searched, list, input, behind,
    type: async (q) => {
      input.focus(); input.value = q; send(input, 'input');
      while (pending.length) pending.shift()();
      await flush();
    },
    options: () => list.querySelectorAll('[role=option]'),
    tap: (option, engine = 'webkit', { move = 0 } = {}) => {
      send(option, 'pointerdown');
      send(option, 'touchstart', { touches: at(100, 100) });
      if (move) send(option, 'touchmove', { touches: at(100, 100 + move) });
      send(option, 'pointerup');
      if (send(option, 'touchend', { changedTouches: at(100, 100 + move) })) return 'cancelled';
      if (move) return 'scrolled'; // a swipe sends no click
      if (engine === 'webkit' && !send(option, 'mousedown')) {
        document.activeElement = null;
        send(input, 'focusout', { relatedTarget: null });
      }
      if (list.hidden) { behind.push('click'); return 'behind'; }
      send(option, 'click');
      return 'clicked';
    },
    // A mouse: a cancelled pointerdown sends no mousedown (Pointer Events), so the box keeps its focus as before.
    mouse: (option) => {
      if (!send(option, 'pointerdown') && !send(option, 'mousedown')) {
        document.activeElement = null;
        send(input, 'focusout', { relatedTarget: null });
      }
      if (list.hidden) { behind.push('click'); return 'behind'; }
      send(option, 'click');
      return 'clicked';
    },
    key: (key) => send(input, 'keydown', { key, stopPropagation() {} }),
  };
}

test('S. favourite path: a WebKit finger tap on a suggestion opens that title, not the page behind', async () => {
  const p = await typeahead();
  await p.type('the matrix');
  const options = p.options();
  assert.equal(options[0].textContent.startsWith('The Matrix'), true, 'the suggestions are up');
  p.tap(options[0], 'webkit');
  assert.deepEqual(p.opened, ['movie:The Matrix'], 'before: the box blurred, the list closed, and the tap landed behind it');
  assert.deepEqual(p.behind, []);
  assert.equal(p.list.hidden, true, 'the list closes as it opens the title');
  // The second suggestion opens the second title.
  const q = await typeahead();
  await q.type('the matrix');
  q.tap(q.options()[1], 'webkit');
  assert.deepEqual(q.opened, ['movie:The Matrix Reloaded']);
  // Chrome's tap: once, not twice.
  const c = await typeahead();
  await c.type('the matrix');
  c.tap(c.options()[0], 'chrome');
  assert.deepEqual(c.opened, ['movie:The Matrix']);
});

test('S. a mouse click, the keyboard, "See all results" and a swipe are as before', async () => {
  const m = await typeahead();
  await m.type('the matrix');
  assert.equal(m.mouse(m.options()[1]), 'clicked');
  assert.deepEqual(m.opened, ['movie:The Matrix Reloaded'], 'a click chooses once');
  const k = await typeahead();
  await k.type('the matrix');
  k.key('ArrowDown'); k.key('Enter');
  assert.deepEqual(k.opened, ['movie:The Matrix']);
  const all = await typeahead();
  await all.type('the matrix');
  all.tap(all.options().at(-1), 'webkit');
  assert.deepEqual(all.searched, ['the matrix'], '"See all results" by a tap');
  assert.deepEqual(all.opened, []);
  const swipe = await typeahead();
  await swipe.type('the matrix');
  assert.equal(swipe.tap(swipe.options()[0], 'webkit', { move: 40 }), 'scrolled');
  assert.deepEqual(swipe.opened, [], 'a finger scrolling the list opens nothing');
  assert.equal(swipe.list.hidden, false, 'and the list stays up');
});
