'use strict';
// Day 27 P0, Get & play opened paused (docs/PLAY-NOW.md "Day 27: Get & play starts playing").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d27_autoplay.cjs
// The owner: "should start playing immediately when ready for first picture; currently it begins in a paused state".
// Their iPhone (Safari, Apple's own HLS) showed the first picture 3.2 s after the ask and played 5.8 s later, at their
// tap. Safari lets a <video> start with sound only in the seconds after a press, or once it played inside one; Get &
// play's player came 9.7 s and 32.4 s after the press. The browser's rule is modelled here as WebKit applies it
// (probe in docs/PLAY-NOW.md): an unmuted play() outside a press is refused with NotAllowedError, unless that element
// played inside a press before. These run app.js's real openPlayer and primeVideo (tests/player_harness.js):
// U1 the element Play's press primed is the one the player plays, so a copy ready 30 s later starts with sound;
// U2 a start the browser still refuses is said in the NAS's log (autoplay_refused) and the big Play takes focus;
// U3 an AbortError (a pause before the start played) is not a refusal: nothing is reported.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const notAllowed = () => Object.assign(new Error('The request is not allowed by the user agent or the platform in the current context.'), { name: 'NotAllowedError' });

// The browser's press rule on this harness's elements. `press(fn)` runs fn inside a press; `refuse` refuses every
// play(), primed or not (a browser stricter than Safari).
function pressRule(t, { refuse = false } = {}) {
  const proto = t.Element.prototype, real = proto.play;
  let pressing = false;
  const primed = new WeakSet(), refused = [];
  proto.play = function play() {
    if (pressing && !refuse) primed.add(this);
    else if (refuse || (!primed.has(this) && !this.muted)) {
      refused.push(this);
      return Promise.reject(notAllowed());
    }
    return real.call(this);
  };
  const press = (fn) => { pressing = true; try { fn(); } finally { pressing = false; } };
  return { press, refused, primed };
}

// Play's press as pressPlay starts it: primeVideo(), when app.js has it (before the fix it doesn't, and nothing is
// primed: the test then fails on the player's paused start, the owner's bug).
function loadPrime(t) {
  try {
    vm.runInContext(harness.between('function primeVideo()', 'async function pressPlay('), t.ctx);
  } catch (e) {
    if (!/app\.js has function primeVideo/.test(e.message)) throw e;
  }
  return () => t.ctx.primeVideo?.();
}

function reports(t) {
  const posted = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (url.endsWith('/diagnostic')) posted.push(opts.json);
    return api(url, opts);
  };
  return posted;
}

const bigPlay = (t) => t.elements.find((e) => e.attrs?.class === 'icon-btn player-big' && e.attrs?.['aria-label'] === 'Play');

test('U1: the press primes the video the player plays, so a copy ready 30 s later starts with sound', async () => {
  const t = harness.player();
  const rule = pressRule(t), prime = loadPrime(t), posted = reports(t);
  rule.press(prime); // the Get & play press
  await t.advance(30000); // the copy's opening arrives (pressPlay's wait), long after the press
  await t.open();
  await t.answer();
  await t.flush();
  const v = t.video();
  assert.ok(v, 'the player has its video');
  assert.equal(v.paused, false, 'playing, not paused at the first picture');
  assert.deepEqual(rule.refused, [], 'no play() refused');
  assert.equal(v.muted ?? false, false, 'with sound');
  assert.ok(rule.primed.has(v), 'the player plays the element the press primed');
  assert.equal(t.ctx.state.video, null, 'taken: the next press primes its own');
  assert.deepEqual(posted.filter((r) => r.event === 'autoplay_refused'), []);
});

test('U2: a start the browser refuses is said in the NAS\'s log, and the big Play takes focus (one tap plays)', async () => {
  const t = harness.player();
  const rule = pressRule(t, { refuse: true }), prime = loadPrime(t), posted = reports(t);
  rule.press(prime);
  await t.open();
  await t.answer();
  await t.flush();
  const v = t.video();
  assert.equal(v.paused, true, 'refused: it waits paused on its first picture');
  const said = posted.filter((r) => r.event === 'autoplay_refused');
  assert.equal(said.length, 1, 'one report');
  assert.match(said[0].error, /^NotAllowedError: /, 'with the refusal\'s name and message');
  assert.equal(t.document.activeElement, bigPlay(t), 'the big Play has focus');
  // The one tap: Play plays (a press, which this stricter browser still refuses: it stays paused, and nothing more is
  // said: one report a start).
  rule.press(() => bigPlay(t).emit('click'));
  await t.flush();
  assert.equal(posted.filter((r) => r.event === 'autoplay_refused').length, 1, 'the viewer\'s own Play is not reported');
});

test('U2b: on Safari\'s rule, the one tap on the big Play plays', async () => {
  const t = harness.player();
  const rule = pressRule(t); // nothing primed: an old press, or a start reached without Play's press
  await t.open();
  await t.answer();
  await t.flush();
  assert.equal(t.video().paused, true, 'refused');
  rule.press(() => bigPlay(t).emit('click'));
  await t.flush();
  assert.equal(t.video().paused, false, 'the tap played it');
});

test('U3: a start interrupted by a pause (AbortError) is no refusal: nothing is reported, focus stays', async () => {
  const t = harness.player();
  const proto = t.Element.prototype;
  proto.play = function play() { return Promise.reject(Object.assign(new Error('interrupted by pause()'), { name: 'AbortError' })); };
  const posted = reports(t);
  await t.open();
  await t.answer();
  await t.flush();
  assert.deepEqual(posted.filter((r) => r.event === 'autoplay_refused'), []);
  assert.notEqual(t.document.activeElement, bigPlay(t));
});

test('U4: a press primes one video only, and a primed one is kept until a player takes it', () => {
  const t = harness.player();
  const rule = pressRule(t), prime = loadPrime(t);
  rule.press(prime);
  const first = t.ctx.state.video;
  assert.ok(first && rule.primed.has(first), 'primed inside the press');
  assert.equal(first.paused, true, 'and paused again: nothing plays until the player has a film');
  rule.press(prime); // a second press (the rights question's answer, another title's Play) while it waits
  assert.equal(t.ctx.state.video, first, 'the same one: still primed');
});
