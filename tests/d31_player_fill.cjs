'use strict';
// Day 31, the web player's Fit / Fill (docs/IOS-PLAYBACK.md "Day 31: Fit / Fill in the web player"). Owner: "the only thing
// I miss is the zoom fill in the native iOS player because of the camera dock". The real openPlayer in the shared harness
// (tests/player_harness.js) with the stage and the film given real sizes.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_player_fill.cjs
// F1  A phone held sideways (a 844×390 stage, a 16:9 film) is offered Fill; Fill scales the picture by the stage's aspect
//     over the film's (1.2173) and marks the stage; Fit puts it back; the choice is remembered on the device.
// F2  Nowhere it makes no sense: a desktop (fine pointer), a picture that already fits, a portrait phone and a 4:3 film
//     on a phone (the crop would be more than a third), audio, and a film whose size is not known yet.
// F3  Pinch out fills, pinch in fits, once per gesture, only where Fill is offered; two fingers never zoom the page.
// F4  A rotation (the window's resize) lays it out again: back in portrait the button goes and the picture is Fit.
// F5  Fingers on the scrub bar, or a scrub under way, are not a pinch.
// F6  Android TV loads the TV app, not this page.
// F7  A scrub that starts in the middle of a pinch ends the pinch: the same gesture then changes nothing.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const PHONE = { w: 844, h: 390 }, FILM = { w: 1920, h: 1080 };
// the last one: openPlayer first puts up a loading shell with the same class
const stageOf = (t) => t.elements.filter((e) => e.tag === 'div' && /\bplayer-stage\b/.test(e.attrs.class ?? '')).at(-1);
const fillButton = (t) => t.elements.find((e) => e.tag === 'button' && /^(Fill screen|Fit to screen)$/.test(e.attrs['aria-label'] ?? ''));

// A player on a device: `coarse` (a touch screen), the stage's size and the film's; `storage` shared between players.
async function device({ coarse = true, stage = PHONE, film = FILM, kind = 'video', storage = new Map(), meta = true } = {}) {
  const listeners = new Map();
  const props = {};
  const t = harness.player({
    recordClasses: true, item: { id: 1, title: 'Sandbox Film', kind, mtime: 1 },
    context: {
      matchMedia: (q) => ({ matches: coarse && q === '(pointer: coarse)' }),
      localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v), removeItem: (k) => storage.delete(k) },
      addEventListener: (name, fn) => listeners.set(name, [...(listeners.get(name) ?? []), fn]),
      removeEventListener: (name, fn) => listeners.set(name, (listeners.get(name) ?? []).filter((f) => f !== fn)),
    },
  });
  await t.open({ paused: true }); await t.answer();
  const stageEl = stageOf(t), v = t.video() ?? t.elements.find((e) => e.tag === 'audio');
  stageEl.style = { setProperty: (k, value) => { props[k] = value; } };
  Object.assign(stageEl, { clientWidth: stage.w, clientHeight: stage.h });
  if (meta && v) { Object.assign(v, { videoWidth: film.w, videoHeight: film.h }); v.emit('loadedmetadata'); }
  await t.flush();
  const resize = async (size, filmSize = film) => {
    Object.assign(stageEl, { clientWidth: size.w, clientHeight: size.h }); Object.assign(v, { videoWidth: filmSize.w, videoHeight: filmSize.h });
    for (const fn of listeners.get('resize') ?? []) fn({}); await t.flush();
  };
  const touch = (spread) => [{ clientX: 400 - spread / 2, clientY: 200 }, { clientX: 400 + spread / 2, clientY: 200 }];
  const pinch = (from, to) => {
    const moves = [];
    stageEl.emit('touchstart', { touches: touch(from) });
    for (const spread of [from, (from + to) / 2, to, to]) {
      const e = { touches: touch(spread), defaultPrevented: false };
      e.preventDefault = () => { e.defaultPrevented = true; }; // (emit hands the page a copy, so no `this`)
      stageEl.emit('touchmove', e); moves.push(e);
    }
    stageEl.emit('touchend', { touches: [] });
    return moves;
  };
  return { t, stage: stageEl, v, props, storage, listeners, resize, pinch, touch, button: () => fillButton(t),
    filled: () => t.classesOf(stageEl).includes('is-fill'), scale: () => +props['--fill'] };
}

test('F1. a phone held sideways is offered Fill; it covers the stage, Fit puts it back, and the choice is remembered', async () => {
  const d = await device();
  assert.equal(d.button().hidden, false, 'the button is there');
  assert.equal(d.button().attrs['aria-label'], 'Fill screen');
  assert.equal(d.filled(), false, 'Fit until the viewer chooses');
  d.button().emit('click', { detail: 1 }); await d.t.flush();
  const cover = PHONE.w / PHONE.h / (FILM.w / FILM.h);
  assert.ok(Math.abs(d.scale() - cover) < 1e-3, `scaled by ${d.scale()} (the stage's aspect over the film's: ${cover.toFixed(4)})`);
  assert.equal(d.filled(), true);
  assert.equal(d.button().attrs['aria-label'], 'Fit to screen', 'the button now says what it does');
  assert.equal(d.storage.get('clearstream.player.fill'), '1');
  // the next film on this device opens filled
  const next = await device({ storage: d.storage });
  assert.equal(next.filled(), true, 'remembered on this device');
  next.button().emit('click', { detail: 1 }); await next.t.flush();
  assert.equal(next.filled(), false);
  assert.equal(next.storage.get('clearstream.player.fill'), '0');
});

test('F2. no button where Fill makes no sense (and a remembered Fill is not applied there)', async () => {
  const remembered = [['clearstream.player.fill', '1']];
  const cases = {
    'a desktop (fine pointer)': { coarse: false },
    'a picture that already fits (16:9 on 16:9)': { stage: { w: 1600, h: 900 } },
    'a portrait phone (the crop would be a sliver)': { stage: { w: 390, h: 844 } },
    'a 4:3 film on a phone (more than a third cropped)': { film: { w: 1440, h: 1080 } },
    'audio': { kind: 'audio' },
    'a film whose size is not known yet': { meta: false },
  };
  for (const [name, options] of Object.entries(cases)) {
    const d = await device({ ...options, storage: new Map(remembered) });
    assert.equal(d.button()?.hidden !== false, true, `${name}: no button`);
    assert.equal(d.filled(), false, `${name}: Fit, whatever was remembered`);
    assert.equal(d.scale() || 1, 1, `${name}: no scaling`);
  }
});

test('F3. pinch out fills, pinch in fits, once per gesture; two fingers never zoom the page', async () => {
  const d = await device();
  const out = d.pinch(100, 200);
  assert.equal(d.filled(), true, 'pinch out fills');
  // two fingers on the picture are the player's, not the page's: the touchmove handler is non-passive and prevents it
  // (iOS Safari ignores user-scalable=no; the stage's touch-action is the second layer, styles.css)
  assert.ok(out.slice(1).every((e) => e.defaultPrevented), 'two fingers on the picture are the player\'s, not the page\'s');
  d.pinch(200, 100);
  assert.equal(d.filled(), false, 'pinch in fits');
  assert.equal(d.storage.get('clearstream.player.fill'), '0', 'and the pinch is remembered like the button');
  d.pinch(100, 110); // a small pinch: the fingers settling, not a gesture
  assert.equal(d.filled(), false, 'under a fifth of the spread changes nothing');
  // one gesture is one change, however far it goes
  d.stage.emit('touchstart', { touches: d.touch(100) });
  d.stage.emit('touchmove', { touches: d.touch(130), preventDefault() {} });
  assert.equal(d.filled(), true);
  d.stage.emit('touchmove', { touches: d.touch(60), preventDefault() {} });
  assert.equal(d.filled(), true, 'the same gesture does not flip it back');
  d.stage.emit('touchend', { touches: [] });
  // one finger is not a pinch and is not ours to stop
  const one = { touches: [{ clientX: 1, clientY: 1 }], defaultPrevented: false };
  one.preventDefault = () => { one.defaultPrevented = true; };
  d.stage.emit('touchstart', one); d.stage.emit('touchmove', one);
  assert.equal(one.defaultPrevented, false);
  // where Fill is not offered, a pinch does nothing
  const desk = await device({ coarse: false });
  desk.pinch(100, 200);
  assert.equal(desk.filled(), false);
  assert.equal(desk.storage.get('clearstream.player.fill') ?? null, null, 'and writes nothing');
});

test('F4. a rotation lays it out again: back in portrait the button goes and the picture is Fit', async () => {
  const d = await device();
  d.button().emit('click', { detail: 1 }); await d.t.flush();
  assert.equal(d.filled(), true);
  await d.resize({ w: 390, h: 844 });
  assert.equal(d.button().hidden, true);
  assert.equal(d.filled(), false);
  assert.equal(d.storage.get('clearstream.player.fill'), '1', 'the choice itself is kept for the next time it is sideways');
  await d.resize(PHONE);
  assert.equal(d.button().hidden, false);
  assert.equal(d.filled(), true, 'sideways again: Fill, as chosen');
  // another phone's shape (a 932×430 landscape) and a 2.39:1 film
  await d.resize({ w: 932, h: 430 }, { w: 1920, h: 804 });
  assert.ok(Math.abs(d.scale() - (1920 / 804) / (932 / 430)) < 1e-3, `a wider film than the screen is covered by its own aspect over the screen's: ${d.scale()}`);
});

test('F5. a second finger added during a scrub is not a pinch (and neither is a pinch that began on the bar)', async () => {
  const d = await device();
  const onBar = (e) => ({ ...e, target: { closest: (sel) => (sel === '.player-scrub' ? {} : null) } });
  // a scrub under way (the bar's input event), then a second finger on the picture and a wide spread
  const bar = d.t.elements.find((e) => e.tag === 'input' && /player-seek/.test(e.attrs.class ?? ''));
  bar.emit('input');
  d.pinch(100, 200);
  assert.equal(d.filled(), false, 'while scrubbing, pinch out does nothing');
  bar.emit('change'); // the scrub ends
  d.pinch(100, 200);
  assert.equal(d.filled(), true, 'after the scrub the same pinch fills');
  d.pinch(200, 100);
  assert.equal(d.filled(), false);
  // fingers that began on the scrub bar, before any input event
  d.stage.emit('touchstart', onBar({ touches: [{ clientX: 100, clientY: 380 }] }));
  d.stage.emit('touchstart', { touches: d.touch(100) });
  d.stage.emit('touchmove', { touches: d.touch(220), preventDefault() {} });
  assert.equal(d.filled(), false, 'a touch that started on the bar belongs to the bar');
  d.stage.emit('touchend', { touches: [] });
  d.pinch(100, 200);
  assert.equal(d.filled(), true, 'the next gesture is free again');
});

test('F6. Android TV never loads this page: its shell opens the TV app (apps/tv-web), which has no Fill', () => {
  const fs = require('node:fs'), path = require('node:path');
  const shell = fs.readFileSync(path.join(__dirname, '..', 'apps', 'android', 'app', 'src', 'main', 'java', 'com', 'clearstream', 'android', 'shell', 'Shell.kt'), 'utf8');
  // day 34: appUrl may add the home row's "&play=<id>" (a number), and nothing else
  assert.match(shell, /fun appUrl\(server: String, playId: Long\? = null\): String =\s*"\$server\/tv\/\?launcher=android" \+ \(playId\?\.let \{ "&play=\$it" \} \?: ""\)/, 'the Android TV WebView opens SERVER/tv/ only');
  const tvApp = fs.readdirSync(path.join(__dirname, '..', 'apps', 'tv-web', 'www', 'js')).map((f) => fs.readFileSync(path.join(__dirname, '..', 'apps', 'tv-web', 'www', 'js', f), 'utf8')).join('\n');
  assert.ok(!/player\.fill|pointer: coarse/.test(tvApp), 'the TV app has no Fill, so a TV remote never meets the button');
});

test('F7. a scrub that starts in the middle of a pinch ends it: the fingers still down change nothing', async () => {
  const d = await device();
  const bar = d.t.elements.find((e) => e.tag === 'input' && /player-seek/.test(e.attrs.class ?? ''));
  // two fingers down on the picture, a small spread (under a fifth), then the scrub bar's input event, then a wide spread
  d.stage.emit('touchstart', { touches: d.touch(100) });
  d.stage.emit('touchmove', { touches: d.touch(110), preventDefault() {} });
  bar.emit('input');
  const wide = { touches: d.touch(220), defaultPrevented: false };
  wide.preventDefault = () => { wide.defaultPrevented = true; };
  d.stage.emit('touchmove', wide);
  assert.equal(d.filled(), false, 'a scrub began mid-pinch, so the wide spread does not fill');
  assert.equal(wide.defaultPrevented, true, 'two fingers still never zoom the page');
  d.stage.emit('touchend', { touches: [] });
  bar.emit('change');
  d.pinch(100, 200);
  assert.equal(d.filled(), true, 'the next gesture is free again');
});
