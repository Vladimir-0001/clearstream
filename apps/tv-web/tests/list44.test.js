'use strict';
// Bugfinder #44 (clearstream-nas/docs/SUBTITLE-WARMUP.md "Bugfinder #44: the list of a file still downloading"): one busy
// answer to the player's one ask for the track list (a 503 "Media changed", Retry-After 1, as a fresh Get & play file
// gave in production) left the episode without a Subtitles button: it lit only once a list arrived. The whole TV app
// in tv_harness (no Chrome, a virtual clock): the player asks again after the Retry-After, until a list arrives, the
// episode ends, or 4 re-asks; an answer that is not busy (a 404) is never asked again.
// Run: node --test tests/list44.test.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { tv, reply } = require('./tv_harness.js');

const ID = 4401;
const LIST = [{ id: 's0', label: 'English', language: 'en', forced: false }];
const busy = (after) => reply(503, { detail: 'Media changed' }, { 'Retry-After': String(after) });

async function playing(answer) {
  const at = [];
  const t = await tv({ media: [ID], answers: { [`/api/media/${ID}/subtitles`]: (req) => { at.push(req.at); return answer(at.length - 1); } } });
  await t.open(ID);
  await t.answer();
  await t.manifest();
  await t.plays(2);
  const button = () => t.H.screens.player.el.querySelectorAll('.osd-btn').find((b) => b.getAttribute('aria-label') === 'Subtitles');
  // Subtitles first (docs/TV-FINDING-AND-PLAYER.md): the button keeps its place from the first moment, quiet until the
  // list comes; "shown" is now lit.
  return { t, at, shown: () => { assert.equal(button().classList.contains('hidden'), false, 'never hidden'); return !button().classList.contains('quiet'); } };
}

test('a 503 first, the list second: Subtitles comes after the Retry-After', async () => {
  const { t, at, shown } = await playing((n) => (n === 0 ? busy(1) : LIST));
  assert.equal(at.length, 1);
  assert.equal(shown(), false);
  await t.advance(1000);
  assert.equal(at.length, 2, 'asked again once the Retry-After passed');
  assert.ok(at[1] - at[0] >= 1000, `${at[1] - at[0]} ms`);
  assert.equal(shown(), true, 'the Subtitles button');
  await t.advance(60000);
  assert.equal(at.length, 2, 'no more asks once the list is there');
});

test('bounded: a list that stays busy is asked 5 times in all, the wait capped at 30 s', async () => {
  const { t, at, shown } = await playing(() => busy(120));
  await t.advance(30000);
  assert.equal(at.length, 2, 'a Retry-After of 120 s waits 30 s');
  await t.advance(300000);
  assert.equal(at.length, 5, 'the first ask and 4 re-asks');
  assert.equal(shown(), false);
});

test('the episode left while it waits: never asked again', async () => {
  const { t, at } = await playing(() => busy(5));
  await t.key('back');
  await t.flush();
  assert.notEqual(t.screen(), 'player', 'the player closed');
  await t.advance(60000);
  assert.equal(at.length, 1);
});

test('no answer, then list: a dropped request is asked again (status 0)', async () => {
  // #44 R1: the TV api() makes a rejected fetch status 0, which counts as busy, as on the web.
  const { t, at, shown } = await playing((n) => { if (n === 0) throw new TypeError('Failed to fetch'); return LIST; });
  assert.equal(at.length, 1);
  assert.equal(shown(), false);
  await t.advance(2000);
  assert.equal(at.length, 2, 'asked again after no answer');
  assert.equal(shown(), true, 'the Subtitles button');
  await t.advance(60000);
  assert.equal(at.length, 2, 'no more asks once the list is there');
});

test('a 404 is an answer, never asked again', async () => {
  const { t, at } = await playing(() => reply(404, { detail: 'Not found' }));
  await t.advance(60000);
  assert.equal(at.length, 1);
});
