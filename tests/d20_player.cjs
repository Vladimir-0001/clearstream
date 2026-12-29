'use strict';
// Day 20, player (docs/IOS-PLAYBACK.md "Day 20: player"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock: a film still downloading, played by hls.js on event HLS, to the end
// of what has downloaded. `world()` plays the element as a browser would: its clock runs while it plays and has data,
// the session lists 2 s parts as the download reaches them (LEVEL_LOADED), and the buffer holds what is listed.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d20_player.cjs
// E1  U20-1: the iPhone app (WebKit ends its element at the MediaSource's end) at the edge of a download slower than
//     the film: it waits there with true words and an estimate, plays on by itself once enough is in, never goes
//     back, and every saved point is the frame (the hand-off) (before: paused for good under the Play icon)
// E2  U20-2: a seek past what has downloaded on a stalled download says why it landed short, waits at the edge with
//     "it hasn't reached further yet" and no "Reconnecting…" or new session, and plays on once the download moves
// E3  U20-3: Firefox at a slow download's edge: one wait until a stretch is in, not a stop every part
// E4  the viewer's Pause during the wait ends it paused; a finished film never holds (the family's path unchanged)
// E5  Apple's own player (the real iPhone app) stopped at the download's limit: the wait's words, no "Reconnecting…"
//     or new session at 15 s, and the words go when it plays on by itself
// Review fixes: E4 also checks the stage's classes (no spinner once paused); E6 Apple's own player when the NAS stops
// answering at the limit reconnects (a page only hidden doesn't); E7 55-60 s reads "about 1 min"
// #309 (a real iPhone press: "Still downloading · you can watch up to 0:17" as the picture came read as a 17-second
// preview): the limit line shows only when the limit matters. E8 the download running ahead of the film from its
// first seconds: no line; E9 the film far behind a slower download: no line until it is within 30 s; E10 near a
// download that outruns the film: no line (a seek past it still says why: E2)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const APPLE = { vendor: 'Apple Computer, Inc.', userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 clearstream-app' };
const LEVEL = 'hlsLevelLoaded';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const WAIT = /^Waiting for (?:the download|more of the film to download)/;
const RECONNECT = /Reconnecting/;
const STILL = 'Waiting for the download · it hasn\'t reached further yet';
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
// The harness has two player stages (the loading one, then the player's own): the player's is the `is-active` one.
const stageClasses = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };

// A 4:30 film downloading (the kit's seeded film), resumed at `position`, `edge` s of it downloaded. `rate`: film
// seconds the download adds each second. `webkit`: the element ends itself when it plays to the end of its buffer, as
// the kit's WebKit iPhone app did (hls.js there: Linux WebKit has no native HLS; Apple's own player is E5).
async function world({ position = 100, edge = 134, rate = 0.6, webkit = false, native = false, downloading = true } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, downloading: downloading ? { fraction: edge / 270, playable_seconds: edge } : null },
    context: native ? { navigator: APPLE } : {} });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  t.saves = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push(opts.json?.position);
    return api(url, opts);
  };
  await t.open(); await t.answer();
  const w = { t, edge, rate, stops: 0, plays: [], notes: [], stalled: false, ran: 0, playedFrom: null };
  w.v = () => t.video();
  w.offset = () => t.start(t.requests.at(-1));
  // The session lists what is downloaded, in whole 2 s parts, from its start; hls.js buffers all of it.
  w.listed = () => Math.max(0, Math.floor((Math.min(w.edge, 270) - w.offset()) / 2) * 2);
  w.list = async () => {
    const v = w.v(), to = downloading ? w.listed() : 270 - w.offset();
    if (to !== w.shown || v.buffered.length === 0) {
      w.shown = to;
      t.client()?.fire(LEVEL, { details: { live: downloading, edge: to } }); // Apple's own player: no hls.js
      v.buffered = range(0, to);
      if (v.paused && to > v.currentTime + 0.5) v.emit('canplay');
    }
  };
  await w.list();
  const v = w.v();
  v.readyState = 4;
  await t.plays(0);
  // `ms` of the world: the download grows, the element plays what it has (or waits, or WebKit ends it there).
  w.run = async (ms, step = 250) => {
    for (let i = 0; i < ms / step; i++) {
      const el = w.v();
      if (downloading) {
        w.edge += (w.rate * step) / 1000;
        t.info.downloading = { fraction: Math.min(1, w.edge / 270), playable_seconds: Math.min(270, w.edge) };
      }
      await w.list();
      if (!el.paused) {
        const end = el.buffered.length ? el.buffered.end(0) : 0;
        if (el.currentTime + step / 1000 <= end) {
          if (w.stalled) { w.stalled = false; el.emit('playing'); }
          w.playedFrom ??= w.ran;
          el.currentTime += step / 1000;
          el.emit('timeupdate');
        } else if (!w.stalled) {
          w.stalled = true;
          w.stops += 1;
          if (w.playedFrom !== null) w.plays.push(w.ran - w.playedFrom);
          w.playedFrom = null;
          el.currentTime = end;
          if (webkit) { el.paused = true; el.emit('pause'); el.emit('ended'); } else el.emit('waiting');
        }
      } else if (w.playedFrom !== null) {
        w.stops += 1;
        w.plays.push(w.ran - w.playedFrom);
        w.playedFrom = null;
      }
      await t.advance(step);
      w.ran += step;
      const note = t.note();
      if (w.notes.at(-1) !== note) w.notes.push(note);
    }
  };
  w.at = () => w.offset() + w.v().currentTime;
  return w;
}

// ---------- E1: U20-1, the iPhone app at the edge of a slow download

test('E1. the iPhone app at the edge of a download slower than the film waits there with true words, plays on by itself once enough is in, never goes back, and saves the frame (before: paused for good, the Play icon)', async () => {
  const w = await world({ webkit: true, position: 100, edge: 114, rate: 0.6 });
  const { t } = w;
  let lowest = Infinity, back = 0, last = w.at();
  const watch = async (ms) => {
    for (let i = 0; i < ms / 250; i++) {
      await w.run(250);
      const at = w.at();
      if (at < last - 0.3) back += 1;
      last = at;
      lowest = Math.min(lowest, at);
    }
  };
  await watch(45000); // the film meets the edge at about 1:55 (14 s ahead, closing at 0.4 s/s)
  assert.ok(w.notes.some((n) => WAIT.test(n)), `it said it waits for the download (${JSON.stringify(w.notes)})`);
  assert.ok(w.notes.some((n) => /^Waiting for the download · playing on in about \d+ s$/.test(n)),
    `with an estimate, the download's rate known (${JSON.stringify(w.notes)})`);
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), 'never "Reconnecting…"');
  await watch(45000);
  assert.equal(w.v().paused, false, 'it plays on by itself');
  assert.ok(w.at() > 125, `well past the edge it stopped at (${w.at()})`);
  assert.equal(back, 0, 'never a jump back');
  assert.ok(!WAIT.test(t.note()), `the wait's words go once it plays (${t.note()})`);
  assert.equal(t.requests.length, 1, 'the same session all along: no reload');
  // The hand-off: every point saved is where the picture is, never ahead of it or back from it.
  const saved = t.saves.filter((s) => Number.isFinite(s));
  assert.ok(saved.length > 0);
  for (let i = 1; i < saved.length; i++) assert.ok(saved[i] >= saved[i - 1] - 0.3, `saves go forward (${saved})`);
  assert.ok(saved.at(-1) <= w.at() + 0.3, 'never a save ahead of the frame');
});

// ---------- E2: U20-2, a seek past what has downloaded, the download stalled

test('E2. a seek past what has downloaded on a stalled download: says why it landed short, waits at the edge with "it hasn\'t reached further yet", no "Reconnecting…" or new session, and plays on once the download moves', async () => {
  const w = await world({ position: 20, edge: 134, rate: 0 });
  const { t } = w;
  await w.run(20000); // two refreshes at 0 s/s: the rate is known
  await seekTo(t, 200);
  await t.answer();
  assert.equal(t.requests.length, 2);
  assert.ok(Math.abs(t.start(t.requests[1]) - 124) < 0.01, 'it lands 10 s before the limit, as before');
  await w.list();
  w.v().readyState = 4;
  await t.plays(0);
  assert.equal(t.note(), 'Not downloaded that far yet · you can watch up to 2:14', 'the limit line says why');
  await w.run(60000);
  // Review fix 1: the rate is how fast the downloaded start grows, not the torrent's speed (one slow piece holds the
  // start still while MB/s arrive behind it), so the words say only what it knows (before: "nothing is arriving").
  assert.ok(w.notes.includes(STILL), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => /nothing is arriving/.test(n)), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), `never "Reconnecting…" (${JSON.stringify(w.notes)})`);
  assert.equal(t.requests.length, 2, 'no new session while it waits');
  assert.equal(t.card(), undefined);
  assert.ok(Math.abs(w.at() - 134) < 1, `it waits at the edge (${w.at()})`);
  w.rate = 1.5; // the download moves again
  await w.run(20000);
  assert.equal(w.v().paused, false, 'it plays on by itself');
  assert.ok(w.at() > 136, `past the old edge (${w.at()})`);
  assert.equal(t.requests.length, 2, 'from the same session');
});

// ---------- E3: U20-3, Firefox stop-start at a slow download's edge

test('E3. Firefox at the edge of a download at 0.6x the film: one wait until a stretch is in, then a long run, not a stop at every part', async () => {
  const w = await world({ position: 100, edge: 114, rate: 0.6 });
  await w.run(150000);
  assert.ok(w.stops <= 3, `few stops in 2.5 min (${w.stops}, runs ${w.plays.map((ms) => ms / 1000)})`);
  const runs = w.plays.slice(1); // the first run is from the resume point to the edge
  assert.ok(runs.length >= 1 && runs.every((ms) => ms >= 20000), `each run after a wait is 20 s or more (${w.plays.map((ms) => ms / 1000)})`);
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)));
});

// ---------- E4: the viewer's Pause during the wait; a finished film

test('E4. Pause during the wait ends it paused (Play then waits again); a finished film never holds', async () => {
  const w = await world({ position: 100, edge: 114, rate: 0.6 });
  const { t } = w;
  await w.run(45000);
  assert.ok(WAIT.test(t.note()), t.note());
  assert.equal(t.labelOf(playButton(t)), 'Pause', 'the wait shows as playing');
  assert.ok(stageClasses(t).includes('is-loading'), `the wait shows the spinner (${stageClasses(t)})`);
  playButton(t).emit('click');
  await w.run(1000);
  assert.equal(w.v().paused, true);
  assert.equal(t.labelOf(playButton(t)), 'Play');
  // Review fix (day 17 rule): the stage's state classes, not only the button: no spinner left over a paused film.
  assert.ok(!stageClasses(t).includes('is-loading'), `no spinner once paused (${stageClasses(t)})`);
  assert.ok(stageClasses(t).includes('is-paused'), `the stage shows paused (${stageClasses(t)})`);
  assert.ok(!WAIT.test(t.note()), `the wait's words go (${t.note()})`);
  await w.run(30000);
  assert.equal(w.v().paused, true, 'paused stays paused');
  const done = await world({ position: 100, downloading: false });
  await done.run(30000);
  assert.equal(done.stops, 0);
  assert.ok(!done.notes.some((n) => WAIT.test(n)));
});

// ---------- E5: Apple's own player at the download's limit

test('E5. Apple\'s own player stopped at the download\'s limit says it waits for the download, starts no new session at 15 s (before: "Reconnecting…" and a reload), and the words go when it plays on by itself', async () => {
  const w = await world({ native: true, position: 100, edge: 114, rate: 0.6 });
  const { t } = w;
  assert.equal(t.client(), undefined, 'Apple\'s own player, no hls.js');
  await w.run(60000);
  assert.ok(w.stops >= 1, 'it stopped at the limit');
  assert.ok(w.notes.includes('Waiting for more of the film to download…'), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), `never "Reconnecting…" (${JSON.stringify(w.notes)})`);
  assert.equal(t.requests.length, 1, 'no new session');
  w.rate = 3;
  await w.run(10000);
  assert.ok(!WAIT.test(t.note()), `the words go once it plays (${t.note()})`);
  assert.equal(w.v().paused, false);
});

// ---------- Review fixes: E6 Apple's own player when the NAS is lost at the limit, E7 the estimate's rounding

test('E6. Apple\'s own player waiting at the download\'s limit when the NAS stops answering: the wait\'s words go and the 15 s rule reconnects (before: "Waiting for more of the film to download…" for good, no reconnect)', async () => {
  const w = await world({ native: true, position: 100, edge: 114, rate: 0.6 });
  const { t } = w;
  await w.run(40000);
  w.rate = 0; // the download stalls with the NAS still answering: it waits, with no reconnect (as E5)
  await w.run(30000);
  assert.ok(WAIT.test(t.note()), `it waits at the limit (${t.note()})`);
  assert.equal(t.requests.length, 1);
  // Hidden, the page asks no playback-info (by design), so a minute without an answer is no lost NAS.
  t.document.hidden = true;
  await w.run(60000);
  t.document.hidden = false;
  await w.run(5000);
  assert.equal(t.requests.length, 1, 'no reconnect for a page that was only hidden');
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
  // The phone loses the NAS: no playback-info answer, so `playable_seconds` stops where it was.
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => (/\/playback-info/.test(url) ? Promise.reject(new Error('Failed to fetch')) : api(url, opts));
  await w.run(60000);
  assert.ok(w.notes.some((n) => RECONNECT.test(n)) || t.requests.length > 1, `it reconnects (${JSON.stringify(w.notes)}, ${t.requests.length} asks)`);
  assert.ok(!WAIT.test(t.note()), `no longer claims it waits for the download (${t.note()})`);
});

test('E7. the estimate rounds the same way everywhere: 55-60 s is "about 1 min", never "about 60 s"', async () => {
  const w = await world({ position: 100, edge: 114, rate: 0.3 }); // its first estimate is 55-60 s
  await w.run(60000);
  assert.ok(w.notes.some((n) => /^Waiting for the download · playing on in about/.test(n)), JSON.stringify(w.notes));
  assert.ok(!w.notes.some((n) => /about 60 s/.test(n)), JSON.stringify(w.notes));
  assert.ok(w.notes.includes('Waiting for the download · playing on in about 1 min'), JSON.stringify(w.notes));
});

// ---------- #309: the limit line only when the limit matters

const LIMIT = /you can watch up to/;

test('E8. (#309) the download running ahead of the film from its first seconds (0:17 in as the picture comes, 1.5x): no "you can watch up to" at any moment (before: from the first frame, read as a preview)', async () => {
  const w = await world({ position: 0, edge: 17, rate: 1.5 });
  assert.doesNotMatch(w.t.note() || '', LIMIT, 'not as the picture comes');
  await w.run(60000);
  assert.ok(!w.notes.some((n) => LIMIT.test(n || '')), JSON.stringify(w.notes));
  assert.equal(w.v().paused, false, 'it plays on');
});

test('E9. (#309) the film far behind a download slower than it: no line while far; once within 30 s, "Still downloading · you can watch up to …"', async () => {
  const w = await world({ position: 20, edge: 134, rate: 0.6 }); // 114 s ahead, closing at 0.4 s/s
  await w.run(60000);
  assert.ok(!w.notes.some((n) => LIMIT.test(n || '')), `far: no line (${JSON.stringify(w.notes)})`);
  const near = await world({ position: 100, edge: 134, rate: 0.6 }); // 34 s ahead: within 30 s after ~10 s
  await near.run(20000); // the download's rate is known after two refreshes
  assert.match(near.t.note() || '', /^Still downloading · you can watch up to \d+:\d\d$/, JSON.stringify(near.notes));
});

test('E10. (#309) near the limit of a download that outruns the film: no line (it never gets there); a seek past it still says why', async () => {
  const w = await world({ position: 100, edge: 115, rate: 1.3 }); // 15 s ahead, growing
  await w.run(40000);
  assert.ok(!w.notes.some((n) => LIMIT.test(n || '')), JSON.stringify(w.notes));
  await seekTo(w.t, 260);
  await w.t.answer();
  await w.list();
  w.v().readyState = 4;
  await w.t.plays(0);
  assert.match(w.t.note() || '', /^Not downloaded that far yet · you can watch up to /, 'the seek past says why');
});
