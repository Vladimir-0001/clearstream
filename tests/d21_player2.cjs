'use strict';
// Day 21, player 2 (docs/IOS-PLAYBACK.md "Day 21: player 2"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock, in the world of tests/d21_player.cjs: a 4:30 film still downloading,
// played by hls.js on event HLS, the NAS's playback-info a new answer at each 10 s refresh.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d21_player2.cjs
// P1  U21-1: Spanish subtitles up to the download's edge. Past what the NAS could read (its NOTE clearstream-edge)
//     the picture says nothing (before: "Loading Spanish subtitles…" while the film played on), the line before the
//     edge shows, no subtitle asks while it waits at the edge (before: one every 1.5 s), and asks again as it plays on
// P2  U21-2: the iPhone app (WebKit) right after its first frame, with 1:42 downloaded ahead and the NAS still
//     converting the new session's first parts: no "Waiting for more of the film to download…" and no 20 s hold
//     (before: held 2.6-3.55 s under those words); at the real edge it still holds with its words
// P3  U21-3: held at the edge, a seek past it stays where the film is, says why ("Not downloaded that far yet"), and
//     plays on by itself as the download grows (before: landed 8 s back at 3:25, held there for good, no why)
// P4  closing the player clears the Media Session (lock screen, Windows' media overlay), as the close path calls
//     destroy() after clearing the page's player token; a newer player's session is left alone
// P5  the family's path: a finished film never holds, a seek forward inside it lands where asked, the subtitles at the
//     playhead say "Loading…" until they come, and the saved points go forward (the hand-off)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const WAIT = /^Waiting for (?:the download|more of the film to download)/;
const RECONNECT = /Reconnecting/;
const LOADING = 'Loading Spanish subtitles…';
const WHY = /^Not downloaded that far yet · you can watch up to /;
const stageClasses = (t) => t.classesOf(t.elements.filter((e) => t.classesOf(e).includes('player-stage')).find((e) => t.classesOf(e).includes('is-active')));
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const subsText = (t) => t.elements.find((e) => /player-subs/.test(e.attrs?.class ?? ''))?.textContent ?? '';
const vttClock = (s) => new Date(s * 1000).toISOString().slice(11, 23);
// The harness's re-ask timer for subtitles runs here (the player's own cadence is what P1 checks).
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];

// `position`, `edge`, `rate`, `motion`: as tests/d21_player.cjs. `encode`: film seconds the NAS converts per second
// from the session's start (the listing then ends at what is converted, not only what has downloaded), listed at
// hls.js's reloads every 2 s. `webkit`: the element ends itself at the end of its buffer. `subs`: a Spanish track, the
// NAS's answers built as app/subtitles.py's for a download (`subEdge`: how far its read reaches; `subMs`: how long
// each answer takes). `finished`: not downloading at all.
async function world({ position = 100, edge = 134, rate = 0.6, motion = {}, encode = Infinity, webkit = false,
  subs = false, subMs = 1200, downloading = true, session = null } = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position, limit: 7200, ignore: IGNORE,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    // Day 28: a Spanish account (app/language.py), so its Spanish subtitles come on under the English soundtrack.
    info: { mode: 'remux', duration: 270, audio: [{ codec: 'aac', channels: 2, language: 'eng' }], language: 'es',
      downloading: downloading ? { fraction: edge / 270, playable_seconds: edge, ...motion } : null },
    context: session ? { navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test', mediaSession: session } } : {} });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  t.ctx.window.MediaMetadata = class { constructor(data) { Object.assign(this, data); } };
  t.ctx.requestAnimationFrame = (fn) => t.ctx.setTimeout(fn, 100); // the cue layer follows the film
  t.ctx.cancelAnimationFrame = (id) => t.ctx.clearTimeout(id);
  t.saves = [];
  const w = { t, edge, rate, motion, stops: 0, notes: [], stalled: false, finished: !downloading, subAsks: [], shownSubs: [],
    pendingSubs: [], ran: 0, encoded: 0, nextReload: 0 };
  w.server = () => (!w.finished ? { fraction: Math.min(1, w.edge / 270), playable_seconds: Math.min(270, w.edge), ...w.motion } : null);
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push(opts.json?.position);
    if (subs && url === '/api/media/1/subtitles') return Promise.resolve([{ id: 'e1', language: 'es', forced: false, default: false, label: 'Spanish', auto: 'other' }]);
    if (opened && url.endsWith('/playback-info')) return Promise.resolve({ ...t.info, downloading: w.server() });
    return api(url, opts);
  };
  // The NAS's subtitle answers: a line every 10 s at x0.5 naming its time, from 8 s before the playhead to the end of
  // what its read reaches (the download's edge; app/subtitles.py's cut window and its NOTE clearstream-edge).
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => {
    if (!/\.vtt\?at=/.test(url)) return fetch(url, opts);
    const at = Number(/at=([\d.]+)/.exec(url)[1]);
    w.subAsks.push({ at, when: w.ran, held: w.v()?.paused });
    const reach = w.finished ? 270 : Math.min(270, w.edge), from = Math.max(0, at - 8);
    const cues = [];
    for (let s = Math.floor(from / 10) * 10 + 0.5; s < reach; s += 10) if (s >= from) cues.push(s);
    const body = ['WEBVTT', 'NOTE clearstream-partial', `NOTE clearstream-covers ${at.toFixed(3)} ${reach.toFixed(3)}`,
      ...(reach < 270 ? [`NOTE clearstream-edge ${reach.toFixed(3)}`] : []),
      ...cues.map((s) => `${vttClock(s)} --> ${vttClock(s + 4)}\n[${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}] Línea`)]
      .join('\n\n') + '\n\n';
    return new Promise((resolve) => w.pendingSubs.push({ due: w.ran + subMs, resolve: () => resolve({ ok: true, status: 200, text: async () => body }) }));
  };
  await t.open(); await t.answer();
  opened = true;
  w.v = () => t.video();
  w.offset = () => t.start(t.requests.at(-1));
  // What the session lists: whole 2 s parts of what has downloaded and (with `encode`) what is converted so far.
  w.listed = () => {
    const downloaded = Math.min(w.edge, 270) - w.offset();
    return Math.max(0, Math.floor(Math.min(downloaded, Number.isFinite(encode) ? w.encoded : Infinity) / 2) * 2);
  };
  w.list = async (reload = true) => {
    const v = w.v(), to = !w.finished ? w.listed() : 270 - w.offset();
    if (!reload && v.buffered.length) return;
    if (to !== w.shown || v.buffered.length === 0) {
      w.shown = to;
      t.client()?.fire(LEVEL, { details: { live: !w.finished, edge: to } });
      v.buffered = range(0, to);
      if (v.paused && to > v.currentTime + 0.5) v.emit('canplay');
    } else t.client()?.fire(LEVEL, { details: { live: !w.finished, edge: to } }); // the reload, unchanged
  };
  w.encoded = Number.isFinite(encode) ? 2 : 0; // the first part is converted when the session answers
  await w.list();
  w.v().readyState = 4;
  await t.plays(0);
  w.run = async (ms, step = 250) => {
    for (let i = 0; i < ms / step; i++) {
      const el = w.v();
      if (!w.finished) w.edge += (w.rate * step) / 1000;
      if (Number.isFinite(encode)) w.encoded += (encode * step) / 1000;
      // hls.js reloads a live listing every 2 s (Infinity `encode`: the d21 world's, at every step).
      const reload = !Number.isFinite(encode) || w.ran >= w.nextReload;
      if (reload && Number.isFinite(encode)) w.nextReload = w.ran + 2000;
      await w.list(reload);
      if (!el.paused) {
        const end = el.buffered.length ? el.buffered.end(0) : 0;
        if (el.currentTime + step / 1000 <= end) {
          if (w.stalled) { w.stalled = false; el.emit('playing'); }
          el.currentTime += step / 1000;
          el.emit('timeupdate');
        } else if (!w.stalled) {
          w.stalled = true;
          w.stops += 1;
          el.currentTime = end;
          if (webkit) { el.paused = true; el.emit('pause'); el.emit('ended'); } else el.emit('waiting');
        }
      }
      for (const due of w.pendingSubs.filter((p) => p.due <= w.ran)) { w.pendingSubs.splice(w.pendingSubs.indexOf(due), 1); due.resolve(); }
      await t.advance(step);
      w.ran += step;
      const note = t.note();
      if (w.notes.at(-1) !== note) w.notes.push(note);
      const shown = subsText(t);
      if (w.shownSubs.at(-1)?.text !== shown) w.shownSubs.push({ text: shown, at: w.at(), playing: !el.paused, ms: w.ran });
    }
  };
  w.at = () => w.offset() + w.v().currentTime;
  return w;
}

// ---------- P1: U21-1, subtitles up to the download's edge

test('P1. Spanish subtitles up to a download\'s edge: the last line before it shows, nothing is said past it (before: "Loading Spanish subtitles…" while the film played), no asks while it waits there (before: every 1.5 s), and it asks again as it plays on', async () => {
  // Each answer takes 3 s: a fresh read at the edge ends 1 s after its last byte (3.4 s measured with ffmpeg's resync).
  const w = await world({ subs: true, subMs: 3000, position: 190, edge: 215, rate: 0, motion: { speed: 0, arriving: false } });
  const { t } = w;
  await w.run(40000); // plays 3:10 → the edge (3:35) and waits there
  assert.ok(stageClasses(t).includes('is-loading'), 'held at the edge with the spinner');
  assert.ok(w.shownSubs.some((s) => s.text === '[3:30] Línea'), `the line before the edge shows: ${JSON.stringify(w.shownSubs.map((s) => s.text))}`);
  assert.ok(!w.shownSubs.some((s) => s.text === LOADING && s.at > 200), `no "Loading…" near the edge: ${JSON.stringify(w.shownSubs)}`);
  const heldFrom = w.ran, asked = w.subAsks.length;
  await w.run(30000); // 30 s more at the edge, nothing arriving
  assert.ok(w.subAsks.length - asked <= 1, `no subtitle asks while it waits at the edge (${w.subAsks.length - asked} in 30 s)`);
  assert.ok(!w.shownSubs.some((s) => s.text === LOADING && s.ms > heldFrom), JSON.stringify(w.shownSubs));
  // The download moves: the film plays on past the old edge before the next answer is in (3 s): nothing is said
  // there, and the new lines come.
  w.rate = 2;
  w.motion = { speed: 900000, arriving: true };
  const moved = w.ran;
  await w.run(45000);
  assert.ok(w.at() > 225, `it played on (${w.at()})`);
  assert.ok(!w.shownSubs.some((s) => s.text === LOADING && s.ms > moved), `nothing claimed past the old edge: ${JSON.stringify(w.shownSubs.filter((s) => s.ms > moved))}`);
  assert.ok(w.subAsks.some((a) => a.at > 214 && a.when > moved), 'it asked again as it played on');
  assert.ok(w.shownSubs.some((s) => s.text === '[3:40] Línea' || s.text === '[3:50] Línea'), `a line past the old edge shows: ${JSON.stringify(w.shownSubs.map((s) => s.text))}`);
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
});

// ---------- P2: U21-2, the iPhone app right after its first frame

test('P2. the iPhone app right after its first frame, 1:42 downloaded ahead, the NAS converting the new session\'s first parts: no "Waiting for more of the film to download…" and no 20 s hold (before: held 2.6-3.55 s under those words)', async () => {
  const w = await world({ webkit: true, position: 111, edge: 213, rate: 0, encode: 1.2, motion: { speed: 0, arriving: false } });
  const { t } = w;
  let paused = 0;
  for (let i = 0; i < 40; i++) { await w.run(250); if (w.v().paused) paused += 250; }
  assert.ok(!w.notes.some((n) => WAIT.test(n)), `no download words with 1:42 downloaded ahead: ${JSON.stringify(w.notes)}`);
  assert.ok(paused < 1000, `no hold for 20 s ahead: paused ${paused} ms in its first 10 s`);
  assert.ok(!stageClasses(t).includes('is-loading'), `no spinner (${stageClasses(t)})`);
  await w.run(20000);
  assert.ok(w.at() > 128, `it plays on as the NAS converts (${w.at().toFixed(1)}); paused ${paused} ms in the first 10 s`);
  assert.ok(!w.notes.some((n) => WAIT.test(n)), JSON.stringify(w.notes));
  assert.equal(t.requests.length, 1, 'one session');
  // At the download's real edge (the listing stands at what has downloaded) it still holds, with its words.
  const edge = await world({ webkit: true, position: 190, edge: 205, rate: 0, motion: { speed: 0, arriving: false } });
  await edge.run(30000);
  assert.ok(edge.notes.some((n) => WAIT.test(n)), `the real edge still holds with its words: ${JSON.stringify(edge.notes)}`);
  assert.ok(stageClasses(edge.t).includes('is-loading'), `the hold's spinner (${stageClasses(edge.t)})`);
  assert.ok(edge.at() < 205 && edge.at() > 200, `held at the edge (${edge.at()})`);
});

// ---------- P3: U21-3, a seek past the edge while held

test('P3. held at the edge, a seek past it stays where the film is, says why, and plays on by itself as the download grows (before: landed 8 s back, held there for good, no why)', async () => {
  const w = await world({ position: 190, edge: 213.5, rate: 0, motion: { speed: 0, arriving: false } });
  const { t } = w;
  await w.run(30000);
  const held = w.at();
  assert.ok(held > 209 && held < 213.5, `held at the edge (${held})`);
  assert.ok(WAIT.test(t.note()), t.note());
  await seekTo(t, 400);
  assert.match(t.note(), WHY, 'the limit line says why at once, over the hold\'s words');
  // Day 21 review fix 1: the bar goes back to where the film is at once (it showed the dragged-to spot for ~6 s).
  assert.ok(Math.abs(+bar(t).value - held) < 1, `the bar shows where the film is (${bar(t).value} vs ${held})`);
  const notes = [];
  for (let i = 0; i < 24; i++) { await w.run(250); notes.push(t.note()); }
  assert.ok(Math.abs(w.at() - held) < 0.3, `it stays where it was (${held} → ${w.at()}), not 8 s back`);
  assert.ok(notes.slice(0, 20).every((n) => WHY.test(n)), `the why stays its 6 s: ${JSON.stringify([...new Set(notes)])}`);
  for (let i = 0; i < 12; i++) { await w.run(250); notes.push(t.note()); }
  assert.ok(WAIT.test(t.note()), `then the hold's words again: ${t.note()}`);
  // Straight from the why to the wait's words: no "Still downloading" between (0.39 s in the sandbox, run c5).
  const said = notes.filter((n, i) => n !== notes[i - 1]);
  assert.ok(said.length === 2 && WHY.test(said[0]) && WAIT.test(said[1]), JSON.stringify(said));
  assert.ok(stageClasses(t).includes('is-loading'), 'still the wait\'s spinner');
  assert.equal(t.requests.length, 1, 'no new session');
  w.rate = 1.5;
  w.motion = { speed: 900000, arriving: true };
  await w.run(40000);
  assert.ok(w.at() > held + 15, `it plays on by itself from there (${w.at()})`);
  assert.ok(!w.notes.some((n) => RECONNECT.test(n)), JSON.stringify(w.notes));
  // A seek past the limit from well before it still lands where there is something to watch (day 20).
  const far = await world({ position: 100, edge: 180, rate: 0 });
  await seekTo(far.t, 400);
  await far.run(1000);
  assert.ok(far.at() > 165 && far.at() < 172, `from 1:40, lands 10 s short of the limit (${far.at()})`);
  assert.match(far.t.note(), WHY);
});

// ---------- P4: closing clears the Media Session

test('P4. closing the player clears the Media Session (the close path clears the player token first); a newer player\'s is left alone', async () => {
  const session = { metadata: null, playbackState: 'none', handlers: new Map(), setActionHandler(a, fn) { this.handlers.set(a, fn); }, setPositionState() {} };
  const w = await world({ downloading: false, position: 30, session });
  const { t } = w;
  t.$('#player-title').textContent = 'The Godfather';
  t.ctx.state.player.syncMetadata();
  await w.run(2000);
  assert.equal(session.metadata?.title, 'The Godfather', 'the lock screen names the film while it plays');
  assert.ok([...session.handlers.values()].some(Boolean), 'with its buttons');
  // app.js's player-dialog close listener: the token first, then destroy().
  t.ctx.state.playerToken = null;
  t.ctx.state.player.destroy();
  assert.equal(session.metadata, null, 'no film named once closed (before: Windows\' overlay kept the closed film)');
  assert.equal(session.playbackState, 'none');
  assert.ok([...session.handlers.values()].every((fn) => fn === null), 'and no buttons');
  // A newer player took the page's session (openPlayer sets its token): the old player's destroy leaves it alone.
  const other = { metadata: null, playbackState: 'none', handlers: new Map(), setActionHandler(a, fn) { this.handlers.set(a, fn); }, setPositionState() {} };
  const b = await world({ downloading: false, position: 30, session: other });
  b.t.$('#player-title').textContent = 'Kilnfire';
  b.t.ctx.state.player.syncMetadata();
  const old = b.t.ctx.state.player;
  b.t.ctx.state.playerToken = {};
  other.metadata = { title: 'The newer film' };
  old.destroy();
  assert.deepEqual(other.metadata, { title: 'The newer film' }, 'the newer player\'s lock screen stays');
});

// ---------- P5: the family's path

test('P5. the family\'s path: a finished film never holds, a seek forward lands where asked, subtitles at the playhead say "Loading…" until they come, saved points go forward (the hand-off)', async () => {
  const w = await world({ downloading: false, subs: true, position: 100, subMs: 1500 });
  const { t } = w;
  await w.run(20000);
  assert.equal(w.stops, 0);
  assert.ok(!w.notes.some((n) => WAIT.test(n) || WHY.test(n)), JSON.stringify(w.notes));
  assert.ok(w.shownSubs.some((s) => s.text === LOADING), `the pick says it loads (${JSON.stringify(w.shownSubs.map((s) => s.text))})`);
  assert.ok(w.shownSubs.some((s) => /^\[1:(?:5|4)\d\] Línea$/.test(s.text)), JSON.stringify(w.shownSubs.map((s) => s.text)));
  const before = w.at();
  await seekTo(t, 200);
  await w.run(4000);
  assert.ok(w.at() > 199, `a seek forward inside a finished film lands where asked (${before} → ${w.at()})`);
  const saved = t.saves.filter((s) => Number.isFinite(s));
  assert.ok(saved.length > 1, 'the point is saved for the next screen');
  assert.ok(saved.at(-1) <= w.at() + 0.3, 'never ahead of the frame');
  const played = saved.filter((s) => s < 199);
  for (let i = 1; i < played.length; i++) assert.ok(played[i] >= played[i - 1] - 0.3, `saves go forward (${played})`);
});
