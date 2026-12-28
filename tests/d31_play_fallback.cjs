// Day 31 P0, Play never dead-ends (docs/PLAY-NOW.md "Day 31: a copy that can't play"). The real openPlayer
// (tests/player_harness.js) and its real freshCopy: a library copy that can't play keeps the press and hands it to
// Get & play (pressPlay, faked here) for that episode, from where the viewer was, instead of a card. Before: "Can’t
// play this file", "This file isn’t in your library any more", "This copy is damaged" (sandbox, 2026-12-04: within
// 0.3 s of the press for an unreadable or missing copy).
// Run: node --test tests/d31_play_fallback.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SHOW = { kind: 'series', id: 'tt8100001', title: 'Mr Halfway', episodes: [{ season: 1, episode: 2, title: 'Unicorns' }] };
const NAMED = { title: 'Mr Halfway', subtitle: 'S1 E2', kind: 'series', title_id: SHOW.id, season: 1, episode: 2 };

// The player with /display naming `named` and Get & play's press recorded (`t.pressed`: pressPlay's arguments).
function player(options = {}, named = NAMED) {
  const pressed = [], asked = [];
  const t = harness.player({
    choose: () => {},
    ...options,
    context: {
      pressPlay: (...args) => { pressed.push(args); },
      sheetFor: (title) => ({ key: `${title.kind}/${title.id}`, title }),
      cachedApi: async (url) => { asked.push(url); return SHOW; },
      titleUrl: (title) => `/api/entertainment/title/${title.kind}/${title.id}`,
      nextEpisodeAfter: () => null, // (the player's Next, once /display names the show)
      ...options.context,
    },
  });
  const base = t.ctx.api;
  t.ctx.api = (url, opts) => (/\/display$/.test(url) ? Promise.resolve(named) : base(url, opts));
  return Object.assign(t, { pressed, asked });
}

test('an unreadable finished copy keeps the press: Get & play fetches that episode, with calm words and no card', async () => {
  const t = player({ position: 600, info: { mode: 'unreadable', still_downloading: false, reason: 'This copy can’t be played.' } });
  await t.open();
  assert.equal(t.card(), undefined, 'no dead end');
  assert.equal(t.note(), 'That copy won’t play. Getting a fresh one…');
  assert.equal(t.pressed.length, 1, 'one press, one Get & play');
  const [sheet, target, , choose, guard, fresh] = t.pressed[0];
  assert.equal(sheet.title, SHOW);
  assert.deepEqual({ ...target }, { season: 1, episode: 2 }, 'that episode only, not the whole season');
  assert.equal(typeof choose, 'function', 'the versions stay one click away');
  assert.equal(typeof guard, 'function', 'the fresh press stops if the player is closed meanwhile (the desk\'s review)');
  assert.equal(guard(), true);
  assert.deepEqual({ ...fresh }, { at: 600 }, 'from where the viewer was');
  assert.ok(t.ctx.state.bad.has(1), 'no Play on this page picks that copy again (localFor)');
  assert.deepEqual(t.asked, [`/api/entertainment/title/series/${SHOW.id}`]);
});

test('a copy gone from the disk (404) gets a fresh one too', async () => {
  const t = player({ info: { mode: 'failed', status: 404 } });
  await t.open();
  assert.equal(t.card(), undefined);
  assert.equal(t.pressed.length, 1);
});

test('the show the player already knows is used as it is (no lookup)', async () => {
  const t = player({ info: { mode: 'unreadable', still_downloading: false, reason: 'x' } });
  t.ctx.openPlayer({ id: 1, title: 'Sandbox Broken Film', kind: 'video', mtime: 1 }, null,
    { title: SHOW, season: 1, episode: 2 }, { choose: () => {} });
  await t.flush();
  assert.equal(t.pressed.length, 1);
  assert.equal(t.pressed[0][0].title, SHOW);
  assert.deepEqual(t.asked, []);
});

test('a copy that breaks past repair mid-film gets a fresh one from that spot', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(1.2);
  for (let i = 0; i < 5; i++) { await t.decodeError(); await t.answer(); } // again, re-encode, skip 6, 15, 60 s (#83): all fail
  await t.decodeError();
  assert.equal(t.card(), undefined, 'not "This copy is damaged"');
  assert.equal(t.pressed.length, 1);
  assert.ok(Math.abs(t.pressed[0][5].at - 61.2) < 1, `from where it stopped (${t.pressed[0][5].at})`);
  assert.ok(t.clients.every((c) => c.destroyed), 'nothing left loading behind it');
});

test('guard: the fresh copy\'s own player ends on its card: one fallback per press, never a loop', async () => {
  const t = player({ info: { mode: 'unreadable', still_downloading: false, reason: 'This copy can’t be played.' } });
  await t.open({ fresh: { at: 0 } });
  assert.equal(t.pressed.length, 0);
  assert.deepEqual(t.card(), { title: 'Can’t play this file', text: 'This copy can’t be played.', buttons: ['Choose another version', 'Close'] });
});

test('guard: a file that is no catalog title (nothing to look up) keeps its card, as before', async () => {
  const t = player({ info: { mode: 'unreadable', still_downloading: false, reason: 'This copy can’t be played.' } },
    { title: 'Home Video', subtitle: '', kind: 'movie', title_id: null });
  await t.open();
  assert.equal(t.pressed.length, 0);
  assert.equal(t.card()?.title, 'Can’t play this file');
});

test('guard: a copy that may still be downloading, a connection that fails and a busy NAS are not the copy\'s fault', async () => {
  for (const info of [{ mode: 'unreadable', still_downloading: null, reason: 'x' }, { mode: 'unreadable', still_downloading: true, reason: 'x' },
    { mode: 'failed', status: 0 }, { mode: 'failed', status: 503 }]) {
    const t = player({ info });
    await t.open();
    assert.equal(t.pressed.length, 0, JSON.stringify(info));
    assert.ok(t.card(), JSON.stringify(info));
  }
});


// ----- the merge desk's review: only proof the data is bad (a 422 from the NAS's conversion) marks or fetches

function reporting(t) {
  const reports = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'POST' && /\/diagnostic$/.test(url) && opts.json?.damaged_at !== undefined) reports.push(opts.json);
    return api(url, opts);
  };
  return reports;
}

test('S3: a start the browser refused even re-encoded, with no 422 from the NAS, ends on its card: no mark, no fresh copy', async () => {
  const t = player();
  const reports = reporting(t);
  await t.open();
  await t.answer();
  for (let i = 0; i < 2; i++) t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAddCodecError' });
  await t.answer();
  for (let i = 0; i < 6 && !t.card() && !t.pressed.length; i++) { // the re-encode's own recoveries (d26_polish's dead end)
    t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAddCodecError' });
    await t.answer();
  }
  await t.flush();
  assert.equal(t.pressed.length, 0, 'before: "Getting a fresh one…" and a download, with no proof the copy is bad');
  assert.equal(t.card()?.title, 'This file couldn’t be converted');
  assert.deepEqual(reports.filter((r) => r.reason === 'unplayable'), [], 'before: a spot at 0:00 in Library health');
});

test('S3 guard: when the NAS refuses the conversion (422), the copy is proven bad: marked and fetched fresh', async () => {
  const refused = () => Object.assign(new Error('This file couldn’t be converted.'), { status: 422 });
  const t = player({ session: () => refused() });
  const reports = reporting(t);
  await t.open();
  for (let i = 0; i < 6 && !t.pressed.length && !t.card(); i++) { await t.answer(); await t.flush(); }
  assert.equal(t.pressed.length, 1, 'a fresh copy');
  assert.equal(t.card(), undefined);
  assert.equal(reports.filter((r) => r.reason === 'unplayable').length, 1, 'and Library health hears of it');
});

test('S4: closing the player during "Getting a fresh one…" stops the fresh press', async () => {
  let release;
  const looked = new Promise((resolve) => { release = resolve; });
  const t = player({ info: { mode: 'unreadable', still_downloading: false, reason: 'x' },
    context: { cachedApi: async () => { await looked; return SHOW; } } });
  await t.open();
  assert.equal(t.note(), 'That copy won’t play. Getting a fresh one…');
  t.dialog().close();
  release();
  await t.flush();
  assert.equal(t.pressed.length, 0, 'before: pressPlay ran after the Close, reopening the player and a download');
});

test('#280: the fresh press leaves out the copy that failed (its library path as `skip`), and a plain one sends none', async () => {
  const item = { id: 7, title: 'Sandbox Broken Film', kind: 'video', mtime: 1, rel_path: 'Shows/Show/S01/Show.S01E02.mkv' };
  const t = player({ item, position: 30, info: { mode: 'unreadable', still_downloading: false, reason: 'x' } });
  await t.open();
  assert.equal(t.pressed.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(t.pressed[0][5])), { at: 30, skip: ['Shows/Show/S01/Show.S01E02.mkv'] });
  assert.ok(t.ctx.state.badPaths.has(item.rel_path));
  const plain = player({ info: { mode: 'unreadable', still_downloading: false, reason: 'x' } });
  await plain.open();
  assert.deepEqual(Object.keys(plain.pressed[0][5]), ['at'], 'no library path known: the press is as before');
});

test('#280 guard: a file gone from the library (404) is not left out: its release may be fetched again', async () => {
  const item = { id: 8, title: 'Sandbox Broken Film', kind: 'video', mtime: 1, rel_path: 'Shows/Show/S01/Show.S01E02.mkv' };
  const t = player({ item, info: { mode: 'failed', status: 404 } });
  await t.open();
  assert.equal(t.pressed.length, 1);
  assert.deepEqual(Object.keys(t.pressed[0][5]), ['at']);
});
