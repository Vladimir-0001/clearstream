'use strict';
// Day 10 review fixes, web (docs/IOS-PLAYBACK.md "Day 10 review fixes"). The real openPlayer in the shared harness
// (tests/player_harness.js), as tests/d10_player.cjs drives it.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d10_review_web.cjs
// R1  a touch with no click of its own (a pan or pinch the browser took, a swipe, a long press) no longer drops a
//     later click that came with no pointerdown (an assistive-technology activation); D9-8's drops are kept
// R2  the audio menu's "can't convert" line is the menu's description and the playing track's, so a screen reader
//     says it (a <p> in a role="menu" is skipped, and a disabled item takes no focus)
// (R3, the main button's resume words rendered rather than matched in the source, is in tests/d10_resume.cjs.)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });

// A player playing a conversion, with its stage and Quality button, and the controls shown (`shown`) or hidden.
async function playing() {
  const t = harness.player({ info: { mode: 'transcode' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  const stage = t.elements.find((e) => String(e.attrs?.class ?? '').startsWith('player-stage') && e.listeners.has('pointerdown'));
  const controls = t.elements.find((e) => e.attrs?.class === 'player-controls');
  const quality = t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
  controls.contains = (n) => n === quality;
  // The click's target: the Quality button, inside the bar.
  const onQuality = Object.assign(Object.create(quality), { closest: (s) => (s.includes('player-controls') ? controls : null) });
  return { t, stage, quality, onQuality };
}
const touch = (stage, type, target) => stage.emit(type, { pointerType: 'touch', pointerId: 7, target });
// A click on Quality as a browser dispatches it (capture listeners on the stage first); `detail` 1 is a pointer's or an
// assistive technology's activation, 0 a key's.
function click(stage, target, detail = 1) {
  const down = { target, prevented: false, preventDefault() { this.prevented = true; } };
  for (const fn of stage.listeners.get('mousedown') || []) fn(down);
  const e = { target, detail, prevented: false, stopped: false,
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
  for (const fn of stage.listeners.get('click') || []) { if (e.stopped) break; fn(e); }
  return { pressed: !down.prevented, clicked: !e.prevented && !e.stopped };
}

// ---------- R1: a touch with no click of its own

test('R1. a pan or pinch on the picture (pointercancel), then an activation with no pointerdown: Quality takes it', async () => {
  const { t, stage, onQuality } = await playing();
  stage.matches = () => true; // controls shown: the first-tap swallow is not in play
  touch(stage, 'pointerdown', stage);
  touch(stage, 'pointercancel', stage);
  await t.advance(200);
  const got = click(stage, onQuality);
  assert.ok(got.clicked && got.pressed, 'before: dropped, as if the picture had been under the finger');
});

test('R1. a swipe or long press (pointerup, no click), then an activation a second later: Quality takes it', async () => {
  const { t, stage, onQuality } = await playing();
  stage.matches = () => true;
  touch(stage, 'pointerdown', stage);
  await t.advance(800); // a long press
  touch(stage, 'pointerup', stage);
  await t.advance(1500);
  const got = click(stage, onQuality);
  assert.ok(got.clicked && got.pressed, 'before: dropped for as long as no other click came');
});

test('R1. guard (D9-8): a tap\'s own click on a control the finger never met still drops, also on a busy page', async () => {
  for (const busyMs of [0, 1500, 5000]) {
    const { t, stage, quality, onQuality } = await playing();
    stage.matches = () => true; // is-loading just set: the classes say shown
    touch(stage, 'pointerdown', stage);
    if (busyMs) await t.advance(busyMs); // the page busy while the finger is down; its up and click queue together
    touch(stage, 'pointerup', stage);
    const got = click(stage, onQuality);
    assert.ok(!got.clicked && !got.pressed, `busy ${busyMs} ms: the hidden button took the tap`);
    assert.notEqual(t.document.activeElement, quality);
  }
});

test('R1. guards: a tap whose click is a little late still drops; a key\'s click and a tap on the button press it', async () => {
  const late = await playing();
  late.stage.matches = () => true;
  touch(late.stage, 'pointerdown', late.stage);
  touch(late.stage, 'pointerup', late.stage);
  await late.t.advance(400);
  assert.ok(!click(late.stage, late.onQuality).clicked, 'a click 0.4 s after its pointerup is still that tap\'s');
  const key = await playing();
  key.stage.matches = () => true;
  touch(key.stage, 'pointerdown', key.stage);
  touch(key.stage, 'pointerup', key.stage);
  assert.ok(click(key.stage, key.onQuality, 0).clicked, 'a key press (detail 0) is never dropped');
  const onButton = await playing();
  onButton.stage.matches = () => true;
  touch(onButton.stage, 'pointerdown', onButton.onQuality);
  touch(onButton.stage, 'pointerup', onButton.onQuality);
  assert.ok(click(onButton.stage, onButton.onQuality).clicked, 'the finger met the shown button: it presses');
});

test('R1. guard (the owner\'s P0): a tap on the picture with the controls hidden still only wakes them', async () => {
  const { t, stage, onQuality } = await playing();
  stage.matches = () => false;
  touch(stage, 'pointerdown', stage);
  touch(stage, 'pointerup', stage);
  const got = click(stage, onQuality);
  assert.ok(!got.clicked && !got.pressed, 'the newly shown button took the waking tap');
  assert.equal(t.video().paused, false, 'the film plays on');
});

// ---------- R2: the audio menu's line is said

const TRACKS = [
  { codec: 'aac', channels: 2, language: 'eng', title: 'English', default: true },
  { codec: 'aac', channels: 2, language: 'spa', title: 'Español', default: false },
];
const WHY = 'Your library can’t convert this file, so only its own soundtrack can play.';

test('R2. convertible false: the line is the menu\'s description and the playing track\'s; picking another still asks nothing', async () => {
  const t = harness.player({ info: { mode: 'direct', convertible: false, audio: TRACKS } });
  await t.open(); await t.plays(0);
  const menu = t.menu('Audio track').element;
  const [english, spanish] = menu.children.filter(child => child.getAttribute('role') === 'menuitemradio');
  const note = menu.children.find(child => child.getAttribute('id') === menu.getAttribute('aria-describedby'));
  const id = note.getAttribute('id') ?? note.attrs?.id;
  assert.ok(id, 'before: the line had no id, so nothing could point at it');
  assert.equal(note.textContent, WHY);
  assert.equal(menu.getAttribute('aria-describedby'), id, 'before: a screen reader in the menu never heard why');
  assert.equal(english.getAttribute('aria-describedby'), id, 'the playing track, where keyboard focus goes, says it');
  assert.equal(spanish.getAttribute('aria-describedby'), id);
  assert.equal(spanish.disabled, true);
  assert.equal(english.getAttribute('aria-checked'), 'true');
  spanish.emit('click', { detail: 1 });
  await t.flush();
  assert.equal(t.requests.length, 0, 'no session asked for a track the NAS can\'t make');
});

test('R2. guard: a file the NAS can convert has no line and no description', async () => {
  const t = harness.player({ info: { mode: 'direct', audio: TRACKS } });
  await t.open(); await t.plays(0);
  const menu = t.menu('Audio track').element;
  assert.equal(menu.getAttribute('aria-describedby'), null);
  assert.ok(menu.children.every((c) => c.getAttribute('aria-describedby') === null && !c.disabled));
});
