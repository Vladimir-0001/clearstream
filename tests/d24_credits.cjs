'use strict';
// Day 24 (owner's P0; docs/EPISODES.md "Day 24: credits on 10-bit and dark endings"). The real openPlayer in the shared
// harness. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_credits.cjs
// /credits without credits but with a `guess` (78 s before the end): the Up next card is offered there, its ring fills
// by the real end and nothing moves on before it. Found credits keep their 15 s countdown.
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

test('no credits found: the card is offered at the guess and moves on only at the real end (before: the last 20 s)', async () => {
  const t = await episode({ start: null, duration: 1800, guess: 1722 });
  await t.at(120); await t.at(1700);
  assert.equal(t.shown(), false);
  await t.at(1722); await t.at(1723);
  assert.equal(t.shown(), true, 'the card at 78 s before the end; before day 24 it came at 1780');
  await t.at(1761);
  assert.equal(t.fills.at(-1), '50%', 'the ring fills by the real end, not a 15 s countdown');
  await t.at(1790);
  assert.equal(t.moved(), 0, 'an offer only: nothing moved on before the file ended');
  t.video().currentTime = 1798; t.video().emit('ended'); await t.flush();
  assert.equal(t.moved(), 1, 'at the end it moves on as before');
});

test('credits found (the opening card rule): the 15 s countdown, as for any found credits', async () => {
  const t = await episode({ start: 1733, duration: 1800 });
  await t.at(120); await t.at(1733); await t.at(1740);
  assert.equal(t.shown(), true);
  assert.equal(t.moved(), 0);
  await t.at(1749);
  assert.equal(t.moved(), 1);
});

test('no verdict (a failed read, an older server): the last 20 s as before', async () => {
  const t = await episode({ start: null });
  await t.at(120); await t.at(1722); await t.at(1770);
  assert.equal(t.shown(), false);
  await t.at(1781);
  assert.equal(t.shown(), true);
});
