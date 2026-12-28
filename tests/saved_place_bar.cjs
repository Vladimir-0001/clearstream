'use strict';
// #278 (docs/IOS-PLAYBACK.md "The saved place on the bar from the first moment"). The real openPlayer in the shared
// harness. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/saved_place_bar.cjs
// A film opened from its own link, saved at 23:04: while "Preparing…" the bar sat at 0:00 (the element's own clock,
// before the start had landed) and then jumped to 23:04, so a person thought the place was lost.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SAVED = 1384; // 23:04
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' });
const WAYS = [
  ['Apple HLS, the whole film as one timeline', { apple: true, session: vod }],
  ['Apple HLS, a session starting at the place', { apple: true }],
  ['hls.js, a session starting at the place', {}],
  ['hls.js, the whole film as one timeline', { session: vod }],
  ['the file itself (direct)', { info: { mode: 'direct' } }],
];

async function opened(opts, position = SAVED) {
  const t = harness.player({ mediaEvents: true, position, ...opts });
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}), text: async () => '#EXTM3U\n' });
  await t.open();
  const clock = t.elements.find((e) => e.attrs?.class === 'player-time'), bar = t.elements.find((e) => e.attrs?.class === 'player-seek');
  return { t, read: () => ({ at: +bar.value, said: String(clock.textContent) }) };
}
const atPlace = (seen, at, when) => {
  assert.equal(seen.at, at, `${when}: the bar is at ${at} s (it read ${seen.at})`);
  assert.ok([`${at === SAVED ? '23:04' : '0:00'} / 1:34:17`, `−${at === SAVED ? '1:11:13' : '1:34:17'}`].includes(seen.said), `${when}: the clock says ${seen.said}`);
};

for (const [way, opts] of WAYS) {
  test(`${way}: the saved place is on the bar from the first moment, never 0:00 first`, async () => {
    const { t, read } = await opened(opts);
    atPlace(read(), SAVED, 'opened ("Preparing…")');
    await t.answer();
    atPlace(read(), SAVED, 'the session answered');
    const v = t.video();
    v.duration = 5657.12; // the element knows the length once its metadata is in
    for (const ev of ['loadstart', 'durationchange', 'loadedmetadata', 'progress', 'timeupdate']) {
      v.emit(ev); await t.flush();
      atPlace(read(), SAVED, ev);
    }
    await t.advance(1000);
    atPlace(read(), SAVED, 'a second on, still preparing');
  });
}

test('guard: a film with no saved place starts at 0:00, as before', async () => {
  const { t, read } = await opened({}, 0);
  atPlace(read(), 0, 'opened');
  await t.answer();
  atPlace(read(), 0, 'answered');
});

test('guard: once it plays, the bar follows the film itself', async () => {
  const { t, read } = await opened({});
  await t.answer(); await t.plays(6); // this session starts at the place: the element reads 6 s in
  assert.equal(read().at, SAVED + 6);
});
