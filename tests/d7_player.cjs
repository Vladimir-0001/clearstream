// Day 7, player team (docs/IOS-PLAYBACK.md "Day 7: player"). The real openPlayer in the shared harness
// (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d7_player.cjs
// B1  a tap on the control bar's empty space (its gradient, the gaps between its buttons) puts the controls away; it
//     never plays, pauses or seeks; an open menu closes first; a mouse click there and the first tap on hidden
//     controls change nothing; the buttons and menus inside keep working
// H1  the heading never shows the file name before the real title: empty until /display names it; the file name only
//     when /display fails
// N1  the encoder-stopped note offers no "Download file"
// D1  diagnostics (the server's fields, app/routers/media.py PlaybackDiagnostic): `left_reload` for the device's reload;
//     `pip` requested/entered/left/refused; damage `trigger: "sound"`
// S1  Apple's own player on native VOD hears the conversion's sound note from /stats `audio`
// R1  a repair step that fails while the page is hidden loads that step again (the device's); not for a 422, nor when
//     visible
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 554.8; // 9:14, as in tests/d6_hidden_damage.cjs
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' });
const byClass = (t, name) => t.elements.find((e) => new RegExp(`(^|\\s)${name}(\\s|$)`).test(e.attrs?.class ?? ''));
// Every report the player sends (POST /diagnostic).
function reporting(t) {
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  t.events = (name) => t.reports.filter((r) => r.event === name);
  return t;
}

// ---------- B1: the control bar's empty space

const tapContext = { STEADY_CARDS: '.player-upnext, .player-resumed', onSteadyCard: (target) => !!target?.closest?.('.player-upnext, .player-resumed') };

// A playing film whose stage keeps real classes (as tests/d6_tap.cjs), and a tap that a browser delivers: pointerdown
// (stage capture, the dialog), then click (stage capture, the target and its ancestors up to the bar, stage bubble).
async function bar({ shown = true } = {}) {
  const t = harness.player({ context: tapContext });
  const capture = new WeakSet();
  const add = t.Element.prototype.addEventListener;
  t.Element.prototype.addEventListener = function (name, fn, options) {
    if (options === true || options?.capture) capture.add(fn);
    return add.call(this, name, fn, options);
  };
  await t.open(); await t.answer(); await t.plays(30);
  const stage = t.elements.find((e) => /^player-stage\b/.test(e.attrs?.class ?? '') && e.listeners.has('pointerdown'));
  const classes = new Set(shown ? ['is-active'] : []);
  stage.classList = { add: (c) => classes.add(c), remove: (c) => classes.delete(c), toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)), contains: (c) => classes.has(c) };
  stage.matches = (sel) => sel.split(',').some((part) => {
    const [want, not = ''] = part.split(':not(');
    return [...want.matchAll(/\.([\w-]+)/g)].every((m) => classes.has(m[1])) && ![...not.matchAll(/\.([\w-]+)/g)].some((m) => classes.has(m[1]));
  });
  const controls = byClass(t, 'player-controls'), buttons = byClass(t, 'player-buttons'), scrub = byClass(t, 'player-scrub');
  const spacer = byClass(t, 'player-sound');
  const speed = t.elements.find((e) => /^Playback speed/.test(e.attrs?.['aria-label'] ?? '') && e.tag === 'button');
  const speedMenu = t.elements.find((e) => e.attrs?.role === 'menu' && e.attrs?.['aria-label'] === 'Playback speed');
  // What the capture-phase swallow asks of a target inside the bar (the first tap on hidden controls).
  for (const node of [controls, buttons, scrub, spacer, speed]) node.closest = (sel) => (/player-controls/.test(sel) ? controls : null);
  // The bar's boxes are inside the controls; the controls' own targets inside are given with their path.
  const inBar = (target) => (target === controls ? [controls] : [target, ...(target === spacer ? [buttons] : target.attrs?.role === 'menuitemradio' ? [speedMenu] : []), controls]);
  t.$('#player-dialog');
  const tap = (target, down = 'touch', click = down) => {
    const event = (name, pointerType) => ({ type: name, pointerType, target, detail: 1, prevented: false, stopped: false,
      preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } });
    const deliver = (name, e, path) => {
      const at = (node) => [...(node.listeners.get(name) || [])];
      for (const fn of at(stage).filter((f) => capture.has(f))) fn(e);
      for (const node of path) if (!e.stopped) for (const fn of at(node)) fn(e);
      if (!e.stopped) for (const fn of at(stage).filter((f) => !capture.has(f))) fn(e);
      if (!e.stopped) for (const fn of at(t.dialog())) fn(e);
    };
    if (down) deliver('pointerdown', event('pointerdown', down), []);
    const c = event('click', click);
    deliver('click', c, inBar(target));
    return c;
  };
  return { t, classes, video: t.video(), controls, buttons, scrub, spacer, speed, speedMenu, tap };
}
const putAway = (b, label) => {
  assert.equal(b.classes.has('is-active'), false, `${label}: the controls are put away`);
  assert.equal(b.classes.has('is-dismissed'), true, `${label}: and stay away while paused too`);
};
const nothingElse = (b, label, at = 30) => {
  assert.equal(b.video.paused, false, `${label}: the film keeps playing`);
  assert.equal(b.video.currentTime, at, `${label}: no seek`);
  assert.equal(b.t.requests.length, 1, `${label}: no new load`);
};

test('B1. iPhone: a tap on the bar\'s gradient above the scrub bar puts the controls away, and nothing else', async () => {
  const b = await bar();
  b.tap(b.controls, 'touch', 'mouse'); // WebKit bug 282988: the click says "mouse", the pointerdown "touch"
  putAway(b, 'gradient');
  nothingElse(b, 'gradient');
});

test('B1. a tap between the bar\'s buttons, on its spacer, or beside the scrub bar: the same (Android, pen too)', async () => {
  for (const [where, kind] of [['buttons', 'touch'], ['spacer', 'touch'], ['scrub', 'touch'], ['buttons', 'pen']]) {
    const b = await bar();
    b.tap(b[where], kind, kind === 'touch' && where !== 'buttons' ? 'mouse' : kind);
    putAway(b, `${where} (${kind})`);
    nothingElse(b, `${where} (${kind})`);
  }
});

test('B1. with a menu open, a tap on the bar\'s empty space closes the menu only', async () => {
  const b = await bar();
  b.tap(b.speed, 'touch', 'mouse');
  assert.equal(b.speedMenu.hidden, false, 'the Speed button opens its menu (a button inside the bar keeps its click)');
  assert.equal(b.classes.has('is-active'), true);
  b.tap(b.buttons, 'touch', 'mouse');
  assert.equal(b.speedMenu.hidden, true, 'the menu closes');
  assert.equal(b.classes.has('is-active'), true, 'the controls stay');
  nothingElse(b, 'menu');
  b.tap(b.buttons, 'touch', 'mouse');
  putAway(b, 'next tap');
});

test('B1. a choice in a menu inside the bar still works, and keeps the controls', async () => {
  const b = await bar();
  b.tap(b.speed, 'touch', 'mouse');
  const choice = b.speedMenu.shown.find((k) => b.t.text(k) === '1.5x');
  b.tap(choice, 'touch', 'mouse');
  assert.equal(b.video.playbackRate, 1.5, 'the menu item picked');
  assert.equal(b.speedMenu.hidden, true);
  assert.equal(b.classes.has('is-active'), true, 'the controls stay');
});

test('B1. a mouse click on the bar\'s empty space, and the first tap on hidden controls, change nothing (guards)', async () => {
  const b = await bar();
  b.tap(b.buttons, 'mouse');
  assert.equal(b.classes.has('is-active'), true, 'a mouse click there does nothing (the pointer would bring them back)');
  nothingElse(b, 'mouse');
  const hidden = await bar({ shown: false });
  const c = hidden.tap(hidden.buttons, 'touch', 'mouse');
  assert.equal(c.stopped, true, 'the first tap only wakes them (round-2 audit #4)');
  assert.equal(hidden.classes.has('is-active'), true, 'woken');
  nothingElse(hidden, 'first tap');
});

// ---------- H1: the heading

function heading({ display, known = null } = {}) {
  const item = { id: 1, title: 'Some.Release.2019.1080p.WEB-DL', kind: 'video', mtime: 1 };
  // A Media Session, as Chrome and Safari have (the lock screen's "Now playing").
  const session = { metadata: null, setActionHandler() {}, setPositionState() {} };
  const t = harness.player({ item, context: { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } });
  t.ctx.window.MediaMetadata = class { constructor(data) { Object.assign(this, data); } };
  t.session = session;
  const api = t.ctx.api;
  let answer, fail;
  t.ctx.api = (url, opts) => (url.endsWith('/display') ? new Promise((resolve, reject) => { answer = resolve; fail = reject; }) : api(url, opts));
  t.display = async (named) => { if (named instanceof Error) fail(named); else answer(named); await t.flush(); };
  t.title = () => t.$('#player-title').textContent;
  t.sub = () => t.$('#player-sub').textContent;
  t.known = known;
  return t;
}

test('H1. an unknown file: no file name in the heading while /display is on its way; then the real title', async () => {
  const t = heading();
  await t.open();
  assert.equal(t.title(), '', `no file name first (it said "${t.title()}")`);
  await t.answer();
  await t.plays(0);
  assert.equal(t.title(), '', 'still nothing made up while the film starts');
  assert.equal(t.session.metadata?.title, undefined, `nor on the lock screen (it said "${t.session.metadata?.title}")`);
  await t.display({ title: 'Some Release', subtitle: '2019' });
  assert.equal(t.title(), 'Some Release');
  assert.equal(t.sub(), '2019');
  assert.equal(t.session.metadata?.title, 'Some Release');
});

test('H1. /display fails: the cleaned file name, as before; a known title shows from the start (guard)', async () => {
  const t = heading();
  await t.open();
  await t.display(new Error('offline'));
  assert.equal(t.title(), 'Some.Release', 'the fallback');
  const k = heading();
  await k.open({ known: { title: 'Known Title', subtitle: '2019' } });
  assert.equal(k.title(), 'Known Title', 'the caller\'s title at once');
  await k.display(new Error('offline'));
  assert.equal(k.title(), 'Known Title', 'kept when /display fails');
});

// ---------- N1: the encoder-stopped note

const ENDED = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-ended' ? 'encoder' : null) };

test('N1. "Your library stopped preparing the film…" offers no "Download file" (the player is already starting it again)', async () => {
  const t = harness.player({ watchdog: true, position: 40, context: { responses: new Map(), HEALTH_URL: '/api/health' } });
  await t.open();
  await t.answer();
  await t.plays(10);
  t.video().buffered = { length: 1, start: () => 0, end: () => 10.2 };
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true, response: { code: 404 }, networkDetails: ENDED });
  await t.flush();
  assert.match(t.note(), /^Your library stopped preparing the film at 0:50\. Starting it again…$/);
  const links = (t.$('#player-note').shown ?? []).filter((n) => n.tag === 'a');
  assert.deepEqual(links, [], 'no download link beside it');
});

// ---------- D1: diagnostics

// An iPhone (tests/d6_hidden_damage.cjs): Apple's HLS, greedy hls.js on ManagedMediaSource, a remuxed film.
function iphone(options = {}) {
  const feed = { name: 'clearstream-frag:1', stored: 666, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: SPOT, session: vodSession, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    ...options, context: { greedyWanted: () => true, greedyFeed: () => feed, ...options.context } });
  t.ctx.window.ManagedMediaSource = class {};
  t.ctx.window.addEventListener = () => {};
  return reporting(t);
}
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };

test('D1. left_reload: the device\'s reload while hidden, and the one just after coming back, are said in the log', async () => {
  const t = iphone();
  await t.open(); await t.answer(); await t.plays(SPOT);
  await hide(t);
  await t.decodeError();
  assert.equal(t.requests.length, 2, 'one load (day 6)');
  const [hidden] = t.events('left_reload');
  assert.ok(hidden, 'reported');
  assert.equal(hidden.trigger, 'hidden');
  assert.equal(hidden.reason, 'decode paused', 'what failed; an iPhone: the load waits paused');
  assert.equal(hidden.waited_ms, null);
  assert.equal(hidden.position, SPOT);
  assert.equal(hidden.code, 3);
  assert.equal(hidden.error, 'PIPELINE_ERROR_DECODE');
  assert.equal(hidden.engine, 'mms');
  await t.answer();
  await t.advance(60000);
  await show(t);
  await t.plays(SPOT);
  await t.advance(1000);
  await t.decodeError(); // 1 s back: the load made out of sight proves nothing (day 6)
  const back = t.events('left_reload')[1];
  assert.equal(back?.trigger, 'back');
  assert.equal(back.reason, 'decode reattach', 'it plays; day 12, player 3: hls.js re-attaches on the same session');
  assert.equal(back.waited_ms, 1000, 'since the page came back');
  assert.deepEqual(t.events('damaged'), []);
});

// WebKit's presentation modes (tests/d6_pip.cjs). `allow`: whether it really opens (false: refused without a word).
function webkitPip(t, { allow = true } = {}) {
  Object.assign(t.Element.prototype, {
    webkitSupportsPresentationMode(mode) { return !!this.hasPlayer && (mode === 'picture-in-picture' || mode === 'inline'); },
    webkitSetPresentationMode(mode) {
      if (!allow) return;
      this.webkitPresentationMode = mode;
      this.emit('webkitpresentationmodechanged');
    },
  });
}
const pipButton = (t) => t.elements.find((e) => e.attrs?.['aria-label'] === 'Mini player'); // day 29: named as shown
const metadata = (t) => { const v = t.video(); v.hasPlayer = true; v.readyState = 1; v.emit('loadedmetadata'); };
const pips = (t) => t.events('pip').map((r) => [r.pip, r.trigger || '', r.error || ''].join(' ').trim());

test('D1. pip on WebKit: requested, entered, left; and a refusal without a word is "refused: no change"', async () => {
  const t = iphone();
  webkitPip(t);
  await t.open(); await t.answer(); metadata(t); await t.plays(SPOT);
  pipButton(t).emit('click');
  await t.flush();
  pipButton(t).emit('click'); // back inline
  await t.flush();
  await t.advance(5000);
  assert.deepEqual(pips(t), ['requested button', 'entered', 'left'], 'no refusal once it opened');
  const r = iphone();
  webkitPip(r, { allow: false });
  await r.open(); await r.answer(); metadata(r); await r.plays(SPOT);
  pipButton(r).emit('click');
  await r.advance(3000);
  assert.deepEqual(pips(r), ['requested button', 'refused button no change']);
});

test('D1. pip on the standard API: a rejected request is "refused" with the error\'s name; full screen is no PiP', async () => {
  const t = reporting(harness.player());
  t.document.pictureInPictureEnabled = true;
  t.Element.prototype.requestPictureInPicture = () => Promise.reject(Object.assign(new Error('no gesture'), { name: 'NotAllowedError' }));
  await t.open(); await t.answer(); await t.plays(30);
  pipButton(t).emit('click');
  await t.flush();
  assert.deepEqual(pips(t), ['requested button', 'refused button NotAllowedError: no gesture']);
  t.video().webkitPresentationMode = 'fullscreen';
  t.video().emit('webkitpresentationmodechanged');
  await t.flush();
  assert.equal(t.events('pip').length, 2, 'a change to full screen says nothing');
});

const AUDIO_ERROR = 'PIPELINE_ERROR_DECODE: Failed to send audio packet for decoding: timestamp=58860000 duration=23219';

test('D1. damaged sound skipped past: the report says trigger "sound"; the picture\'s still says "decode" (guard)', async () => {
  for (const [message, trigger] of [[AUDIO_ERROR, 'sound'], ['PIPELINE_ERROR_DECODE: video decode error', 'decode']]) {
    const t = reporting(harness.player({ info: { mode: 'transcode' }, position: 50, context: { responses: new Map(), HEALTH_URL: '/api/health' } }));
    await t.open(); await t.answer(); await t.plays(8.86);
    const fail = async () => {
      const v = t.video();
      v.error = { code: 3, message };
      v.paused = true;
      v.emit('error');
      await t.flush();
    };
    await fail();
    assert.equal(t.start(t.requests[1]), 58.86, 'the same spot again first (#83)');
    for (const [i, force] of [[2, true], [3, false]]) { // then a fresh re-encode, then the 6 s skip
      await t.answer();
      await t.plays(0);
      await fail();
      assert.equal(/force=true/.test(t.requests[i].path), force);
    }
    assert.equal(t.start(t.requests[3]), 64.86, 'the smallest skip: 6 s');
    await t.answer();
    await t.plays(0);
    const v = t.video();
    v.currentTime = 5;
    v.emit('timeupdate');
    await t.flush();
    const [report] = t.events('damaged');
    assert.equal(report?.reason, 'skipped');
    assert.equal(report.trigger, trigger, message);
  }
});

// ---------- S1: Apple's own player hears the sound note from /stats

test('S1. Apple\'s native VOD: /stats `audio: "silent"` shows the unreadable-sound note, once a viewing', async () => {
  let audio = 'silent';
  const t = harness.player({ apple: true, position: 600, session: vodSession,
    intervals: (fn) => fn.toString().includes('stoppedAsked'),
    playlist: (url) => (url.endsWith('/stats') || url.includes('/stats?')
      ? { ok: true, status: 200, json: async () => ({ timeline: 'vod', audio }) } : { ok: true, status: 200 }) });
  await t.open(); await t.answer();
  assert.equal(t.clients.length, 0, 'Apple\'s own player (no hls.js)');
  await t.plays(600);
  assert.equal(t.note(), '');
  await t.advance(11000);
  assert.ok(t.fetched.some((u) => /\/stats/.test(u)), 'the 10 s ask');
  assert.equal(t.note(), 'This copy’s sound couldn’t be read');
  await t.advance(10500);
  assert.equal(t.note(), '', 'for 10 s');
  await t.advance(30000);
  assert.equal(t.note(), '', 'once a viewing');
  audio = 'other';
  await t.advance(11000);
  assert.equal(t.note(), 'This soundtrack couldn’t be read. Playing another one', 'another stage is said once too');
});

test('S1. /stats with no `audio` (a copy, or older servers) says nothing (guard)', async () => {
  const t = harness.player({ apple: true, position: 600, session: vodSession,
    intervals: (fn) => fn.toString().includes('stoppedAsked'),
    playlist: (url) => (/\/stats/.test(url) ? { ok: true, status: 200, json: async () => ({ timeline: 'vod', audio: null }) } : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(600);
  await t.advance(31000);
  assert.equal(t.note(), '');
});

// ---------- R1: a repair step that fails while the page is hidden

test('R1. a repair\'s re-encode fails while hidden: the same step loads again, paused; no skip, no report', async () => {
  const t = iphone();
  await t.open(); await t.answer(); await t.plays(SPOT);
  await t.decodeError(); // visible, no recent leave: the same spot again (#83)
  assert.doesNotMatch(t.requests[1].path, /force=true/);
  await t.answer();
  await t.decodeError(); // again at the spot: the repair's re-encode (day 4)
  assert.match(t.requests[2].path, /force=true/);
  await t.answer();
  await hide(t);
  await t.decodeError(); // the step's own load fails out of sight
  assert.equal(t.requests.length, 4);
  assert.match(t.requests[3].path, /force=true/, 'the same step: the re-encode');
  assert.equal(t.start(t.requests[3]), SPOT, 'from the step\'s own start, not 6 s on');
  assert.equal(t.note(), 'Loading this part again…');
  assert.equal(t.events('left_reload')[0]?.reason, 'step decode paused');
  assert.equal(t.events('left_reload')[0].trigger, 'hidden');
  await t.answer();
  assert.equal(t.video().paused, true, 'an iPhone: it waits paused');
  await t.advance(120000);
  assert.equal(t.requests.length, 4, 'the step timer waits while hidden and while it waits paused');
  await show(t);
  // Day 47, #231 (docs/IOS-PLAYBACK.md "Day 47: back, it plays on"): it was playing as the page went, so the step's
  // load plays on once the page is back (before: paused, the viewer's to play).
  assert.equal(t.video().paused, false, '#231: playing as it went, it plays on');
  await t.plays(SPOT);
  t.video().currentTime = SPOT + 5; // the re-encode plays past the spot: repaired
  t.video().emit('timeupdate');
  await t.flush();
  await t.advance(60000);
  assert.equal(t.requests.length, 4, 'back and played past the spot: no next step');
  assert.deepEqual(t.events('damaged'), [], 'repaired with no report');
  assert.equal(t.card(), undefined);
});

test('R1. guards: a step failing while visible moves on; a 422 for the step\'s conversion while hidden moves on', async () => {
  const v = iphone();
  await v.open(); await v.answer(); await v.plays(SPOT);
  await v.decodeError(); // the same spot again (#83)
  await v.answer();
  await v.decodeError(); // the re-encode
  await v.answer();
  await v.decodeError(); // visible, no turn: that step failing (day 4)
  assert.equal(v.requests.length, 4);
  assert.match(v.note(), /Skipping past it…$/);
  // The server refused the step's conversion (422): the NAS's answer, not the device's.
  const refused = iphone({ session: (r, i) => (i === 3 ? Object.assign(new Error('Couldn’t convert'), { status: 422 }) : vodSession(r, i)) });
  await refused.open(); await refused.answer(); await refused.plays(SPOT);
  await refused.decodeError(); // the same spot again, requests[1]
  await refused.answer();
  await refused.decodeError(); // the re-encode, asked as requests[2]
  await refused.answer();
  await hide(refused);
  await refused.decodeError(); // hidden: the device's, the same step again (requests[3], refused with 422)
  assert.equal(refused.requests.length, 4);
  await refused.answer();
  assert.equal(refused.requests.length, 5, 'the 422 moves to the next step at once');
  assert.match(refused.note(), /Skipping past it…$/);
});
