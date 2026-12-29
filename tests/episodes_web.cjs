// Round 5b, episodes team (docs/EPISODES.md): which episode a show's Play offers, what a watched episode saves, and
// what the episode list says. The Larkspur case is the production history of one account (read-only, names left out).
// Run: node --test tests/*.cjs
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
const ctx = vm.createContext({});
vm.runInContext(slice('function resumeLeft(', '// Hiding keeps the resume point'), ctx);
vm.runInContext(slice('function isResumable(', 'function playButton('), ctx);
vm.runInContext(slice('const RESUME_FROM = ', '\n'), ctx); // #298: a row is started from the player's own point
vm.runInContext(slice('function primaryTarget(', 'function tag('), ctx);

// Larkspur: 4 seasons of 8, all aired.
const larkspur = { kind: 'series', episodes: [] };
for (let s = 1; s <= 4; s++) for (let e = 1; e <= 8; e++) larkspur.episodes.push({ season: s, episode: e, released: '2018-03-25' });
const DAY = 86400;
const at = (s, e, position, duration, played_at, hidden = false) => ({ season: s, episodes: [e], position, duration, played_at, hidden });
const pick = (title, local) => JSON.parse(JSON.stringify(ctx.primaryTarget(title, { local })));

// Production rows (positions and durations as stored; times relative): S2E3 and S3E4 were left at the credits under
// 95% and later hidden from Continue watching by hand; everything else was watched to the credits.
const history = [
  at(2, 1, 1913, 1983, 1 * DAY), at(2, 2, 1728, 1798, 1.5 * DAY), at(2, 3, 1551, 1669, 1.6 * DAY, true),
  at(2, 4, 1774, 1846, 1.61 * DAY), at(3, 1, 1675, 1752, 2 * DAY), at(3, 3, 1490, 1519, 3 * DAY),
  at(3, 4, 1702, 1866, 3.01 * DAY, true), at(3, 8, 1710, 1766, 3.5 * DAY), at(4, 1, 1556, 1574, 3.6 * DAY),
];

test('Play follows the episode played last, not the earliest one left at the credits', () => {
  // Before: "Resume S2 · E3" (the first under 95% in file order), a day after S4 · E1.
  assert.deepEqual(pick(larkspur, history), { season: 4, episode: 2 });
});
test('the whole show watched: Play starts it over', () => {
  const all = [...history, ...[2, 3, 4, 5, 6, 7, 8].map((e, i) => at(4, e, 1800, 1850, 4 * DAY + i))];
  assert.deepEqual(pick(larkspur, all), { season: 1, episode: 1 });
});
test('the episode played last, half watched, is resumed even with a later one finished earlier', () => {
  assert.deepEqual(pick(larkspur, [at(3, 5, 1700, 1709, 1 * DAY), at(1, 2, 600, 1599, 2 * DAY)]), { season: 1, episode: 2 });
});
test('a peek, a hidden half-watched episode and a special are not where the viewer is', () => {
  // #309: a peek is under RESUME_FROM (10 s), where the player itself starts over; 30 s in is a start now.
  const local = [at(3, 5, 1700, 1709, 1 * DAY), at(1, 1, 8, 1821, 2 * DAY), at(2, 6, 900, 1742, 3 * DAY, true),
    { season: 0, episodes: [1], position: 300, duration: 1500, played_at: 4 * DAY }];
  assert.deepEqual(pick(larkspur, local), { season: 3, episode: 6 });
});
test('a two-episode file: the episode after its last one', () => {
  assert.deepEqual(pick(larkspur, [{ season: 1, episodes: [1, 2], position: 3600, duration: 3650, played_at: DAY }]), { season: 1, episode: 3 });
});
test('answers without play times keep the old rule, but never resume a hidden episode', () => {
  const old = (s, e, position, duration = 1800, hidden) => ({ season: s, episodes: [e], position, duration, hidden });
  assert.deepEqual(pick(larkspur, [old(1, 1, 1800), old(1, 2, 300)]), { season: 1, episode: 2 });
  assert.deepEqual(pick(larkspur, [old(1, 1, 1795)]), { season: 1, episode: 2 });
  assert.deepEqual(pick(larkspur, [old(1, 1, 1795), old(1, 2, 300, 1800, true)]), { season: 1, episode: 2 });
  assert.deepEqual(pick(larkspur, [old(1, 2, 300, 1800, true), old(1, 4, 1799)]), { season: 1, episode: 5 });
});

// What the player saves: past the credits' start, the episode is watched.
// upNextFrom sits between primaryTarget and tag (loaded above); watchPoint right after openPlayer.
vm.runInContext(slice('function watchPoint(', '$("#reindex-library")'), ctx);
test('a watch point in the closing credits is saved as the end', () => {
  // S3 · E4: 1866 s long, credits found at 1690 s, moved on at 1702 s (91%): saved as watched now.
  assert.equal(ctx.watchPoint(1702, 1866, 1690), 1866);
  assert.equal(ctx.watchPoint(1600, 1866, 1690), 1600); // before the credits: where it is
  assert.equal(ctx.watchPoint(1702, 1866, null), 1702); // credits not known: as before
  assert.equal(ctx.watchPoint(1702, 1866, undefined), 1702);
  assert.equal(ctx.watchPoint(1200, 1866, 1000), 1200); // implausible credits (866 s long) are not trusted
  assert.equal(ctx.watchPoint(1900, 1866, 1690), 1866); // never past the end
});
test('every saved checkpoint goes through watchPoint, with where the credits start', () => {
  // Day 10: a seek saves its target at once (`at`), still through watchPoint.
  const ckpt = slice('const writeCheckpoint = (force = false, at = null) => {', 'const flushProgress');
  // Day 51: with the credits' start whether or not a scene follows them (creditsMark), not the card's start.
  // Solid case 2 (12-28): the place is worked out first, so an unchanged one keeps its stamp.
  assert.match(ckpt, /const position = watchPoint\(at \?\? now\(\), end, p\.creditsMark\)/);
  assert.match(ckpt, /pending = lastPoint = \{ position, duration: end,/);
  assert.doesNotMatch(ckpt, /position: Math\.min\(now\(\), end\)/);
  const next = slice('const playNext = async (auto = false, choice = upNext) => {', 'nextBtn.addEventListener');
  assert.match(next, /save\(true\);/); // moving on saves first, through the same checkpoint
});

test('a scene after the credits: no card over it, the episode still marked watched there (day 51, owner P0)', () => {
  // The server answers {start: null, credits, guess} when the credits do not run to the end.
  const ask = slice('api(`/api/media/${item.id}/credits`).then((r) => {', '}, () => { creditsAsking = false; });');
  assert.match(ask, /p\.creditsAt = Number\.isFinite\(r\.start\) \? r\.start : null;/);
  assert.match(ask, /p\.creditsMark = Number\.isFinite\(r\.credits\) \? r\.credits : p\.creditsAt;/);
  // No card at the credits: the guess (= where they start) only warms the next episode up.
  assert.deepEqual({ ...ctx.upNextFrom(1500, null, 1300) }, { at: 1300, credits: false });
  assert.deepEqual({ ...ctx.upNextFrom(1500, 1300, 1300) }, { at: 1300, credits: true }); // nothing follows: the card
  // Turned off in the scene, past the credits' start: saved as the end.
  assert.equal(ctx.watchPoint(1420, 1500, 1300), 1500);
});

// The episode list.
test('an episode row says watched, or how much is left', () => {
  assert.deepEqual({ ...ctx.episodeSeen({ position: 1800, duration: 1850 }) }, { status: 'watched', label: 'Watched' });
  assert.deepEqual({ ...ctx.episodeSeen({ position: 600, duration: 1800 }) }, { status: 'ready', label: '20 min left' });
  // #298 (real-iPhone walk): started from RESUME_FROM, where the player picks up; a minute in said "Ready".
  assert.deepEqual({ ...ctx.episodeSeen({ position: 60, duration: 1500 }) }, { status: 'ready', label: '24 min left' });
  assert.equal(ctx.episodeSeen({ position: 5, duration: 1800 }), null); // a peek, as the player's own start over
  assert.equal(ctx.episodeSeen({ position: 0, duration: 0 }), null);
  const list = slice('    renderEpisodes = () => {', 'select.value = String(seasons.find');
  assert.match(list, /const seen = have \? episodeSeen\(have\) : null;/);
  // Day 3 (docs/PLAY-NOW.md "Day 3: per-episode buttons"): "Not available right now" comes before the follow label.
  // Day 16, web 2 (U16-7): a damaged copy's words come first (tests/d16_web2.cjs). Day 47 PR B: "Didn't finish. Get it
  // again." (half) after "Not available right now", before the follow label (tests/d16_web2.cjs renders it).
  // The order of the words; what the last place says (#309: "Get & play" where the row's ▶ is that) is rendered by
  // tests/d3_sheet.cjs.
  assert.match(list, /const stateLabel = (?:damaged \?\? )?seen\?\.label \?\? unavailable \?\? (?:half \?\? )?followed\?\.label \?\? /);
});
test('the season list opens on the season Play is in, until the viewer picks one', () => {
  const list = slice('    renderEpisodes = () => {', 'filter.addEventListener("change", renderEpisodes);');
  // Round 10 area 5: with Play's own next (sheet.next), so the list and Play agree.
  // Cold search follow-up: before availability answers, an episode picked in search (sheet.picked) opens its season.
  assert.match(list, /const at = seasonPicked \? null : sheet\.avail \? sheetTarget\(sheet, title\) : sheet\.picked;/);
  assert.match(list, /if \(at && seasons\.includes\(at\.season\) && select\.value !== String\(at\.season\)\) select\.value = String\(at\.season\);/);
  assert.match(list, /select\.addEventListener\("change", \(\) => \{\s*seasonPicked = true;\s*sheet\.season = Number\(select\.value\);\s*if \(sheet\.at\?\.picked\) sheet\.at = null;\s*renderEpisodes\(\);\s*sheet\.chose\?\.\(\);\s*\}\);/);
});

test('Continue watching shows one card per show, its newest episode', async () => {
  const card = (id, kind, title_id, subtitle) => ({ media: { id }, display: { kind, title_id, subtitle } });
  // The sandbox copy of production on 2026-11-18 (newest first): three Larkspur cards before.
  const home = [card(1, 'series', 'tt8100005', 'S1 · E5'), card(2, 'movie', 'tt0001'), card(3, 'series', 'tt8100002', 'S3 · E4'),
    card(4, 'series', 'tt8100002', 'S2 · E3'), card(5, 'series', 'tt8100002', 'S1 · E2'), { media: { id: 6 }, display: null },
    card(7, 'series', null, '')];
  const shown = [];
  const root = { isConnected: true, replaceChildren() {}, classList: { remove() {} } };
  // Day 16 (owner P0): loadContinue asks next-up too and builds its cards with continueCards (none from next-up here).
  const c = vm.createContext({ $: () => root, cachedApi: async (url) => (url.endsWith('/next-up') ? [] : home),
    hintContinue: () => {}, // day 32 (tests/d32_new_episodes_browser.cjs)
    whenFree: (draw) => draw(), // day 48: no press is down here (tests/d48_home_keep_tap_browser.cjs)
    keepHomeSnapshot: () => {}, SNAPSHOT_CARDS: 12, // day 17 (tests/d17_relaunch.cjs)
    state: { csrf: 'signed-in' }, // day 18 (PT-59): loadContinue keeps only its own sign-in's answer
    routeSignal: () => null, HOME_TTL: 60000, isAbort: () => false, shelf: () => ({}),
    continueLead: () => null, rememberShelf() {}, // 4b: no point with a position here (docs/STREAMING.md)
    continueCard: (media) => { shown.push(media.id); return {}; } });
  vm.runInContext(slice('function continueCards(', '\n}\n') + '\n}\n', c);
  vm.runInContext(slice('async function loadContinue(', '\n}\n') + '\n}\n', c);
  await c.loadContinue();
  assert.deepEqual(shown, [1, 2, 3, 6, 7]); // unknown shows are never merged
});
