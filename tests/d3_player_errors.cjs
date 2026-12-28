// Day 3, player errors (docs/IOS-PLAYBACK.md "Day 3: player errors"): what the web player does when a copy is damaged
// partway through, when the network fails after the first frame, when a file can't be read, and where it resumes.
// The real openPlayer, with a clock the test moves (timers run in order of their due time, intervals included when
// asked), an hls.js whose events the test raises, and a video element whose errors it sets.
// Run: node --test tests/d3_player_errors.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// U2  a decode error after the first frame: the same spot again (#83: a fresh stream, calm words), then a re-encode at the
//     spot, then skip past it (6, 15, 60 s), then "This copy is damaged" (it sat paused with no word); a repair that
//     plays ends the repair.
// U4  network failures never end in a re-encode: the stall watchdog's "nothing arriving" before the first frame is a
//     failed start, and after it a bounded reconnect ending on "Lost the connection" (it reconnected for
//     96 s, re-encoded, and blamed the conversion).
// U5  an unreadable finished file: "Can’t play this file" with Choose another version, no Try again.
// U8  a saved point under 10 s starts at the beginning, with no "Resumed at 0:00".
// U7  Tab stays inside the player; a key pressed with focus on <body> still works the player.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => harness.between(from, to, source);

// The real openPlayer in the shared player harness (tests/player_harness.js; day 4, converted from this file's own
// harness, which it was taken from): a clock the test moves (timers in order of their due time, the stall watchdog's
// interval with `watchdog`), an hls.js whose events the test raises, a video element whose errors it sets.
// `apple`: Safari's own HLS player (no hls.js). `playlist(url)` answers every fetch (/stats too), with `headers` if given.
const player = (options = {}) => harness.player(options);
// Day 6 (U6-8): after an outage the player asks the old session's /stats before a new session, and resumes one that
// still runs. A NAS that is offline doesn't answer it; one restarted for a deploy has lost its sessions (404).
const statsAre = (answer) => (url) => {
  if (!/\/stats/.test(url)) return { ok: true, status: 200 };
  if (answer instanceof Error) throw answer;
  return answer;
};

// ---------- U2: a copy damaged partway through

test('U2. a decode error after the first frame loads the spot again, then re-encodes it, then skips past it, then says the copy is damaged', async () => {
  const t = player({ choose: () => {} });
  await t.open();
  await t.answer();
  await t.plays(1.2);
  await t.decodeError();
  assert.equal(t.requests.length, 2, 'a new load, not a silent pause');
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'first (#83): the same spot again, a fresh stream and decoder');
  assert.equal(t.start(t.requests[1]), 1.2);
  assert.equal(t.note(), 'Loading this part again…', 'one error is no word of damage');
  await t.answer();
  await t.decodeError(); // the same spot fails again
  assert.match(t.requests[2].path, /force=true/, 'then a re-encode, which passes over a broken stretch');
  assert.equal(t.start(t.requests[2]), 1.2);
  assert.equal(t.note(), 'This copy is damaged at 0:01. Re-encoding it to play past the damage…'); // no Download file (day 5, U5-7)
  await t.answer();
  await t.decodeError(); // the re-encode fails too
  assert.equal(t.requests.length, 4);
  assert.equal(t.start(t.requests[3]), 7.2, 'then the smallest skip: 6 s past the spot (#83: it was 15 at once)');
  assert.doesNotMatch(t.requests[3].path, /force=true/, 'a skip goes back to the copied video: quick to start, quick to fail');
  assert.equal(t.note(), 'This copy is damaged at 0:01. Skipping past it…'); // no Download file (day 5, U5-7)
  await t.answer();
  await t.decodeError();
  assert.equal(t.start(t.requests[4]), 16.2, 'then 15 s past it');
  await t.answer();
  await t.decodeError();
  assert.equal(t.start(t.requests[5]), 61.2, 'then 60 s past it');
  await t.answer();
  await t.decodeError();
  assert.equal(t.requests.length, 6, 'five repairs in all');
  assert.deepEqual(t.card(), { title: 'This copy is damaged', text: 'It’s damaged around 0:01 and can’t be played past it.',
    buttons: ['Try again', 'Choose another version', 'Close'] });
  assert.ok(t.clients.every((c) => c.destroyed), 'nothing left loading behind the card');
});

test('U2. hls.js and the element reporting the same failure count once; without a chooser the card has no version button', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(30);
  t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError' }); // hls.js's own first: recoverMediaError
  assert.equal(t.client().recovered, 1);
  t.video().currentTime = 0; // the recovery re-attached the element: it reads 0:00 (sandbox)
  await t.decodeError();
  assert.equal(t.start(t.requests[1]), 30, 'repaired where it stopped, not at 0:00');
  t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError' }); // the old client, after the new load
  await t.answer();
  assert.equal(t.requests.length, 2, 'one repair for one failure');
  for (let i = 0; i < 5; i++) { await t.decodeError(); await t.answer(); }
  assert.deepEqual(t.card()?.buttons, ['Try again', 'Close']);
  assert.equal(t.card().text, 'It’s damaged around 0:30 and can’t be played past it.');
});

test('U2. a repair step that never plays (a re-encode that produces nothing) moves on after 45 s, never waits for ever', async () => {
  // The forced session never gets its first segment: the playlist says "still starting" for good.
  const t = player({ playlist: (url) => (/\/s1\//.test(url) ? { ok: false, status: 503 } : { ok: true, status: 200 }) });
  await t.open();
  await t.answer();
  await t.plays(1);
  await t.decodeError();
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'the same spot again first (#83)');
  await t.advance(11000);
  assert.equal(t.requests.length, 2, 'still giving the fresh load its time (DECODE_FRESH_MS, 12 s)');
  await t.advance(2000);
  assert.equal(t.requests.length, 3, 'the fresh try timed out: the re-encode');
  assert.match(t.requests[2].path, /force=true/);
  await t.advance(46000);
  assert.equal(t.requests.length, 4, 'the re-encode timed out: skip past the spot');
  assert.equal(t.start(t.requests[3]), 16, 'nothing played: past the 6 s step, the 15 s skip as on the base (#83 review)');
  for (let i = 0; i < 2; i++) await t.advance(46000); // the skips never play either
  assert.equal(t.card()?.title, 'This copy is damaged');
  // #83 review: the base's bound (150 s: re-encode + two skips); the fresh try adds 12 s, the 6 s step is left out
  assert.ok(t.elapsed() < 160000, `${t.elapsed()} ms to the card`);
  console.log(`U2 never-plays: ${t.elapsed()} ms to the card`);
});

test('U2. a repair that plays ends the repair; a skip says what it left out; a later damaged spot starts afresh', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(100);
  await t.decodeError(); // the same spot again at 100
  await t.answer();
  await t.decodeError(); // fails again: re-encode at 100
  await t.answer();
  await t.decodeError(); // the re-encode fails as well: skip to 106
  await t.answer();
  assert.equal(t.start(t.requests[3]), 106);
  await t.plays(0); // the skip's session starts at 106 (its own timeline from 0)
  t.video().currentTime = 4;
  t.video().emit('timeupdate');
  assert.equal(t.note(), 'Skipped a damaged part of this copy (1:40–1:46)');
  await t.advance(9000);
  assert.equal(t.note(), '', 'said for a few seconds');
  // Much later, another damaged stretch: a new repair from its first step (the same spot again, copied mode).
  t.video().currentTime = 2000;
  await t.decodeError();
  await t.answer();
  assert.doesNotMatch(t.requests.at(-1).path, /force=true/);
  assert.equal(t.note(), 'Loading this part again…');
  assert.equal(t.start(t.requests.at(-1)), 106 + 2000);
  assert.equal(t.alert(), undefined);
});

test('U2. a converted film (already re-encoded) loads the spot again, then a fresh re-encode, then skips 6 s (#83: it skipped 15 s at once)', async () => {
  const t = player({ info: { mode: 'transcode' } });
  await t.open();
  await t.answer();
  await t.plays(50);
  await t.decodeError();
  assert.equal(t.start(t.requests[1]), 50);
  assert.doesNotMatch(t.requests[1].path, /force=true/);
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  await t.decodeError();
  assert.equal(t.start(t.requests[2]), 50);
  assert.match(t.requests[2].path, /force=true/, 'a fresh conversion, not the cached one');
  await t.answer();
  await t.decodeError();
  assert.equal(t.start(t.requests[3]), 56);
  assert.equal(t.note(), 'This copy is damaged at 0:50. Skipping past it…'); // no Download file (day 5, U5-7)
});

test('U2. guard: before the first frame a media error is still a format problem (recover, then re-encode)', async () => {
  const t = player();
  await t.open();
  await t.answer();
  t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError' });
  t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError' });
  await t.answer();
  assert.match(t.requests.at(-1).path, /force=true/);
  assert.equal(t.note(), 'Re-encoding this file for your browser…');
});

test('U2. after the first frame, hls.js’s non-fatal append errors with no element error are a damaged stretch too', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(30.1); // the sandbox's film damaged a minute in: stopped at 0:30, paused, element error null
  t.video().paused = true;
  for (let i = 0; i < 4; i++) t.client().raise({ fatal: false, type: 'mediaError', details: i % 2 ? 'bufferAppendError' : 'bufferAppendingError' });
  await t.answer();
  assert.equal(t.requests.length, 2, 'one repair, not one per error');
  assert.doesNotMatch(t.requests[1].path, /force=true/, 'the same spot again first (#83)');
  assert.equal(t.start(t.requests[1]), 30.1);
});

test('U2. a stream that ends long before the film is tried once more, then “This copy ends early” (it sat paused at 3:54)', async () => {
  const t = player({ choose: () => {} });
  await t.open();
  await t.answer();
  await t.plays(0);
  t.video().currentTime = 234.9; // the sandbox's damaged film: the re-encode's clock ran on, then the stream ended
  t.video().emit('ended');
  await t.answer();
  assert.equal(t.start(t.requests[1]), 234.9, 'tried again from where it stopped');
  assert.match(t.note(), /^The stream stopped early\. Trying again…/);
  await t.plays(0.4);
  t.video().emit('ended'); // and it ends again at the same point
  await t.flush(); // day 31: the card once /display says the file is no catalog title (no fresh copy to fetch)
  assert.deepEqual(t.card(), { title: 'This copy ends early',
    text: 'It stops at 3:54 of 1:34:17: the rest of this copy can’t be read (it may be damaged or incomplete).',
    buttons: ['Try again', 'Choose another version', 'Close'] });
  // A real end (within the last 2 %) is left alone, and so is an early end the retry played well past.
  const real = player();
  await real.open();
  await real.answer();
  await real.plays(5600);
  real.video().emit('ended');
  assert.equal(real.requests.length, 1);
  const flaky = player();
  await flaky.open();
  await flaky.answer();
  await flaky.plays(600);
  flaky.video().emit('ended');
  await flaky.answer();
  await flaky.plays(40); // the retry (from 600) plays on to 640
  flaky.video().currentTime = 2000;
  flaky.video().emit('ended'); // much later, another early end: tried again, not a card
  await flaky.answer();
  assert.equal(flaky.alert(), undefined);
  assert.equal(flaky.requests.length, 3);
});

test('U2. a retry after an early end that never plays ends on the card after 45 s', async () => {
  const t = player({ playlist: (url) => (/\/s1\//.test(url) ? { ok: false, status: 503 } : { ok: true, status: 200 }) });
  await t.open();
  await t.answer();
  await t.plays(0);
  t.video().currentTime = 100;
  t.video().emit('ended');
  await t.advance(46000);
  assert.equal(t.card()?.title, 'This copy ends early');
});

test('U2. before the first frame, an append that still fails after hls.js’s recovery converts at once (it waited about a minute)', async () => {
  const t = player();
  await t.open();
  await t.answer();
  t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAppendError' });
  assert.equal(t.client().recovered, 1);
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendingError' });
  assert.equal(t.requests.length, 1, 'the appending error alone is not it');
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError' });
  await t.answer();
  assert.match(t.requests.at(-1).path, /force=true/);
});

// ---------- U4: network failures are never a conversion problem

test('U4. segments that never arrive before the first frame end on “Couldn’t start playing”, never a re-encode (watchdog)', async () => {
  const t = player({ watchdog: true });
  await t.open();
  // hls.js keeps retrying the first fragment (its errors are non-fatal for about 30 s); nothing arrives.
  for (let s = 0; s < 240 && !t.alert(); s += 2) {
    const c = t.client();
    if (c && !c.destroyed) c.raise({ fatal: false, type: 'networkError', details: 'fragLoadError', response: { code: 0, text: '' } });
    await t.advance(2000);
  }
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), `re-encoded: ${t.requests.map((r) => r.path).join(' ')}`);
  assert.deepEqual(t.card(), { title: 'Couldn’t start playing',
    text: 'This device couldn’t load the stream from your library. Check your connection (a VPN or a content filter can block it), then try again.',
    buttons: ['Try again', 'Close'] });
  assert.equal(t.requests.length, 3, 'three starts in all');
  assert.ok(t.elapsed() < 80000, `${t.elapsed()} ms`);
});

test('U4. after the first frame: bounded reconnects, then “Lost the connection” with where it stopped', async () => {
  const t = player({ watchdog: true });
  await t.open();
  await t.answer();
  await t.plays(20);
  t.video().currentTime = 20;
  // From here on no fragment arrives: hls.js's retries are non-fatal, then each session's are fatal.
  for (let s = 0; s < 400 && !t.alert(); s += 2) {
    const c = t.client();
    if (c && !c.destroyed) c.raise({ fatal: s % 30 === 28, type: 'networkError', details: 'fragLoadError', response: { code: 0 } });
    await t.advance(2000);
  }
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), 'converting can’t bring the network back');
  assert.deepEqual(t.card(), { title: 'Lost the connection',
    text: 'This device couldn’t reach your library. The film stopped at 0:20. Check your connection, then try again.', buttons: ['Try again', 'Close'] });
  assert.ok(t.requests.length >= 5, `${t.requests.length} sessions: it reconnected first`);
  assert.ok(t.elapsed() >= 45000 && t.elapsed() < 200000, `${t.elapsed()} ms`);
});

test('U4. after the first frame, a NAS that stops answering (/hls fails) and an HTTP error each end on their card', async () => {
  const gone = player({ playlist: statsAre(new TypeError('Failed to fetch')) });
  await gone.open();
  await gone.answer();
  await gone.plays(75);
  gone.client().raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 0 } });
  for (let i = 0; i < 40 && !gone.alert(); i++) {
    for (const r of gone.requests) if (!r.answered) { r.answered = true; r.reject(Object.assign(new Error('offline'), { status: 0 })); }
    await gone.advance(5000, { answer: false });
  }
  assert.equal(gone.card()?.title, 'Lost the connection');
  assert.match(gone.card().text, /stopped at 1:15/);
  const refused = player({ playlist: statsAre({ ok: false, status: 404 }) });
  await refused.open();
  await refused.answer();
  await refused.plays(5);
  for (let i = 0; i < 40 && !refused.alert(); i++) {
    const c = refused.client();
    if (c && !c.raised) { c.raised = true; c.raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 404 } }); }
    await refused.advance(5000);
  }
  assert.deepEqual(refused.card(), { title: 'Your library stopped sending the film',
    text: 'It answered with an error (404) each time this device asked for more. The film stopped at 0:05. Try again, or come back to it later.',
    buttons: ['Try again', 'Close'] });
});

test('U4. a reconnect that plays starts the count afresh; a downloading file keeps trying and says why', async () => {
  const t = player();
  await t.open();
  for (let i = 0; i < 30; i++) {
    await t.advance(16000);
    const c = t.client();
    if (c && !c.raised) { c.raised = true; await t.plays(1); c.raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 0 } }); }
  }
  assert.equal(t.alert(), undefined, 'each reconnect played: never “lost”');
  const dl = player({ info: { downloading: { playable_seconds: 600, fraction: 0.1 } } });
  await dl.open();
  await dl.answer();
  await dl.plays(3);
  for (let i = 0; i < 20; i++) {
    const c = dl.client();
    if (c && !c.raised) { c.raised = true; c.raise({ fatal: true, type: 'networkError', details: 'fragLoadTimeOut' }); }
    await dl.advance(16000);
  }
  assert.equal(dl.alert(), undefined, 'no dead end while the download is still coming');
  assert.match(dl.note(), /^Stuck: your library is taking too long to send the stream \(\d+ tries\)\. Still trying…/);
  assert.ok(!dl.requests.some((r) => /force=true/.test(r.path)));
});

// ---------- U5: an unreadable file

test('U5. a finished file that can’t be read says so, offers another version, and no Try again', async () => {
  const damaged = player({ choose: () => {}, info: { mode: 'unreadable', still_downloading: false, reason: 'This file can’t be read (it may be damaged or in an unsupported format).' } });
  await damaged.open();
  assert.deepEqual(damaged.card(), { title: 'Can’t play this file', text: 'This file can’t be read (it may be damaged or in an unsupported format).',
    buttons: ['Choose another version', 'Close'] });
  const coming = player({ info: { mode: 'unreadable', still_downloading: true, reason: 'This file isn’t playable yet. It may still be downloading.' } });
  await coming.open();
  assert.deepEqual(coming.card(), { title: 'Not ready to play yet', text: 'This file isn’t playable yet. It may still be downloading.', buttons: ['Try again', 'Close'] });
  const unsure = player({ info: { mode: 'unreadable', still_downloading: null, reason: 'x' } });
  await unsure.open();
  assert.deepEqual(unsure.card()?.buttons, ['Try again', 'Close']);
  assert.equal(unsure.card().title, 'Can’t play this file');
});

// ---------- U8: where a start resumes

test('U8. a saved point under 10 s starts at the beginning, with no “Resumed at”; 10 s and more resumes', async () => {
  const peek = player({ position: 3.1 });
  await peek.open();
  assert.equal(peek.start(peek.requests[0]), 0);
  await peek.answer();
  await peek.plays(0);
  assert.ok(!peek.resumed(), `the pill said “${peek.resumed()}”`);
  const longer = player({ position: 30 });
  await longer.open();
  assert.equal(longer.start(longer.requests[0]), 30);
  assert.equal(longer.resumed(), 'Resumed at 0:30');
});

test('U8. the resume pill reads the point only for a real resume', () => {
  const open = between('async function openPlayer(', '\n$("#reindex-library")');
  assert.match(open, /progress\.position >= RESUME_FROM && progress\.duration && progress\.position < progress\.duration \* 0\.95/);
  assert.match(open, /RESUME_FROM = 10\b/);
  assert.match(open, /if \(resume > 0\) \{\s*\/\/ A resumed start says where it picked up/);
});

// ---------- U7: keyboard in the player

test('U7. Tab from the last control goes to the first and Shift+Tab back; a key with focus on <body> works the player', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(10);
  const dialog = t.dialog();
  const [first, middle, last] = [new t.Element('button'), new t.Element('input'), new t.Element('button')];
  dialog.focusables = [first, middle, last];
  last.focus();
  dialog.emit('keydown', { key: 'Tab', shiftKey: false });
  assert.equal(t.document.activeElement, first);
  dialog.emit('keydown', { key: 'Tab', shiftKey: true });
  assert.equal(t.document.activeElement, last);
  middle.focus();
  let moved = false;
  dialog.emit('keydown', { key: 'Tab', shiftKey: false, preventDefault() { moved = true; } });
  assert.equal(moved, false, 'inside the list, Tab is the browser’s');
  // Focus fell to <body>: Space still pauses, and focus goes back into the player.
  const v = t.video();
  assert.equal(v.paused, false);
  for (const fn of t.docListeners.get('keydown') || []) fn({ key: ' ', target: t.document.body, preventDefault() {} });
  assert.equal(v.paused, true, 'the player’s keys work from <body>');
  assert.notEqual(t.document.activeElement, t.document.body);
  for (const fn of t.docListeners.get('keydown') || []) fn({ key: 'Tab', shiftKey: false, target: t.document.body, preventDefault() {} });
  assert.equal(t.document.activeElement, first, 'Tab from <body> goes to the first control');
  // In a browser the icons' <use href> matched "[href]" and made an icon the last stop (sandbox): links only.
  assert.match(between('const tabbable = () =>', 'const trapTab'), /"button, a\[href\], input, select/);
});

test('U7. Seek and Volume show a focus ring on the thumb (styles.css)', () => {
  const css = fs.readFileSync('app/static/styles.css', 'utf8');
  assert.match(css, /\.player-controls input\[type="range"\]:focus-visible::-webkit-slider-thumb \{[^}]*box-shadow:\s*0 0 0 2px #0a0a0c, 0 0 0 4px var\(--accent\)/);
  assert.match(css, /\.player-controls input\[type="range"\]:focus-visible::-moz-range-thumb \{[^}]*var\(--accent\)/);
});

test('U7. the wait’s detail line is announced at its news, not at every percent, speed or second', () => {
  const ctx = vm.createContext({ Date: { now: () => ctx.now }, now: 0 });
  vm.runInContext(between('const PREP_NEWS_MS = ', 'function prepAnnouncer('), ctx);
  const key = (s) => vm.runInContext(`prepNewsKey(${JSON.stringify(s)})`, ctx);
  assert.equal(key('HD · connected to 4 people · 1.2 MB/s · 12% of the opening'), key('HD · connected to 5 people · 800 KB/s · 19% of the opening'));
  assert.notEqual(key('HD · 1.2 MB/s · 24% of the opening'), key('HD · 1.2 MB/s · 25% of the opening'));
  assert.equal(key('HD · 0 found so far · 12 s'), key('HD · 0 found so far · 2 min'));
  assert.notEqual(key('HD · 0 found so far · 12 s'), key('HD · connected to 1 person · 12 s'));
  assert.equal(key('HD · nothing arriving this second · 40% of the opening'), key('HD · 2.0 MB/s · 45% of the opening'));
  // Day 27 review n2: the opening's estimate comes and goes as the speed flips to 0 and back: no news either way.
  assert.equal(key('HD · nothing arriving this second · 40% of the opening'), key('HD · 2.0 MB/s · 45% of the opening, the rest in about 7 s'));
  assert.equal(key('HD · 150 KB/s · 48% of the opening, the rest in about 85 s · 2 copies at once'), key('HD · nothing arriving this second · 49% of the opening · 2 copies at once'));
  assert.notEqual(key('HD · 150 KB/s · 48% of the opening, the rest in about 85 s'), key('HD · 150 KB/s · 50% of the opening, the rest in about 80 s'));
  assert.notEqual(key('HD'), key('Full HD'));
});

// ---------- Review fixes, day 3 (docs/IOS-PLAYBACK.md "Day 3: review fixes")

test('R1. a card from another cause during a repair step: the step’s timer loads nothing behind it', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(10);
  await t.decodeError(); // the repair's first step: a re-encode at 0:10
  assert.equal(t.requests.length, 2);
  t.requests[1].answered = true; // the account's other screens hold its places: the step's start is refused
  t.requests[1].reject(Object.assign(new Error('limit'), { status: 409, message: 'Your account is already playing on 2 other screens.' }));
  await t.flush();
  assert.equal(t.card()?.title, 'Playing on too many screens');
  await t.advance(50000); // past DAMAGE_STEP_MS
  assert.equal(t.requests.length, 2, 'before: the step timer started the next step behind the card');
  assert.equal(t.card()?.title, 'Playing on too many screens');
});

test('R2. one benign append error is no damage; one hls.js resolved itself doesn’t count; two in a load are', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(30);
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError' });
  await t.answer();
  assert.equal(t.requests.length, 1, 'before: one non-fatal error re-encoded the rest of the film');
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError', errorAction: { resolved: true } });
  await t.answer();
  assert.equal(t.requests.length, 1, 'resolved by hls.js itself');
  t.client().raise({ fatal: false, type: 'mediaError', details: 'bufferAppendError' });
  await t.answer();
  assert.equal(t.requests.length, 2, 'the second in the same load: a damaged stretch');
  assert.equal(t.start(t.requests[1]), 30, 'the same spot again first (#83)');
  assert.doesNotMatch(t.requests[1].path, /force=true/);
});

test('R2. after a re-encode repaired the spot, a load more than 60 s past it is back in the copied mode', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(100);
  await t.decodeError(); // the same spot again at 1:40 (#83)
  await t.answer();
  await t.decodeError(); // fails again: re-encode at 1:40
  await t.answer();
  await t.plays(0);
  t.video().currentTime = 4;
  t.video().emit('timeupdate'); // the repair played on: done
  assert.equal(t.alert(), undefined);
  t.video().currentTime = 30;
  t.client().raise({ fatal: false, type: 'networkError', details: 'fragLoadError', response: { code: 410 } }); // a reload at 2:10
  await t.answer();
  assert.equal(t.start(t.requests[3]), 130);
  assert.match(t.requests[3].path, /force=true/, 'within a minute of the spot: still the re-encode');
  await t.answer(); // its session (asked for after the first answer's pass)
  await t.plays(31); // 2:41, more than 60 s past 1:40
  t.client().raise({ fatal: false, type: 'networkError', details: 'fragLoadError', response: { code: 410 } });
  await t.answer();
  assert.equal(t.start(t.requests[4]), 161);
  assert.doesNotMatch(t.requests[4].path, /force=true/, 'before: the healthy rest of the film held a conversion slot');
});

test('R3. pausing during a repair waits for the viewer: no skip past good parts, and the next step stays paused', async () => {
  const t = player();
  await t.open();
  await t.answer();
  await t.plays(100);
  await t.decodeError(); // the same spot again at 1:40 (#83)
  await t.answer();
  await t.plays(0); // the fresh load plays…
  const v = t.video();
  v.paused = true;
  v.emit('pause'); // …and the viewer pauses it within its first 3 s
  await t.advance(100000);
  assert.equal(t.requests.length, 2, 'before: the step timer skipped to 1:55 while paused');
  // A step failing while paused (an append error as it buffers): the next step loads, paused.
  await t.decodeError();
  await t.answer();
  assert.equal(t.start(t.requests[2]), 100, 'the next step: a re-encode of the same spot, never a skip past it');
  assert.match(t.requests[2].path, /force=true/);
  assert.equal(t.video().paused, true, 'held where the viewer left it');
  await t.advance(100000);
  assert.equal(t.requests.length, 3, 'still waiting for the viewer');
  // The viewer presses play: the step has its time again, then the repair moves on as before.
  t.video().paused = false;
  t.video().emit('play');
  await t.advance(46000);
  assert.equal(t.requests.length, 4);
  assert.equal(t.alert(), undefined);
});

test('R4. a slow first fragment with no network error keeps the old rule (two more tries, then convert)', async () => {
  const t = player({ watchdog: true });
  await t.open();
  for (let s = 0; s < 120 && !t.requests.some((r) => /force=true/.test(r.path)); s += 2) await t.advance(2000);
  assert.equal(t.alert(), undefined, `before: “${t.card()?.title}”`);
  assert.ok(t.requests.some((r) => /force=true/.test(r.path)), t.requests.map((r) => r.path).join(' '));
});

test('R5. Safari: a decode error from a dead session is a reconnect; a stopped one starts again; a running one is damage', async () => {
  const run = async (stats) => {
    const t = player({ apple: true, playlist: (url) => (url.endsWith('/stats') ? stats() : { ok: true, status: 200 }) });
    await t.open();
    await t.answer();
    await t.plays(50);
    await t.decodeError();
    await t.advance(2000);
    return t;
  };
  const restarted = await run(() => ({ ok: false, status: 404 })); // the app restarted (a deploy) or the reaper
  assert.ok(restarted.fetched.some((u) => u === '/api/media/hls/s0/stats'));
  assert.equal(restarted.requests.length, 2);
  assert.doesNotMatch(restarted.requests[1].path, /force=true/, 'before: a re-encode for a session that had ended');
  assert.equal(restarted.start(restarted.requests[1]), 50);
  const offline = await run(() => { throw new TypeError('Load failed'); }); // no answer at all
  assert.doesNotMatch(offline.requests[1].path, /force=true/);
  const stopped = await run(() => ({ ok: false, status: 404, headers: { 'x-clearstream-stopped': 'share' } }));
  assert.equal(stopped.requests.length, 2);
  assert.doesNotMatch(stopped.requests[1].path, /force=true/);
  assert.doesNotMatch(stopped.note(), /damaged/);
  const damaged = await run(() => ({ ok: true, status: 200 })); // still running: the copy may be damaged here
  assert.doesNotMatch(damaged.requests[1].path, /force=true/, 'the same spot again first (#83)');
  assert.equal(damaged.note(), 'Loading this part again…');
  await damaged.answer();
  await damaged.decodeError(); // the same spot fails again: the repair's re-encode
  await damaged.advance(2000);
  assert.match(damaged.requests[2].path, /force=true/);
  assert.match(damaged.note(), /^This copy is damaged at 0:50/);
});

test('R5. a deploy’s restart of 90 s after the first frame reconnects and plays on, never a re-encode or a card', async () => {
  const t = player({ playlist: statsAre({ ok: false, status: 404 }) });
  await t.open();
  await t.answer();
  await t.plays(75);
  t.client().raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 502 } });
  // The proxy in front of the app (tailscale serve) answers 502 with no JSON while the app restarts.
  while (t.elapsed() < 90000) {
    for (const r of t.requests) if (!r.answered) { r.answered = true; r.reject(Object.assign(new Error('Bad Gateway'), { status: 502, body: null })); }
    await t.advance(1000, { answer: false });
  }
  assert.equal(t.alert(), undefined, `before: “${t.card()?.title}” after ${t.elapsed()} ms`);
  await t.advance(16000); // the app is back: the next start is answered
  assert.equal(t.alert(), undefined);
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), 'a restart is no format problem');
  assert.ok(t.requests.at(-1).answered && t.start(t.requests.at(-1)) === 75);
});

test('R6. a network blip before the first frame keeps trying for 45 s before “Couldn’t start playing”', async () => {
  const t = player();
  await t.open();
  const offline = async (ms) => {
    const end = t.elapsed() + ms;
    while (t.elapsed() < end && !t.alert()) {
      for (const r of t.requests) if (!r.answered) { r.answered = true; r.reject(Object.assign(new Error('offline'), { status: 0 })); }
      await t.advance(500, { answer: false });
    }
  };
  await offline(20000);
  assert.equal(t.alert(), undefined, 'before: three quick failures (a few seconds) ended the start');
  assert.ok(t.requests.length >= 3);
  await offline(60000);
  assert.equal(t.card()?.title, 'Couldn’t start playing');
  assert.ok(t.elapsed() >= 45000 && t.elapsed() < 70000, `${t.elapsed()} ms`);
  // A blip of 10 s, then the NAS answers: it plays.
  const blip = player();
  await blip.open();
  for (let i = 0; i < 20; i++) {
    for (const r of blip.requests) if (!r.answered) { r.answered = true; r.reject(Object.assign(new Error('offline'), { status: 0 })); }
    await blip.advance(500, { answer: false });
  }
  await blip.advance(16000);
  assert.equal(blip.alert(), undefined);
  assert.ok(blip.requests.at(-1).answered);
});

test('R7. the wait’s live region is in the page, empty, before its first words; two copies’ speeds flipping are no news', () => {
  const made = [];
  const ctx = vm.createContext({ Date: { now: () => ctx.now }, now: 0, h: (tag, attrs) => { const n = { tag, attrs, textContent: '' }; made.push(n); return n; } });
  vm.runInContext(between('const PREP_NEWS_MS = ', '// The wait in words'), ctx);
  const tell = vm.runInContext('prepAnnouncer()', ctx);
  assert.equal(tell.region.attrs.role, 'status');
  assert.equal(tell.region.textContent, '', 'empty until there is news');
  tell('HD · 1.2 MB/s · 12% of the opening');
  assert.equal(tell.region.textContent, 'HD · 1.2 MB/s · 12% of the opening');
  // pressPlay puts the region into the wait's body with the detail line (and the trouble words, shown only when the wait goes wrong), not later (when the words are already there).
  assert.match(between('const tell = prepAnnouncer(', 'preloadPlayerEngine();'), /caption, trouble, slow, meter, fold, tell\.region, space, other\]/);
  const key = (s) => vm.runInContext(`prepNewsKey(${JSON.stringify(s)})`, ctx);
  // Day 27 (F4, review n3): the line no longer says "copy 1 is slow, 150 KB/s" / "was slow; 800 KB/s now" (its replace
  // went with those words). Two copies racing read "2 copies at once", whatever their speeds.
  assert.equal(key('HD · 150 KB/s · 30% of the opening, the rest in about 2 min · 2 copies at once'),
    key('HD · 800 KB/s · 31% of the opening, the rest in about 20 s · 2 copies at once'));
  assert.notEqual(key('HD · 150 KB/s · 30% of the opening · 2 copies at once'), key('HD · 150 KB/s · 30% of the opening · copy 2 of 3'));
});

test('a pending first playlist retries the same event session without a reconnect', async () => {
  let asks = 0;
  const t = player({ playlist: () => ++asks === 1 ? { ok: false, status: 503 } : { ok: true, status: 200 } });
  await t.open();
  await t.answer();
  await t.advance(1100);
  assert.equal(t.requests.length, 1);
  assert.equal(asks, 2);
  assert.equal(t.clients.length, 1);
  assert.ok(!t.alert());
});
