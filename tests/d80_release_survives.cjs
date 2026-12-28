'use strict';
// #80 (docs/IOS-PLAYBACK.md "#80: a show that's playing survives a release"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock, as the iPhone app's greedy feed (hls.js on ManagedMediaSource).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d80_release_survives.cjs
// R1  a release (app restart) forgets the playing film's session: the feed's next fragment answers a plain 404 and so
//     does its /stats. With more than PICK_UP_AHEAD_S (3 s) held, the film is picked up under the playing picture (a
//     warm switch, the same session ask, sign-in and access checked again), with no "Reconnecting…" and no DELETE
//     (before: "Reconnecting…" and a full reload that stopped the picture). Over 8 s held (day 34's rule) it is quiet:
//     no words (measured: 2-5 s of "Playback stopped…" over a picture that played on); 3-8 s held, the pick-up's words
// R2  already known gone (the 10 s check's three 404s, goneProbed) when the feed dies: picked up the same way; dying
//     again during that pick-up starts no second one (R2b, #876 review: pickUp itself refuses a second per load)
// R3  guards: little held (2 s), the reconnect as before; another screen's stop (the stopped header) restarts at once
//     and is never picked up; no answer from /stats (the NAS still down) is not a lost session; a paused film
//     starts nothing new under it
// R4  subtitles on through the pick-up (a whole .vtt and an embedded track's partial windows): words before it, the
//     same track after it, on time within 0.1 s at every 0.25 s step, through the re-attach gap as well (before:
//     showCue read the element's clock, 0 while re-attached: the film's first line, or nothing, for ~1 s)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const RECONNECTING = 'Reconnecting…';

// The iPhone app playing at 5:00 with `ahead` seconds held. `gone`: the NAS forgot the first session (a restart):
// its /stats and playlist answer a plain 404. `answer`: what /stats answers instead (a function of the url).
async function playing({ ahead = 120, answer = null, paused = false, before = null } = {}) {
  const { t, v } = await harness.greedyApp({ position: 300, watchdog: true, before,
    intervals: (fn) => fn.toString().includes('playing=1') });
  const under = t.ctx.fetch;
  t.gone = new Set();
  t.statsAsked = [];
  t.ctx.fetch = async (url, o) => {
    const m = /\/hls\/([^/]+)\/(stats|index\.m3u8)/.exec(String(url));
    if (!m) return under(url, o);
    if (m[2] === 'stats') t.statsAsked.push(String(url));
    if (answer && m[2] === 'stats') return answer(url);
    const status = t.gone.has(m[1]) ? 404 : 200;
    return { ok: status === 200, status, headers: { get: () => null }, json: async () => ({}), text: async () => '#EXTM3U\n' };
  };
  v.buffered = { length: 1, start: () => 0, end: () => v.currentTime + ahead };
  t.first = /\/hls\/([^/]+)\//.exec(t.feed.options.playlist)[1];
  t.notes = [];
  t.watchNote(() => { const n = t.note(); if (n && t.notes.at(-1) !== n) t.notes.push(n); }); // every write, a flash too
  t.play = async (ms) => {
    for (let i = 0; i < ms; i += 250) {
      if (!v.paused) { v.currentTime += 0.25; v.emit('timeupdate'); }
      await t.advance(250);
      const n = t.note();
      if (n && t.notes.at(-1) !== n) t.notes.push(n);
    }
  };
  await t.play(2000);
  if (paused) { v.pause(); v.emit('pause'); await t.advance(250); }
  t.asks0 = t.requests.length;
  return { t, v };
}
const asks = (t) => t.requests.slice(t.asks0).map((r) => r.path).filter((p) => /\/api\/media\/\d+\/hls\?/.test(p));

test('R1. a release forgets the playing film\'s session: the feed\'s 404 picks it up under the picture, no "Reconnecting…", no DELETE (before: a reload under "Reconnecting…")', async () => {
  const { t, v } = await playing();
  t.gone.add(t.first);
  t.feed.options.onDead({ status: 404 });
  await t.play(10000);
  const got = asks(t);
  assert.equal(got.length, 1, `one new session asked: ${got}`);
  assert.match(got[0], /[?&]warm=true/, 'asked as a warm switch (pickUp), the picture playing on meanwhile');
  assert.match(got[0], /[?&]start=30[12]\./, 'where the picture is');
  assert.deepEqual(t.notes, [], `no words at all: the picture never stopped (${t.notes})`);
  assert.deepEqual(t.deletes, [], 'the forgotten session gets no DELETE');
  assert.equal(v.paused, false, 'the film never paused');
  assert.ok(t.statsAsked.some((u) => u.includes(`/hls/${t.first}/stats`)), 'the session was asked first (askSession)');
});

test('R2. already known gone (goneProbed: three 404s from the 10 s check), the feed\'s 404 picks it up without asking again', async () => {
  const { t, v } = await playing();
  t.gone.add(t.first);
  await t.play(35000); // three /stats 404s: the session is forgotten (GONE_PROBES)
  assert.equal(asks(t).length, 0, 'the checks alone start nothing (as on day 19)');
  const before = t.statsAsked.length;
  t.feed.options.onDead({ status: 404 });
  await t.play(5000);
  const got = asks(t);
  assert.equal(got.length, 1, `one new session asked: ${got}`);
  assert.match(got[0], /[?&]warm=true/);
  assert.ok(!t.notes.includes(RECONNECTING), `no "Reconnecting…": ${t.notes}`);
  const again = t.statsAsked.slice(before).filter((u) => u.includes(`/hls/${t.first}/`));
  assert.deepEqual(again, [], 'nothing asked of the forgotten session (the new one is checked as usual)');
  assert.deepEqual(t.deletes, []);
  assert.equal(v.paused, false);
});

test('R2b. #876 review: the feed dying again while its pick-up is under way starts no second session and DELETEs none (before: a second warm ask against the screen limit, the first one given back)', async () => {
  const { t, v } = await playing();
  t.gone.add(t.first);
  await t.play(35000); // known gone (goneProbed): onDead picks up at once, no question between
  t.feed.options.onDead({ status: 404 });
  t.feed.options.onDead({ status: 404 }); // the next fragment's 404 before the fresh session answers
  await t.play(5000);
  const got = asks(t);
  assert.equal(got.length, 1, `one new session asked: ${got}`);
  assert.match(got[0], /[?&]warm=true/);
  assert.deepEqual(t.deletes, [], 'no session given back');
  assert.equal(v.paused, false);
});

test('R1b. 5 s held (more than 3, not more than 8): picked up, and the words say so (the picture may stop at the switch)', async () => {
  const { t, v } = await playing({ ahead: 5 });
  t.gone.add(t.first);
  t.feed.options.onDead({ status: 404 });
  await t.play(1000);
  const got = asks(t);
  assert.equal(got.length, 1, `one new session asked: ${got}`);
  assert.match(got[0], /[?&]warm=true/);
  assert.ok(t.notes.some((n) => /Picking it up again/.test(n)), `the pick-up's words: ${t.notes}`);
  assert.ok(!t.notes.includes(RECONNECTING));
  assert.equal(v.paused, false);
});

test('R3. guard: 2 s held, the reconnect as before ("Reconnecting…", a reload where the picture is)', async () => {
  const { t } = await playing({ ahead: 2 });
  t.gone.add(t.first);
  t.feed.options.onDead({ status: 404 });
  await t.play(5000);
  const got = asks(t);
  assert.equal(got.length, 1, `one reload: ${got}`);
  assert.doesNotMatch(got[0], /warm=true/, 'not a pick-up: too little to play on');
  assert.ok(t.notes.includes(RECONNECTING), `"Reconnecting…": ${t.notes}`);
  assert.deepEqual(t.deletes, []);
});

test('R3. guard: another screen\'s stop (404 with the stopped header) restarts as on day 3, never picked up', async () => {
  const stoppedHeaders = { get: (k) => (String(k).toLowerCase() === 'x-clearstream-stopped' ? 'screens' : null) };
  const { t } = await playing({ answer: async () => ({ ok: false, status: 404, headers: stoppedHeaders, json: async () => ({}) }) });
  t.feed.options.onDead({ status: 404 });
  await t.play(5000);
  for (const a of asks(t)) assert.doesNotMatch(a, /warm=true/, `a stop is not a lost session: ${a}`);
});

test('R3. guard: no answer from /stats (the NAS not back yet) is not a lost session: no pick-up', async () => {
  const { t } = await playing({ answer: async () => { throw new TypeError('Failed to fetch'); } });
  t.feed.options.onDead({ status: 404 });
  await t.play(5000);
  for (const a of asks(t)) assert.doesNotMatch(a, /warm=true/, `no answer is no proof it is gone: ${a}`);
});

test('R3. guard: paused, a forgotten session starts nothing new under the picture', async () => {
  const { t, v } = await playing({ paused: true });
  t.gone.add(t.first);
  t.feed.options.onDead({ status: 404 });
  await t.advance(5000);
  for (const a of asks(t)) assert.doesNotMatch(a, /warm=true/, `paused: no pick-up: ${a}`);
  assert.equal(v.paused, true, 'still paused');
  assert.deepEqual(t.deletes, []);
});

// ---------- R4: subtitles through the pick-up (many people always watch with them on)
// Synthetic lines every 0.05 s, each naming its own start ("t300.25"), so the words on screen read the app's caption
// clock to 0.05 s. A whole .vtt (a sidecar/text track, `s1`) and an embedded track (`e2`), answered as the NAS cuts
// an embedded one: partial windows around `at` (NOTE clearstream-partial / clearstream-covers, app/subtitles.py).
// The greedy session is a whole-film (VOD) timeline, so film time = the element's currentTime.
const STEP = 0.05;
const vttClock = (s) => new Date(Math.round(s * 1000)).toISOString().slice(11, 23);
const lines = (from, to) => {
  const out = [];
  for (let k = Math.ceil(from / STEP); k * STEP < to; k++) {
    const s = k * STEP;
    out.push(`${vttClock(s)} --> ${vttClock(s + STEP)}\nt${s.toFixed(2)}`);
  }
  return out;
};
const TRACKS = {
  vtt: { id: 's1', language: 'en', forced: false, default: false, label: 'English' },
  embedded: { id: 'e2', language: 'en', forced: false, default: false, label: 'English (embedded)' },
};
const subsText = (t) => t.elements.find((e) => /(^|\s)player-subs(\s|$)/.test(e.attrs?.class ?? ''))?.textContent ?? '';
const withSubs = (kind) => (t) => {
  t.subAsks = [];
  const api = t.ctx.api;
  t.ctx.api = (url, o = {}) => (url === '/api/media/1/subtitles' ? Promise.resolve([TRACKS[kind]]) : api(url, o));
  const fetch = t.ctx.fetch;
  t.ctx.fetch = async (url, o) => {
    const m = /\/api\/media\/1\/subtitles\/([^/.]+)\.vtt\?at=([\d.]+)/.exec(String(url));
    if (!m) return fetch(url, o);
    const at = Number(m[2]);
    t.subAsks.push({ track: m[1], at });
    const body = kind === 'vtt'
      ? ['WEBVTT', ...lines(0, 360)].join('\n\n') + '\n\n'
      : ['WEBVTT', 'NOTE clearstream-partial', `NOTE clearstream-covers ${Math.max(0, at - 8).toFixed(3)} ${(at + 60).toFixed(3)}`,
        ...lines(Math.max(0, at - 8), at + 60)].join('\n\n') + '\n\n';
    return { ok: true, status: 200, headers: { get: () => null }, text: async () => body };
  };
};
// Every 0.25 s step: what the words say against the film's place. A shown "tX" means the caption clock is in
// [X, X+0.05). The pick-up re-attaches the element (load()). As the media element's load algorithm does, it then reads
// 0, has nothing (readyState 0) and is paused (a play() waits), with one timeupdate there; it holds still for GAP_MS
// until hls.js puts it at its startPosition (the asked start, a VOD session's own timeline) and it plays on:
// `seeking`, `seeked`, `playing`. The film's place through that gap is where the switch left it (`held`): the words
// are measured against that, never against 0.
const GAP_MS = 750;
async function watchSubs(t, v, ms, seen) {
  if (!v.d80Load) {
    v.d80Load = v.load;
    v.load = function () {
      if (t.held === undefined && this.currentTime > 290) t.held = this.currentTime;
      this.d80Load();
      this.readyState = 0;
      this.paused = true;
      this.emit('timeupdate');
    };
  }
  for (let i = 0; i < ms; i += 250) {
    await t.play(250);
    if (t.held !== undefined && t.restart === undefined) { // re-attached: the gap, then hls.js's placement
      sample(t, t.held, seen, true);
      for (let g = 0; g < GAP_MS; g += 250) {
        await t.advance(250);
        sample(t, t.held, seen, true);
      }
      t.restart = t.start(t.requests.filter((r) => /\/api\/media\/\d+\/hls\?/.test(r.path)).at(-1));
      v.currentTime = t.restart;
      v.emit('seeking'); v.emit('seeked');
      v.readyState = 4; v.paused = false;
      v.emit('playing'); v.emit('timeupdate');
      await t.advance(0);
    }
    sample(t, v.currentTime, seen, false);
  }
}
function sample(t, at, seen, gap) {
  const text = subsText(t), m = /^t(\d+\.\d\d)$/.exec(text);
  seen.push({ at, text, gap, off: m ? Number(m[1]) + STEP / 2 - at : null });
}
for (const kind of ['vtt', 'embedded']) {
  test(`R4 (${kind}). subtitles on through the pick-up: words before it, the same track after it, on time within 0.1 s at every step, never blank`, async () => {
    const { t, v } = await playing({ before: withSubs(kind) });
    const menu = await t.choose('Subtitles', TRACKS[kind].label);
    assert.ok(menu.items.find((i) => i.label === TRACKS[kind].label)?.checked, `${TRACKS[kind].label} is checked`);
    const before = [], after = [];
    await watchSubs(t, v, 3000, before);
    const shownBefore = before.filter((s) => s.off !== null);
    assert.ok(shownBefore.length >= 8, `words show before the restart: ${JSON.stringify(before.map((s) => s.text))}`);
    const asked = t.subAsks.length;
    t.gone.add(t.first);
    t.feed.options.onDead({ status: 404 });
    await watchSubs(t, v, 10000, after);
    assert.equal(asks(t).length, 1, 'picked up once (R1)');
    assert.match(asks(t)[0], /[?&]warm=true/);
    assert.ok(after.some((s) => s.gap), 'the pick-up re-attached the element (the gap was measured)');
    for (const s of [...before, ...after]) {
      assert.notEqual(s.off, null, `words at every step (at ${s.at.toFixed(2)} s it said ${JSON.stringify(s.text)})`);
      assert.ok(Math.abs(s.off) <= 0.1, `on time within 0.1 s: at ${s.at.toFixed(2)} s it showed ${s.text}`);
    }
    const now = t.menu('Subtitles');
    assert.deepEqual(now.items.filter((i) => i.checked).map((i) => i.label), [TRACKS[kind].label], 'the same track after the pick-up');
    t.subRefetched = t.subAsks.slice(asked);
    assert.ok(t.subRefetched.every((a) => a.track === TRACKS[kind].id && a.at > 290),
      `any ask after the pick-up is for the same track where the film is, never at 0: ${JSON.stringify(t.subRefetched)}`);
  });
}

// #894 review: subtitles turned off stay off through the pick-up (no test checked it): the viewer turns the words on,
// then Off; the release is picked up under the picture; no words at any step, the menu still says Off, no track asked.
test('R4 (off). subtitles turned off stay off through the pick-up: no words, Off still checked, no track asked', async () => {
  const { t, v } = await playing({ before: withSubs('vtt') });
  await t.choose('Subtitles', TRACKS.vtt.label);
  await t.choose('Subtitles', 'Off');
  const seen = [];
  await watchSubs(t, v, 2000, seen);
  const asked = t.subAsks.length;
  t.gone.add(t.first);
  t.feed.options.onDead({ status: 404 });
  await watchSubs(t, v, 10000, seen);
  assert.equal(asks(t).length, 1, 'picked up once (R1)');
  assert.match(asks(t)[0], /[?&]warm=true/);
  assert.deepEqual(seen.filter((s) => s.text !== '').map((s) => `${s.at.toFixed(2)}: ${s.text}`), [], 'no words at any step');
  assert.deepEqual(t.menu('Subtitles').items.filter((i) => i.checked).map((i) => i.label), ['Off'], 'Off after the pick-up');
  assert.deepEqual(t.subAsks.slice(asked), [], 'no subtitle file asked after the pick-up');
});
