'use strict';
// Day 15 review fixes, next episode (docs/IOS-PLAYBACK.md "Day 15 review fixes: next episode"), item 1. The real
// openPlayer in the shared harness. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d15_review_next.cjs
// /display's next_status for the episode after this one, on the Up next card, the Next button and at the end:
// - "downloading" with a file this account may play now (media_id): the episode as before day 15 (countdown, Play now,
//   Next, the end's move on), its progress beside its name;
// - "missing" in a catalog show: a tap only, "Get & play S1 E4" (no countdown, nothing by itself);
// - words alone only when nothing can be played or fetched: no media_id (another account's download, or one with no
//   file yet), or a missing episode of a show the catalog doesn't know.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));

// Episode S1 E3 of Mr Halfway (30 min) from 0:00 (tests/d15_player.cjs's N2 episode). `credits`: where /credits says
// its credits start (the countdown runs from there); `library`: a show the catalog doesn't know; `lookedUp`: false for
// a catalog show whose episode list hasn't come yet.
async function episode({ status, library = false, lookedUp = true, credits = null, remembered = false } = {}) {
  const played = [], opened = [];
  const t = harness.player({ position: 0, info: { mode: 'remux', duration: 1800 }, nas: harness.fakeNas({ others: [] }), context: {
    rightsRemembered: () => remembered, // day 29: this device answered the rights question before
    nextEpisodeAfter: () => ({ season: 1, episode: 4, title: 'Four', released: '2018-04-01' }), epShort: (s, e) => `S${s} E${e}`,
    sheetFor: () => ({ avail: {} }), refreshAvailability: async () => {}, localFor: () => null, downloadFor: () => ({ phase: 'downloading' }),
    pressPlay: async (...a) => { played.push(a); },
    cachedApi: async () => ({ items: [{ name: 'Mr Halfway', title: null, files: [
      { media: { id: 1, rel_path: 'Mr Halfway/S01E03.mkv' }, season: 1, episodes: [3] },
      { media: { id: 5, rel_path: 'Mr Halfway/S01E05.mkv' }, season: 1, episodes: [5] }] }] }) } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx); // the card's timing
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => {
    if (url.endsWith('/credits')) return Promise.resolve(credits == null ? {} : { start: credits });
    if (!url.endsWith('/display')) return api(url, opts);
    return Promise.resolve({ title: 'Mr Halfway', subtitle: 'S1 · E3 · Three', kind: 'series', title_id: library ? null : 'tt7', season: 1,
      episode: 3, next_status: status });
  };
  const realOpen = t.ctx.openPlayer;
  // Only this episode really opens: the next one's open is recorded (the fake NAS has no other file to answer for).
  t.ctx.openPlayer = (...a) => (a[0]?.id === 1 && !opened.length ? realOpen(...a) : void opened.push(a));
  t.played = played; t.opened = opened;
  const series = library || !lookedUp ? null : { title: { title: 'Mr Halfway', episodes: [] }, season: 1, episode: 3 };
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S01E03', kind: 'video', mtime: 1 }, null, series, {});
  await t.flush(); await t.answer(); await t.plays(0);
  const go = byClass(t, 'upnext-go');
  t.fills = [];
  go.style = { setProperty: (name, value) => { if (name === '--fill') t.fills.push(value); } };
  t.card = () => ({ shown: !byClass(t, 'player-upnext').hidden, title: byClass(t, 'upnext-title').textContent,
    go: !go.hidden ? t.text(go) : null });
  t.go = go;
  t.at = async (at) => { const v = t.video(); v.currentTime = at; v.emit('timeupdate'); await t.flush(); };
  t.endNext = () => { const n = byClass(t, 'player-end-next'); return !n || n.hidden ? null : n.textContent; };
  t.next = () => t.elements.find((e) => e.tag === 'button' && /^(Next episode|Get & play)/.test(e.getAttribute?.('aria-label') ?? '') && !e.hidden);
  return t;
}
const status = (state, mediaId, progress = null) => ({ season: 1, episode: 4, title: 'Four', state, media_id: mediaId, progress, released: '2018-04-01' });

test('a download this account may play now: countdown, Play now and Next as before day 15, with its progress', async () => {
  const t = await episode({ status: status('downloading', 4, 0.42), credits: 1700 });
  assert.ok(t.next(), 'the Next episode button while it plays');
  assert.equal(t.next().getAttribute('aria-label'), 'Next episode: S1 E4 · Four');
  await t.at(1700); await t.at(1701);
  assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 · Four · still downloading… 42% so far', go: 'Play now' },
    'day 15: "S1 E4 is still downloading to your library… 42% so far" and no Play now');
  await t.at(1708);
  assert.ok(t.fills.some((f) => f !== '0%' && parseFloat(f) > 0), `the ring counts down (${t.fills.slice(-3).join(', ')})`);
  assert.equal(t.played.length, 0);
  await t.at(1717); // UP_NEXT_COUNTDOWN (15 s) after the credits began
  assert.equal(t.played.length, 1, 'day 15: nothing moved on; before it, the countdown moved on to the download (pressPlay)');
  assert.deepEqual({ ...t.played[0][1] }, { season: 1, episode: 4 });
});

test('Play now on a playable download streams it (pressPlay, the title page\'s Play on a download)', async () => {
  const t = await episode({ status: status('downloading', 4, 0.1) });
  await t.at(1790);
  t.go.emit('click', { detail: 1 }); await t.flush();
  assert.equal(t.played.length, 1);
  assert.deepEqual({ ...t.played[0][1] }, { season: 1, episode: 4 });
});

test('missing from a catalog show: a tap\'s "Get & play S1 E4", no countdown, nothing by itself', async () => {
  const t = await episode({ status: status('missing', null), credits: 1700 });
  assert.equal(t.next()?.getAttribute('aria-label'), 'Get & play S1 E4 · Four', 'the bar\'s button says what it does');
  assert.equal(t.text(t.next()), 'Get & play');
  await t.at(1700);
  for (const at of [1705, 1712, 1718, 1730]) await t.at(at);
  assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 isn’t in your library yet', go: 'Get & play S1 E4' }, 'day 15: no tap at all');
  assert.ok(t.fills.length > 0 && t.fills.every((f) => f === '0%'), `the ring never fills (${[...new Set(t.fills)].join(', ')})`);
  assert.equal(t.played.length, 0, 'the countdown fetched nothing');
  await t.toEnd();
  assert.equal(t.played.length, 0, 'the end fetched nothing');
  assert.equal(t.endNext(), 'S1 E4 isn’t in your library yet');
  assert.ok(t.next(), 'at the end the bar still offers Get & play');
  t.next().emit('click', { detail: 1 }); await t.flush();
  assert.equal(t.played.length, 1, 'a tap looks for a copy (pressPlay)');
  assert.deepEqual({ ...t.played[0][1] }, { season: 1, episode: 4 });
  assert.equal(t.card().go, 'Get & play S1 E4', 'and the label comes back after the tap (not "Play now")');
});

// Day 29 (owner P0, docs/GET-AND-PLAY.md "Day 29: the next episode, without stopping"): "you should never have to stop
// watching". With the rights answer remembered on this device, a missing episode's Get & play goes on by itself too
// (the greedy layer warmed its opening): the countdown runs, and the 3-unattended limit still holds.
test('day 29: missing, the rights answer remembered: the countdown goes on to Get & play by itself', async () => {
  const t = await episode({ status: status('missing', null), credits: 1700, remembered: true });
  assert.equal(t.card().shown, false, 'before the credits, no card');
  for (const at of [1700, 1705, 1712, 1718]) await t.at(at);
  assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 isn’t in your library yet', go: 'Get & play S1 E4' });
  assert.ok(t.fills.some((f) => f !== '0%'), 'the ring fills');
  assert.equal(t.played.length, 1, 'before day 29 the countdown fetched nothing: the viewer had to tap');
  assert.deepEqual({ ...t.played[0][1] }, { season: 1, episode: 4 });
  assert.equal(t.ctx.state.unattended, 1, 'it counts as an unattended episode');
});

test('day 29: the third unattended episode in a row, or no rights answer, still waits for a tap', async () => {
  const tired = await episode({ status: status('missing', null), credits: 1700, remembered: true });
  tired.ctx.state.unattended = 3;
  for (const at of [1700, 1705, 1712, 1718]) await tired.at(at);
  await tired.toEnd();
  assert.equal(tired.played.length, 0, 'never a season overnight');
  const asked = await episode({ status: status('missing', null), credits: 1700 });
  for (const at of [1700, 1705, 1712, 1718]) await asked.at(at);
  await asked.toEnd();
  assert.equal(asked.played.length, 0, 'the rights question is never asked by itself');
});

test('words alone when nothing can be played or fetched', async () => {
  const cases = [
    ['another account\'s download, or one with no file yet (no media_id)', { status: status('downloading', null, 0.3) },
      'S1 E4 is still downloading to your library… 30% so far'],
    ['a show the catalog doesn\'t know, E4 missing', { status: status('missing', null), library: true }, 'S1 E4 isn’t in your library yet'],
    ['a show the catalog doesn\'t know, E4 downloading for another account', { status: status('downloading', null), library: true },
      'S1 E4 is still downloading to your library…'],
  ];
  for (const [what, opts, words] of cases) {
    const t = await episode({ ...opts, credits: 1780 }); // 12-23: the card waits for credits found (else the end has the words)
    await t.at(1790);
    assert.deepEqual(t.card(), { shown: true, title: words, go: null }, what);
    assert.equal(t.next(), undefined, `${what}: no Next button`);
    await t.toEnd();
    assert.equal(t.played.length + t.opened.length, 0, `${what}: nothing started`);
    assert.equal(t.endNext(), words, what);
  }
});

test('a show the catalog doesn\'t know, E4 playable now: its own file plays, never S1 E5', async () => {
  const t = await episode({ status: status('downloading', 4, 0.5), library: true, credits: 1780 });
  await t.at(1790);
  assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 · Four · still downloading… 50% so far', go: 'Play now' });
  t.go.emit('click', { detail: 1 }); await t.flush();
  assert.deepEqual(t.opened.map((a) => a[0].id), [4]);
  assert.deepEqual({ ...t.opened[0][3].known }, { title: 'Mr Halfway', subtitle: 'S1 E4' }); // round 13: one episode form (was "S1 · E4")
});

// 12-23: with no credits found the last 20 s were a guess that covered a cartoon's last scene. Now nothing covers the
// story; the words wait for the real end, which moves on as before.
test('no credits found: no card over the story, the words at the real end', async () => {
  const t = await episode({ status: status('downloading', null, 0.3) });
  for (const at of [1700, 1780, 1790, 1799]) {
    await t.at(at);
    assert.equal(t.card().shown, false, `${at} s: before, the card covered the last 20 s`);
  }
  await t.toEnd();
  assert.equal(t.endNext(), 'S1 E4 is still downloading to your library… 30% so far');
});

test('a catalog show whose episode list hasn\'t come yet: words, never its file opened past the show', async () => {
  const t = await episode({ status: status('downloading', 4, 0.5), lookedUp: false });
  await t.at(1790);
  assert.equal(t.card().go, null);
  await t.toEnd();
  assert.equal(t.opened.length, 0);
});

test('after an idle hour the question persists through the end until an explicit choice', async () => {
  const t = await episode({ status: status('missing', null), credits: 1700, remembered: true });
  const now = t.ctx.Date.now;
  t.ctx.Date.now = () => now() + 3_600_000;
  await t.at(1700);
  assert.equal(byClass(t, 'upnext-label').textContent, 'Still watching?');
  await t.at(1717);
  await t.toEnd();
  assert.equal(t.endNext(), 'Still watching?');
  assert.equal(t.played.length, 0);
  byClass(t, 'player-end-go').emit('click', { detail: 1 });
  await t.flush();
  assert.equal(t.played.length, 1);
  assert.equal(t.ctx.state.unattended, 0);
});

test('a real tap resets the idle hour, pointer drift does not', async () => {
  for (const type of ['pointerdown', 'pointermove']) {
    const t = await episode({ status: status('downloading', 4, 0.4), credits: 1700 });
    const now = t.ctx.Date.now;
    t.ctx.Date.now = () => now() + 3_500_000;
    t.ctx.$('#player-dialog').emit(type, { type });
    t.ctx.Date.now = () => now() + 3_600_000;
    await t.at(1700);
    await t.at(1717);
    assert.equal(t.played.length, type === 'pointerdown' ? 1 : 0);
  }
});

test('an idle local episode waits even if the player jumps straight to ended', async () => {
  const t = await episode({ status: status('downloading', 4, 0.5), library: true });
  const now = t.ctx.Date.now;
  t.ctx.Date.now = () => now() + 3_600_000;
  await t.toEnd();
  assert.equal(t.endNext(), 'Still watching?');
  assert.equal(t.opened.length, 0);
  const next = byClass(t, 'player-end-go');
  assert.equal(next.hidden, false);
  next.emit('click', { detail: 1 });
  await t.flush();
  assert.deepEqual(t.opened.map((args) => args[0].id), [4]);
});
