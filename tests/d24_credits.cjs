'use strict';
// Day 24 (owner's P0; docs/EPISODES.md "Day 24: credits on 10-bit and dark endings"). The real openPlayer in the shared
// harness. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_credits.cjs
// /credits without credits (a `guess` or no verdict): no Up next card over the story, the real end moves on (12-23;
// day 24 offered the card at the guess). Bug #103 (12-24, no Up next card on a show without credits marks): with the
// server's no-credits verdict the card shows for the last 10 s only, its ring filling to the real end, which moves on;
// never when a scene follows the credits. Found credits keep their 15 s countdown.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));

// Mr Halfway S1 E2 (30 min here) from 0:00, its next episode on the NAS. `answer`: what /credits says.
async function episode(answer) {
  const played = [], opened = [];
  const t = harness.player({ position: 0, info: { mode: 'remux', duration: 1800 }, nas: harness.fakeNas({ others: [] }), context: {
    nextEpisodeAfter: () => ({ season: 1, episode: 3, title: 'Three', released: '2018-04-01' }), epShort: (s, e) => `S${s} E${e}`,
    sheetFor: () => ({ avail: {} }), refreshAvailability: async () => {}, localFor: () => ({ id: 3 }), downloadFor: () => null,
    pressPlay: async (...a) => { played.push(a); },
    cachedApi: async () => ({ items: [{ name: 'Mr Halfway', title: null, files: [
      { media: { id: 1, rel_path: 'Mr Halfway/S01E02.mkv' }, season: 1, episodes: [2] },
      { media: { id: 3, rel_path: 'Mr Halfway/S01E03.mkv' }, season: 1, episodes: [3] }] }] }) } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx); // the card's timing
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => {
    if (url.endsWith('/credits')) return Promise.resolve(answer);
    if (!url.endsWith('/display')) return api(url, opts);
    return Promise.resolve({ title: 'Mr Halfway', subtitle: 'S1 · E2 · Two', kind: 'series', title_id: 'tt7', season: 1,
      episode: 2, next_status: { season: 1, episode: 3, title: 'Three', state: 'ready', media_id: 3, released: '2018-04-01' } });
  };
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...a) => (a[0]?.id === 1 && !opened.length ? realOpen(...a) : void opened.push(a));
  t.moved = () => played.length + opened.length;
  const series = { title: { title: 'Mr Halfway', episodes: [] }, season: 1, episode: 2 };
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S01E02', kind: 'video', mtime: 1 }, null, series, {});
  await t.flush(); await t.answer(); await t.plays(0);
  const go = byClass(t, 'upnext-go');
  t.fills = [];
  go.style = { setProperty: (name, value) => { if (name === '--fill') t.fills.push(value); } };
  t.shown = () => !byClass(t, 'player-upnext').hidden;
  t.at = async (at) => { const v = t.video(); v.currentTime = at; v.emit('timeupdate'); await t.flush(); };
  return t;
}

// 12-23: the guess, and before it the last 20 s, covered a cartoon's last scene under colored credits the detector
// can't see. #103 (12-24): but with no card at all the next episode came unannounced. Without credits
// found the card shows for the last 10 s only; its ring fills by the video's own time and the real end, not a
// countdown, moves on, so no story is ever cut.
test('#103 no credits found: the card shows for the last 10 s only, its ring fills to the real end, which moves on', async () => {
  const t = await episode({ start: null, duration: 1800, guess: 1722 });
  for (const at of [120, 1700, 1722, 1723, 1761, 1781, 1789.5]) {
    await t.at(at);
    assert.equal(t.shown(), false, `${at} s: never over the story before the last 10 s (not at the guess, 1722)`);
  }
  await t.at(1790);
  assert.equal(t.shown(), true, '1790 s: the last 10 s show the Up next card (c2112332: no card before the end at all)');
  assert.equal(t.text(byClass(t, 'upnext-label')), 'Up next');
  assert.equal(t.text(byClass(t, 'upnext-stay')), 'Keep watching');
  await t.at(1795);
  assert.equal(t.fills.at(-1), '50%', 'the ring is half full halfway through the last 10 s');
  await t.at(1799.9);
  assert.equal(t.shown(), true);
  assert.equal(t.moved(), 0, 'nothing moves on before the file ends: the ring is not a countdown that cuts the story');
  t.video().currentTime = 1800; t.video().emit('ended'); await t.flush();
  assert.equal(t.moved(), 1, 'the real end moves on');
});

test('#103 no credits found, paused or slow in the last 10 s: the ring waits with the picture', async () => {
  const t = await episode({ start: null, duration: 1800, guess: 1722 });
  await t.at(1792);
  t.video().paused = true;
  for (let i = 0; i < 5; i++) await t.at(1792);
  assert.equal(t.fills.at(-1), '20%');
  assert.equal(t.moved(), 0, 'a pause in the last seconds never starts the next episode');
});

test('#103 no credits found: Keep watching hides the card and holds the next episode at the end', async () => {
  const t = await episode({ start: null, duration: 1800, guess: 1722 });
  await t.at(1792);
  assert.equal(t.shown(), true);
  byClass(t, 'upnext-stay').emit('click', { detail: 1 }); await t.flush();
  assert.equal(t.shown(), false);
  for (const at of [1795, 1799]) { await t.at(at); assert.equal(t.shown(), false, `${at} s: stays away`); }
  t.video().currentTime = 1800; t.video().emit('ended'); await t.flush();
  assert.equal(t.moved(), 0, 'Keep watching holds it, as for found credits');
});

test('#103 a scene follows the credits (day 51, #92): no card in the last 10 s either', async () => {
  const t = await episode({ start: null, credits: 1690, duration: 1800, guess: 1722 });
  for (const at of [1690, 1722, 1790, 1795, 1799.9]) {
    await t.at(at);
    assert.equal(t.shown(), false, `${at} s: the scene after the credits plays without a card`);
  }
});

// The desk's #918 R1 (must-fix 1): the tail has no `t < end` (an HLS clock passes the end before `ended`), so at the
// real end it ran on beside the end card. Where the end doesn't move on ("Still watching?" after 3 unattended
// episodes) the screen showed the question twice, with two Play now buttons.
test('#918 the real end without moving on (Still watching?): only the end card asks, the Up next card goes', async () => {
  const t = await episode({ start: null, duration: 1800, guess: 1722 });
  t.ctx.state.unattended = 3;
  await t.at(1795);
  assert.equal(t.shown(), true);
  await t.at(1800.4); // an HLS clock past the end before `ended`: no blink
  assert.equal(t.shown(), true, 'the card stays up until the real end');
  const v = t.video();
  v.currentTime = 1800; v.paused = true; v.ended = true; v.emit('pause'); v.emit('ended'); await t.flush();
  assert.equal(t.moved(), 0, 'the fourth unattended episode waits for a tap');
  assert.equal(byClass(t, 'player-end').hidden, false, 'the end card asks');
  assert.equal(t.shown(), false, 'before: the Up next card stayed beside the end card (two Play now buttons)');
  v.emit('timeupdate'); await t.flush();
  assert.equal(t.shown(), false, 'a timeupdate at the end brings it back neither');
});

// Should-fix 4: the status line is emptied when the card goes, so a second showing (a seek back, a replay) is said.
test('#918 the card is said again on its next showing', async () => {
  const t = await episode({ start: null, duration: 1800, guess: 1722 });
  const said = () => t.text(byClass(t, 'player-upnext-said'));
  await t.at(1792);
  assert.match(said(), /^Up next/);
  await t.at(1700);
  assert.equal(t.shown(), false);
  assert.equal(said(), '', 'before: the old words stayed, so the same text was written again and not said');
  await t.at(1792);
  assert.match(said(), /^Up next/);
});

// Must-fix 2 and should-fix 3: the card's bottom follows the controls (a transition) and it rises in (an animation).
// Where it comes to rest it is measured again, paused too (no timeupdate), so the words never sit under it.
test('#918 the words step up to where the card comes to rest, paused too', async () => {
  const t = await episode({ start: null, duration: 1800, guess: 1722 });
  const card = byClass(t, 'player-upnext'), stage = t.elements.find((e) => [...(e.kids ?? [])].includes(card));
  const tops = [];
  stage.style = { setProperty: (name, value) => { if (name === '--upnext-top') tops.push(value); } };
  stage.getBoundingClientRect = () => ({ top: 0, bottom: 800, height: 800 });
  let top = 708; // mid rise: 8px low
  card.getBoundingClientRect = () => ({ top, bottom: top + 80, height: 80 });
  await t.at(1792);
  assert.deepEqual(tops, ['100px']);
  t.video().paused = true;
  top = 700; card.emit('animationend', { target: card });
  assert.deepEqual(tops, ['100px', '108px'], 'before: measured only mid rise');
  top = 600; card.emit('transitionend', { target: card }); // the controls woke: the card rose
  assert.deepEqual(tops, ['100px', '108px', '208px'], 'before: stale until a timeupdate (none while paused)');
  card.emit('transitionend', { target: {} }); // a button's own hover fade inside it
  assert.equal(tops.length, 3);
});

test('credits found (the opening card rule): the 15 s countdown, as for any found credits', async () => {
  const t = await episode({ start: 1733, duration: 1800 });
  await t.at(120); await t.at(1733); await t.at(1740);
  assert.equal(t.shown(), true);
  assert.equal(t.moved(), 0);
  await t.at(1749);
  assert.equal(t.moved(), 1);
});

test('no verdict (a failed read, still downloading, an older server): no card, not even the last 10 s; the end moves on', async () => {
  const t = await episode({ start: null });
  for (const at of [120, 1722, 1770, 1781, 1795, 1799]) {
    await t.at(at);
    assert.equal(t.shown(), false, `${at} s: before, the card came for the last 20 s`);
  }
  t.video().currentTime = 1800; t.video().emit('ended'); await t.flush();
  assert.equal(t.moved(), 1);
});
