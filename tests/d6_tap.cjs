// Day 6: a tap never pauses by accident (docs/IOS-PLAYBACK.md "Day 6: a tap never pauses by accident").
// The owner (2026-11-22): family members tapped the picture to put the controls away and paused the film. iOS
// Safari 18.2+ sends a tap's click as a PointerEvent whose pointerType is "mouse" (WebKit bug 282988), and since
// round 2 a "mouse" click on the picture played or paused. The pointerdown of the same gesture says "touch".
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d6_tap.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { player } = require('./player_harness.js');

const context = { STEADY_CARDS: '.player-upnext, .player-resumed', onSteadyCard: (target) => !!target?.closest?.('.player-upnext, .player-resumed') };

// A playing film whose stage keeps real classes, with the capture-phase listeners told apart from the others.
async function playing({ shown = false } = {}) {
  const t = player({ context });
  const capture = new WeakSet();
  const add = t.Element.prototype.addEventListener;
  t.Element.prototype.addEventListener = function (name, fn, options) {
    if (options === true || options?.capture) capture.add(fn);
    return add.call(this, name, fn, options);
  };
  t.$('.player-frame').requestFullscreen = () => { t.fullscreen = (t.fullscreen ?? 0) + 1; return Promise.resolve(); };
  t.document.fullscreenEnabled = true;
  await t.open(); await t.answer(); await t.plays(30);
  const stage = t.elements.find((e) => /^player-stage\b/.test(e.attrs?.class ?? '') && e.listeners.has('pointerdown'));
  const classes = new Set(shown ? ['is-active'] : []);
  stage.classList = { add: (c) => classes.add(c), remove: (c) => classes.delete(c), toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)), contains: (c) => classes.has(c) };
  stage.matches = (sel) => sel.split(',').some((part) => {
    const [want, not = ''] = part.split(':not(');
    return [...want.matchAll(/\.([\w-]+)/g)].every((m) => classes.has(m[1])) && ![...not.matchAll(/\.([\w-]+)/g)].some((m) => classes.has(m[1]));
  });
  const video = t.video();
  const big = t.elements.find((e) => /\bplayer-big\b/.test(e.attrs?.class ?? ''));
  big.closest = (sel) => (/player-center/.test(sel) ? big : null);
  // One gesture as a browser delivers it: pointerdown (stage capture, then the dialog), then click (stage capture,
  // the target, stage bubble). `click` is the pointerType the click event itself carries.
  const tap = (target, down = 'touch', click = down, { type = 'click' } = {}) => {
    const event = (name, pointerType) => ({ type: name, pointerType, target, detail: 1, prevented: false, stopped: false,
      preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } });
    const deliver = (name, e) => {
      const at = (node) => [...(node.listeners.get(name) || [])];
      for (const fn of at(stage).filter((f) => capture.has(f))) fn(e);
      if (!e.stopped && target !== stage) for (const fn of at(target)) fn(e);
      if (!e.stopped) for (const fn of at(stage).filter((f) => !capture.has(f))) fn(e);
      if (!e.stopped) for (const fn of at(t.dialog())) fn(e);
    };
    if (down) deliver('pointerdown', event('pointerdown', down));
    const c = event(type, click);
    deliver(type, c);
    return c;
  };
  return { t, stage, classes, video, big, tap };
}

test('iPhone: a tap on the picture with the controls shown hides them and the film keeps playing', async () => {
  // WebKit bug 282988: the tap's click says "mouse" although its pointerdown said "touch".
  const { video, classes, tap } = await playing({ shown: true });
  tap(video, 'touch', 'mouse');
  assert.equal(video.paused, false, 'the film keeps playing');
  assert.equal(classes.has('is-active'), false, 'the controls are put away');
  assert.equal(classes.has('is-dismissed'), true);
});

test('iPhone: a tap on the picture with the controls hidden only shows them', async () => {
  const { video, classes, tap } = await playing();
  tap(video, 'touch', 'mouse');
  assert.equal(video.paused, false, 'the film keeps playing');
  assert.equal(classes.has('is-active'), true, 'the controls show');
  // A second tap puts them away again, still without pausing.
  tap(video, 'touch', 'mouse');
  assert.equal(video.paused, false);
  assert.equal(classes.has('is-active'), false);
});

test('a click with no pointerdown of its own (assistive tech, a synthetic click) never plays or pauses', async () => {
  const { video, tap } = await playing({ shown: true });
  tap(video, 'mouse'); // a real mouse earlier: the pointer type is kept per gesture, not for the next click
  assert.equal(video.paused, true);
  video.paused = false;
  tap(video, null, 'mouse');
  assert.equal(video.paused, false, 'only a click whose own pointerdown was a mouse acts');
});

test('Android Chrome (click says "touch" too) and a pen: a tap only shows or hides', async () => {
  for (const kind of ['touch', 'pen']) {
    const { video, classes, tap } = await playing({ shown: true });
    tap(video, kind);
    assert.equal(video.paused, false, kind);
    assert.equal(classes.has('is-active'), false, kind);
  }
});

test('a tap on the big Pause button pauses, with the controls shown', async () => {
  const { video, big, tap } = await playing({ shown: true });
  const c = tap(big, 'touch', 'mouse');
  assert.equal(c.prevented, false, 'the click reaches Pause');
  assert.equal(video.paused, true, 'Pause pauses');
});

test('a tap on hidden controls only wakes them, even where Pause is about to appear (round-2 audit #4)', async () => {
  const { video, big, classes, tap } = await playing();
  const c = tap(big, 'touch', 'mouse');
  assert.equal(c.stopped, true, 'the click that would land on Pause is dropped');
  assert.equal(video.paused, false);
  assert.equal(classes.has('is-active'), true);
});

test('a real mouse click on the picture plays and pauses, and a double click goes full screen', async () => {
  const { t, video, tap } = await playing();
  tap(video, 'mouse');
  assert.equal(video.paused, true, 'click pauses');
  tap(video, 'mouse');
  assert.equal(video.paused, false, 'click plays');
  const full = t.elements.find(e => e.attrs['aria-label'] === 'Full screen');
  const labels = want => {
    assert.equal(full.attrs['aria-label'], want, 'accessible action names current state');
    assert.equal(full.attrs['data-label'], want, 'visible CSS caption names the same action');
  };
  labels('Full screen');
  tap(video, 'mouse', 'mouse', { type: 'dblclick' });
  assert.equal(t.fullscreen, 1, 'double click toggles full screen');
  t.document.fullscreenElement = t.$('.player-frame');
  t.docListeners.get('fullscreenchange').forEach(fn => fn());
  labels('Exit full screen');
  let exits = 0;
  t.document.exitFullscreen = () => { exits++; return Promise.resolve(); };
  tap(full, 'mouse');
  assert.equal(exits, 1, 'the same button exits full screen');
  t.document.fullscreenElement = null;
  t.docListeners.get('fullscreenchange').forEach(fn => fn());
  labels('Full screen');
});

test('the centre buttons take taps on themselves only; the space between them is the picture', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'styles.css'), 'utf8');
  const rule = (sel) => [...css.matchAll(new RegExp(`\\n${sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`, 'g'))].map(m => m[1]).join('\n');
  assert.match(rule('.player-center'), /pointer-events:\s*none/, 'a tap between Back, Pause and Forward reaches the picture');
  assert.match(rule('.player-center .icon-btn'), /pointer-events:\s*auto/, 'the buttons themselves still take taps');
  // Hidden chrome still takes no taps at all: that rule is more specific than the buttons' own.
  assert.match(css, /\.player-center \*, \.player-note:not\(\.is-steady\) \*\) \{\n  pointer-events:\s*none;/);
});
