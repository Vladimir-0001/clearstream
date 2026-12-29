'use strict';
// Day 12, player team (docs/IOS-PLAYBACK.md "Day 12: player"). Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d12_player.cjs
// R1  "Resumed at 0:21 · Start over" steps aside while a player menu is open (it covered the Quality menu's note on a
//     phone) and comes back when the menu closes, unless its 8 s are over or a seek ended it
// F2  the title sheet's "Resume S2 E2 · 0:54" takes the saved point (/api/playback/ID) when it is newer than the
//     library list's, so it names the second the other screen saved
// L3  U11-11: opening a show whose button says "Resume S2 E2" asked the release index for S1 E1. Now the sheet asks
//     only for what Play would fetch (the episode, or the film), and nothing when it is on the NAS
// R1 runs the real openPlayer in the shared harness; F2 and L3 run app.js's real openTitle, warmReleases,
// warmPlayback and renderPrimary (with the real primaryTarget, localFor, playButton, isResumable and fmtClock).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const harness = require('./player_harness.js');

// ---------- R1: the resumed notice and the menus

const notice = (t) => t.elements.find((e) => e.attrs?.class === 'player-resumed');
const menuButton = (t, name) => t.elements.find((e) => e.tag === 'button' && e.attrs?.['aria-haspopup'] === 'menu'
  && String(e.attrs['aria-label'] ?? '').startsWith(name));
const toggle = async (t, name) => { menuButton(t, name).emit('click', { detail: 1 }); await t.flush(); };

async function resumedAt600(options = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, ...options });
  await t.open(); await t.answer();
  return t;
}

test('R1. the notice steps aside while Quality is open, and comes back when it closes', async () => {
  const t = await resumedAt600();
  await t.plays(600);
  assert.equal(t.resumed(), 'Resumed at 10:00');
  assert.equal(notice(t).hidden, false, 'shown once the picture plays');
  await toggle(t, 'Quality');
  assert.equal(t.menu('Quality').open, true);
  assert.equal(notice(t).hidden, true, 'before: drawn over the open menu (notlower2/04-menu.png)');
  await toggle(t, 'Quality');
  assert.equal(t.menu('Quality').open, false);
  assert.equal(notice(t).hidden, false, 'back, with its Start over, while its 8 s last');
});

test('R1. a choice that closes the menu brings it back too; a menu open when the picture starts keeps it aside', async () => {
  const t = await resumedAt600();
  await toggle(t, 'Playback speed');
  await t.plays(600);
  assert.equal(notice(t).hidden, true, 'the picture started under an open menu: not drawn over it');
  t.menu('Playback speed').element.children.find((c) => c.textContent === '1.5x').emit('click', { detail: 1 });
  await t.flush();
  assert.equal(t.menu('Playback speed').open, false);
  assert.equal(notice(t).hidden, false);
});

test('R1. guard: ended by its 8 s or by a seek, a menu closing later doesn\'t bring it back', async () => {
  // Its 8 s (the harness normally never runs hideResumed).
  const t = await resumedAt600({ ignore: [] });
  await t.plays(600);
  await toggle(t, 'Quality');
  await t.advance(8100, { answer: false });
  await toggle(t, 'Quality');
  assert.equal(notice(t).hidden, true, 'its 8 s ran out while the menu was open');
  // A seek elsewhere.
  const s = await resumedAt600();
  await s.plays(600);
  await toggle(s, 'Quality');
  const v = s.video();
  v.currentTime = 1200; v.emit('seeking'); await s.flush();
  await toggle(s, 'Quality');
  assert.equal(notice(s).hidden, true, 'a seek ended it');
  // Start over.
  const o = await resumedAt600();
  await o.plays(600);
  o.elements.find((e) => e.tag === 'button' && e.textContent === 'Start over').emit('click');
  await o.flush();
  await toggle(o, 'Quality'); await toggle(o, 'Quality');
  assert.equal(notice(o).hidden, true);
});

// ---------- F2 and L3: the title sheet

const SOURCE = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
// Round 11 area 11: the sheet's one main button takes each redraw's attributes and words, so a node has them.
const node = (tag, attrs, ...kids) => ({ tag, attrs: { ...attrs }, dataset: {}, kids: kids.flat(), addEventListener() {}, focus() {},
  get title() { return this.attrs.title; }, set title(v) { this.attrs.title = v; },
  getAttribute(k) { return this.attrs[k] ?? null; }, setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; },
  get textContent() { return words(this); }, get childNodes() { return this.kids; }, replaceChildren(...k) { this.kids = k; } });
const words = (n) => (typeof n === 'string' ? n : (n?.kids ?? []).map(words).join(''));

// The sheet: the real functions in a vm, with the page around them faked. `saved`: /api/playback/ID's answer.
function sheetPage({ title, local, saved = null }) {
  const asked = [];
  const ctx = vm.createContext({
    URLSearchParams, Promise, Map, Set, console,
    api: (url) => {
      asked.push(url);
      if (url.startsWith('/api/playback/')) return Promise.resolve(saved ?? { position: 0, duration: 0, updated_at: 0 });
      return Promise.resolve({});
    },
    cachedApi: () => Promise.resolve(title),
    h: node, icon: () => node('svg'),
    document: { hidden: false, activeElement: null, createElement: () => ({ canPlayType: () => '' }) },
    navigator: { vendor: 'Google Inc.' }, greedyWanted: () => false, ensureHls: () => Promise.resolve(), hevcParam: () => '',
    preloadPlayerEngine() {}, // day 29: warmPlayback's script head start is this one call now
    getUnavailable: () => null, GET_WAIT: 'Plays while it downloads.', getWait: () => '', pressing() {}, pressPlay() {}, openChooser() {}, renderEpisodes() {},
    prepareTitle: (sheet, target) => { asked.push(`prepareTitle ${target ? `S${target.season}E${target.episode}` : 'film'}`); return Promise.resolve(); },
    openPlayer() {}, showOverlay() {}, toast() {}, requestAnimationFrame() {},
    healthProblem: () => null, // day 16, web 2: no damaged copy here (tests/d16_web2.cjs)
  });
  vm.runInContext(`const responses = new Map(); let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: false, titleSeq: 0 };
    ${between('const savedKey = ', '// Public release searches are expensive')}
    ${between('const RESUME_FROM = ', '\n')}
    ${between('const epShort = ', '\n')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('function localFor(', '// "Resume" / "Stopped at"')}
    ${between('function isResumable(', '// An episode row\'s watch state')}
    ${between('function playButton(', '// A slow action says so')}
    ${between('function primaryTarget(', '// The aired episode after')}
    ${between('const warmStarts = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple")')}
    ${between('async function openTitle(', '// The sheet\'s close button sits')}
    function page(title, sheet, isSeries, detailsPending, primarySlot, playHint, content, main, section) {
      ${between('\n  main.append(section);\n', '  // A damaged copy says so where it is offered')}
      return renderPrimary;
    }
    this.page = page; this.state = state; this.openTitle = openTitle;`, ctx);
  const dialog = { open: false, showModal() { this.open = true; }, focus() {}, classList: { remove() {} } };
  const content = { replaceChildren() {}, addEventListener() {}, removeEventListener() {}, contains: () => true };
  ctx.$ = (sel) => (sel === '#title-content' ? content : dialog);
  ctx.renderTitle = () => {};
  const slot = { kids: [], querySelector: () => null, contains: () => false, replaceChildren(...k) { this.kids = k; }, get children() { return this.kids; } };
  const sheet = { key: `${title.kind}/${title.id}`, title, avail: { local, downloads: [], partial: true }, failed: false, listeners: new Set() };
  ctx.state.sheet = sheet;
  const renderPrimary = ctx.page(title, sheet, title.kind === 'series', false, slot, { hidden: true }, content, { append() {} }, null);
  let draws = 0;
  sheet.listeners.add(() => { draws += 1; renderPrimary(); });
  const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate); };
  return {
    asked, sheet, flush,
    draws: () => draws,
    open: async () => { await ctx.openTitle(title, null); await flush(); },
    render: async () => { renderPrimary(); await flush(); },
    button: () => ({ words: words(slot.kids[0]?.kids?.find((k) => k.tag === 'span')), title: slot.kids[0]?.title }),
    releases: () => asked.filter((u) => u.includes('/releases/') || u.startsWith('prepareTitle')),
  };
}

// The sandbox's show: two seasons of six 3-minute episodes, all aired.
const show = { kind: 'series', id: 'tt9001', title: 'Sandbox Show', episodes: [] };
for (let s = 1; s <= 2; s++) for (let e = 1; e <= 6; e++) show.episodes.push({ season: s, episode: e, released: '2020-01-01' });
const film = { kind: 'movie', id: 'tt9002', title: 'Sandbox Film' };
const copy = (id, s, e, position, played_at, duration = 180) => ({ media: { id, title: `Show.S0${s}E0${e}.mkv`, browser_playable: true, size: 1 },
  season: s, episodes: [e], position, duration, played_at, hidden: false });

test('F2. the saved point is newer than the library list\'s: the button names the saved second', async () => {
  // The day-11 TV team's case: the list says 0:54 (played_at 1000); the TV saved 1:37 since (updated_at 1060).
  const p = sheetPage({ title: show, local: [copy(22, 2, 2, 54, 1000)], saved: { position: 97, duration: 180, updated_at: 1060, server_time: 1061 } });
  await p.render();
  assert.deepEqual(p.button(), { words: 'Resume S2 E2 · 1:37', title: 'Continue from 1:37' }, 'before: "Resume S2 E2 · 0:54", a minute behind the TV');
  assert.equal(p.sheet.avail.local[0].position, 97, 'the sheet\'s answer has it too (the episode row and Play agree)');
  assert.ok(p.draws() <= 1, `one redraw, then quiet (${p.draws()})`);
  assert.equal(p.asked.filter((u) => u === '/api/playback/22').length, 2, 'warmPlayback\'s ask, and the redraw\'s; no loop');
});

test('F2. the other screen watched it to the end since: the button moves on to the next episode', async () => {
  const p = sheetPage({ title: show, local: [copy(22, 2, 2, 54, 1000), copy(23, 2, 3, 0, 0)], saved: { position: 176, duration: 180, updated_at: 1300 } });
  await p.render();
  assert.equal(p.button().words, 'Play S2 E3');
});

test('F2. guard: a saved point no newer than the list\'s (or none) changes nothing', async () => {
  for (const saved of [{ position: 30, duration: 180, updated_at: 900 }, { position: 97, duration: 180, updated_at: 1000 }, { position: 0, duration: 0, updated_at: 0 }]) {
    const p = sheetPage({ title: show, local: [copy(22, 2, 2, 54, 1000)], saved });
    await p.render();
    assert.equal(p.button().words, 'Resume S2 E2 · 0:54', JSON.stringify(saved));
    assert.equal(p.draws(), 0);
  }
});

test('F2. a film: "Resume" alone, its tooltip from the newer point', async () => {
  const f = sheetPage({ title: film, local: [{ ...copy(7, 0, 0, 600, 1000, 6000), season: null, episodes: [] }], saved: { position: 900, duration: 6000, updated_at: 2000 } });
  await f.render();
  assert.deepEqual(f.button(), { words: 'Resume', title: 'Continue from 15:00' }, 'before: "Continue from 10:00"');
});

test('L3. U11-11: opening a show whose button says "Resume S2 E2" asks the release index nothing', async () => {
  const p = sheetPage({ title: show, local: [copy(22, 2, 2, 54, 1000)] });
  await p.open();
  await p.render();
  assert.equal(p.button().words, 'Resume S2 E2 · 0:54');
  assert.deepEqual(p.releases(), [], 'before: /api/entertainment/releases/series/tt9001?season=1&episode=1&wait=0&play=true');
});

test('L3. not on the NAS: one ask, for the episode the button plays, as soon as the library answered', async () => {
  // S2 E2 finished, S2 E3 not on the NAS: "Get & play S2 E3".
  const p = sheetPage({ title: show, local: [copy(22, 2, 2, 180, 1000)] });
  await p.open();
  await p.render();
  assert.equal(p.button().words, 'Get & play S2 E3');
  assert.deepEqual(p.releases(), ['/api/entertainment/releases/series/tt9001?season=2&episode=3&wait=0&play=true']);
  await p.render(); await p.render();
  assert.equal(p.releases().length, 1, 'a redraw asks no second time');
  // The full answer (not partial): prepareTitle for the same episode, as before.
  p.sheet.avail = { local: p.sheet.avail.local, downloads: [], partial: false };
  await p.render();
  assert.deepEqual(p.releases().slice(1), ['prepareTitle S2E3']);
  // The full answer first (both answers came in the same 19 ms in the sandbox): prepareTitle's ask alone, not a
  // second one for the same episode beside it.
  const q = sheetPage({ title: show, local: [copy(22, 2, 2, 180, 1000)] });
  q.sheet.avail.partial = false;
  await q.open(); await q.render();
  assert.deepEqual(q.releases(), ['prepareTitle S2E3']);
});

test('L3. guard: a film not on the NAS is still looked up when the sheet opens', async () => {
  const away = sheetPage({ title: film, local: [] });
  await away.open(); await away.render();
  assert.deepEqual(away.releases(), ['/api/entertainment/releases/movie/tt9002?&wait=0&play=true']);
});

test('L3. a film on the NAS is not looked up', async () => {
  const here = sheetPage({ title: film, local: [{ ...copy(7, 0, 0, 0, 0, 6000), season: null, episodes: [] }] });
  await here.open(); await here.render();
  assert.equal(here.button().words, 'Play');
  assert.deepEqual(here.releases(), [], 'before: a search for a film already on the NAS');
});
