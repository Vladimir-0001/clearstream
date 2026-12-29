// Day 16, owner P0 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): after S2 E3 was watched to the
// end and the tab left, Continue watching had nothing for the show ("you must find the show in library then find your
// season and remember episode"). The server now lists the next episode: a 0:00 card with `up_next` when it is on the NAS,
// a /api/playback/next-up entry when it isn't. These run app.js's own Continue watching code (libraryCard, continueCard,
// nextUpCard, continueCards, loadContinue) on a small fake DOM and read what the row shows and what a press does.
// Run: node --test tests/d16_upnext.cjs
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

class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = { ...attrs }; this.children = []; this.style = {}; this.listeners = {};
    this.classList = { add: () => {}, remove: () => {} };
  }
  get className() { return this.attrs.class || ''; }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  set textContent(v) { this.children = [String(v)]; }
  append(...kids) { kids.flat().filter((k) => k != null && k !== false).forEach((k) => { if (k instanceof El) k.parent = this; this.children.push(k); }); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); }
  contains() { return false; }
  focus() {}
  all(cls) {
    const found = [];
    for (const c of this.children) if (c instanceof El) {
      if (c.className.split(' ').includes(cls)) found.push(c);
      found.push(...c.all(cls));
    }
    return found;
  }
  querySelector(sel) { return this.all(sel.replace(/^\./, ''))[0] || null; }
  async press() { for (const fn of this.listeners.click || []) await fn(); }
}

const calls = { player: [], title: [], api: [] };
const answers = {};
const shelfRoot = new El('div', { id: 'continue-shelf' });
shelfRoot.isConnected = true;
const ctx = vm.createContext({
  asAccount: () => () => true, // day 32 r5: still this account's (d32_remembered_accounts.cjs tests the switch)
  state: { csrf: 'signed-in' }, // day 18 (PT-59): loadContinue keeps only its own sign-in's answer
  sessionGeneration: 1, // day 41 r4: a card keeps its session's
  h: (tag, attrs, ...kids) => { const el = new El(tag, attrs || {}); el.append(...kids); return el; },
  icon: (name) => new El('svg', { class: `icon-${name}` }),
  posterEl: (name, url) => { const el = new El('div', { class: 'poster' }); el.url = url; return el; },
  artAttrs: (src) => ({ src }), // Day 38: the resume card asks for the title's art first
  cardMenu: () => ({ more: new El('button'), close: () => {} }),
  attachCardPreview: () => {},
  openPlayer: (item, card, _x, opts) => calls.player.push({ item, opts }),
  openTitle: (title) => calls.title.push(title),
  fmtBytes: (n) => `${n} B`,
  toast: () => {},
  setTimeout: () => 0,
  clearTimeout: () => {},
  document: { activeElement: null },
  WIDE_CARD_SIZES: '340px',
  HOME_TTL: 60000,
  hintContinue: () => {}, // day 32 (tests/d32_new_episodes_browser.cjs)
  whenFree: (draw) => draw(), // day 48: no press is down here (tests/d48_home_keep_tap_browser.cjs)
  keepHomeSnapshot: () => {}, SNAPSHOT_CARDS: 12, // day 17 (tests/d17_relaunch.cjs)
  routeSignal: () => undefined,
  isAbort: (ex) => ex?.name === 'AbortError',
  api: async (path, opts = {}) => { calls.api.push(`${opts.method || 'GET'} ${path}`); },
  cachedApi: async (path) => { const a = answers[path]; if (a instanceof Error) throw a; return a; },
  shelf: (label, cards) => { const el = new El('section', { class: 'shelf' }); el.label = label; el.append(...cards); return el; },
  $: (sel) => (sel === '#continue-shelf' ? shelfRoot : null),
});
vm.runInContext(slice('function episodeText(', '// The watch point'), ctx);
vm.runInContext(slice('function libraryCard(', '// The player streams files directly'), ctx);
vm.runInContext(slice('function waitOn(', '// A press that may wait'), ctx); // #335 part 2 PR B: the cards' presses show their wait with it

const media = (id, name) => ({ id, title: name, kind: 'video', mime: 'video/x-matroska', size: 1, mtime: 1, rel_path: name, has_poster: false, browser_playable: false });
// The owner's case as GET /api/playback answers it after S2 E3 was watched to the end (tests/test_d16_upnext.py).
const s2e4 = {
  media: media(44, 'Larkspur S02E04.mkv'), position: 0, duration: 1500, played_at: 500,
  display: { title: 'Larkspur', subtitle: 'S2 E4 · Naranja', kind: 'series', title_id: 'tt8100002', season: 2, episode: 4 },
  up_next: { season: 2, episode: 4, episode_title: 'Naranja', state: 'ready', progress: 1, released: '', words: 'Next: S2 E4 · Naranja', status_words: '' },
};
const film = { media: media(7, 'Film.mkv'), position: 600, duration: 5400, played_at: 900, display: { title: 'A Film', subtitle: '2020', kind: 'movie', title_id: 'tt1' } };
const kestrelyn = {
  title: { id: 'tt8100005', kind: 'series', title: 'Kestrelyn', backdrop: 'https://img/ch.jpg', episodes: [] }, show: 'Kestrelyn',
  season: 1, episode: 4, episode_title: 'The Common Good', state: 'missing', progress: null, released: '2019-05-07',
  words: 'Next: S1 E4 · The Common Good', status_words: 'Not in your library yet', after_media_id: 13, played_at: 700,
  display: { title: 'Kestrelyn', subtitle: 'S1 E3 · Low Ground, Dark Sky', kind: 'series', title_id: 'tt8100005' },
};
const reset = () => { calls.player = []; calls.title = []; calls.api = []; shelfRoot.replaceChildren(); shelfRoot._shown = shelfRoot._shownUps = null; };
const cards = () => shelfRoot.all('card');
const meta = (card) => card.querySelector('.card-meta').textContent;

test('owner P0: after S2 E3 ends, Home lists "Next: S2 E4" at 0:00 and a press plays it', async () => {
  reset();
  answers['/api/playback'] = [s2e4];
  answers['/api/playback/next-up'] = [];
  await ctx.loadContinue();
  const [card] = cards();
  assert.equal(cards().length, 1, 'before day 16 the server listed nothing, so the row was empty');
  assert.equal(card.querySelector('.card-title').textContent, 'Larkspur');
  assert.equal(meta(card), 'Next: S2 E4 · Naranja', 'not "S2 E4 · 25 min left": nothing of it was watched');
  assert.equal(card.querySelector('.resume-bar'), null, 'no progress bar at 0:00');
  assert.equal(card.attrs['aria-label'], 'Play Larkspur, Next: S2 E4 · Naranja');
  await card.press();
  assert.equal(calls.player.length, 1);
  assert.equal(calls.player[0].item.id, 44, 'the player opens S2 E4 (its own saved point: none, so 0:00)');
  assert.equal(calls.player[0].opts.known.subtitle, 'S2 E4 · Naranja');
});

test('a next episode not on the NAS opens its title page, which offers Get & play', async () => {
  reset();
  answers['/api/playback'] = [];
  answers['/api/playback/next-up'] = [kestrelyn];
  await ctx.loadContinue();
  const [card] = cards();
  assert.equal(meta(card), 'Next: S1 E4 · The Common Good · Not in your library yet');
  assert.equal(card.querySelector('.card-title').textContent, 'Kestrelyn');
  assert.equal(card.querySelector('.poster').url, 'https://img/ch.jpg');
  await card.press();
  assert.equal(calls.player.length, 0, 'nothing to play: it never claims to');
  assert.deepEqual(calls.title.map((t) => t.id), ['tt8100005']);
});

test('the row is ordered by when each was played or finished, one card per show', async () => {
  reset();
  answers['/api/playback'] = [film, s2e4];
  // A stale entry for a show the list already has (Larkspur) is dropped: the newer one wins.
  answers['/api/playback/next-up'] = [kestrelyn, { ...kestrelyn, title: { ...kestrelyn.title, id: 'tt8100002' }, show: 'Larkspur', played_at: 400 }];
  await ctx.loadContinue();
  assert.deepEqual(cards().map((c) => c.querySelector('.card-title').textContent), ['A Film', 'Kestrelyn', 'Larkspur']);
});

test('Hide: the 0:00 card hides its file, the next-up card the episode watched to the end', async () => {
  reset();
  answers['/api/playback'] = [s2e4];
  answers['/api/playback/next-up'] = [kestrelyn];
  await ctx.loadContinue();
  const byName = Object.fromEntries(shelfRoot.all('continue-wrap').map((w) => [w.querySelector('.card-title').textContent, w]));
  await byName.Larkspur.querySelector('.card-remove').press();
  await byName.Kestrelyn.querySelector('.card-remove').press();
  assert.deepEqual(calls.api, ['DELETE /api/playback/44', 'DELETE /api/playback/13']);
});

test('an older server without next-up: the row is the list, as before', async () => {
  reset();
  answers['/api/playback'] = [film];
  answers['/api/playback/next-up'] = Object.assign(new Error('Not Found'), { status: 404 });
  await ctx.loadContinue();
  assert.deepEqual(cards().map((c) => meta(c)), ['80 min left']); // a film: no episode label
});

test('guard (hand-off path): an ordinary resume card keeps its bar, "min left" and Resume', async () => {
  reset();
  const s1e3 = { ...s2e4, media: media(33, 'Larkspur S01E03.mkv'), position: 300, up_next: undefined,
    display: { ...s2e4.display, subtitle: 'S1 E3 · Make the Unfortunate Event Go Away' } };
  answers['/api/playback'] = [s1e3];
  answers['/api/playback/next-up'] = [];
  await ctx.loadContinue();
  const [card] = cards();
  assert.equal(meta(card), 'S1 E3 · Make the Unfortunate Event Go Away · 20 min left');
  assert.notEqual(card.querySelector('.resume-bar'), null);
  assert.equal(card.attrs['aria-label'], 'Resume Larkspur, S1 E3 · Make the Unfortunate Event Go Away');
  // A next episode with its own point (left at 5:00 before the earlier one was watched again) resumes it, and says so.
  reset();
  answers['/api/playback'] = [{ ...s2e4, position: 300 }];
  await ctx.loadContinue();
  assert.equal(meta(cards()[0]), 'Next: S2 E4 · Naranja · 20 min left');
  assert.notEqual(cards()[0].querySelector('.resume-bar'), null);
});

test("the Library's shelf adds next episodes after its own cards, never a show it already lists", () => {
  reset();
  const shown = ctx.continueCards([s2e4], [kestrelyn], () => {}, new Set(['tt8100005']));
  assert.deepEqual([...shown.map((w) => w.querySelector('.card-title').textContent)], ['Larkspur']);
});
