'use strict';
// Day 11, player follow-up team (docs/IOS-PLAYBACK.md "Day 11 follow-up"): the day-11 user team's U11-2, U11-7, U11-6
// and U11-10 against production 4cd11e0 (scratchpad ut11/ r24, r19, r5). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d11_followup.cjs
// G1  U11-2: Auto's step down on a film the NAS copies asks for the lower quality while the film plays on. Refused (no
//     graphics card): its words at once, the session and its buffer kept, the refused answer's session ended, and
//     Auto asks no more (p.lowRefused), also after Auto is picked again. Granted: played from that answer, no second
//     ask. At the account's limit (the old session gone): the answer's session plays. A film the NAS converts: as before
// G2  U11-7: the slow-connection line's speeds stay put through the measure's noise, and follow a real move
// G3  U11-6: at the end of a film, "Watch again" and a visible Close; Watch again replays from the film's 0:00
// G4  U11-10: Replay asks hls.js to start at 0, never past it (the WebKit 1.02 s is the media engine's; see the doc)
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const NO_GPU = 'A lower quality of this film needs the graphics card, which isn’t available right now. This one keeps the original quality.';
const ASKING = /^Slow connection — it’ll keep going in a moment\. Asking your library for a lower quality…$/; // day 32: the calm sentence first
const SLOW = /^Your connection is slower than this film needs/;

// Every api call the page makes (the harness answers them; this only records method and url).
function spy(t) {
  const calls = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method || 'GET' }); return api(url, opts); };
  return calls;
}
const deletes = (calls) => calls.filter((c) => c.method === 'DELETE').map((c) => c.url);

// ---------- G1: U11-2, a refused step down keeps the session

// Auto on a film the NAS copies (remux: its lower quality is a re-encode, refused without a graphics card).
async function copied({ answer = (r, i) => ({ ...answering(r, i), quality: low(r) ? 'auto' : 'auto', ...(low(r) ? { quality_reason: NO_GPU } : {}) }),
  mode = 'remux', playlist } = {}) {
  const t = harness.player({ watchdog: true, position: 600, info: { mode }, session: answer, limit: 7200, ...(playlist ? { playlist } : {}) });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}

test('G1. refused (no graphics card): the ask goes out while the film plays on; its words at once, the buffer kept', async () => {
  const t = await copied();
  const calls = spy(t);
  const before = t.client();
  const run = await t.stepDown({ kbps: 700 });
  assert.ok(run.request, `Auto stepped down (after ${run.seconds} s)`);
  // The ask is out and unanswered: nothing thrown away yet, and the words say only what is happening.
  assert.equal(t.client(), before);
  assert.equal(before.destroyed, false, 'before: hls.js and its buffer were destroyed before the NAS answered');
  assert.deepEqual(deletes(calls), [], 'before: the playing session was deleted before the NAS answered');
  assert.match(t.note(), ASKING, `before: "Switching to a lower quality…" (${t.note()})`);
  await t.answer();
  // Refused: the words at once (no restart, no `playing` needed), the same hls.js, the refused answer's session ended.
  assert.equal(t.note(), NO_GPU, 'before: the words waited for the restarted film\'s first picture (17 s)');
  assert.equal(t.client(), before);
  assert.equal(before.destroyed, false);
  assert.deepEqual(deletes(calls), [`/api/media/hls/s${t.requests.indexOf(run.request)}`]);
  assert.equal(t.requests.length, 2, 'no restart: no further session ask');
  const lower = t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === 'low');
  assert.equal(lower.disabled, true, 'Lower greyed out with the reason (the morning team\'s p.lowRefused)');
  assert.equal(t.menu('Quality').items.find((i) => i.checked)?.label, 'Auto');
});

test('G1. refused: the stall\'s slow words wait while the refusal shows, and Auto asks no more, also after Auto is picked again', async () => {
  const t = await copied();
  await t.stepDown({ kbps: 700 });
  await t.answer();
  // The film goes on stopping on the slow link (350 kbit/s, a 1.1 Mbit/s film): the refusal stays readable for its
  // 10 s, then the slow words of the stall come back.
  const link = { rates: [350], bytes: 275_000 };
  const first = await wobbly(t, { ...link, seconds: 8 });
  assert.ok(first.every((n) => n.note === NO_GPU), `the refusal for 8 s: ${first.map((n) => `${n.s}s ${n.note.slice(0, 40)}`).join(' | ')}`);
  const more = await wobbly(t, { ...link, seconds: 60 });
  assert.ok(more.some((n) => SLOW.test(n.note)), 'then the slow words, as before');
  assert.equal(t.requests.filter(low).length, 1, 'no second ask in this viewing');
  await t.choose('Quality', 'Auto'); // Auto again: before, this let it ask the same refusal once more
  await wobbly(t, { ...link, seconds: 45 });
  assert.equal(t.requests.filter(low).length, 1, 'not while the refusal holds (LOW_REFUSED_MS)');
  assert.equal(t.requests.length, 2, 'and nothing restarted');
});

test('G1. granted: the lower quality plays from that answer (no second ask), and the old session goes', async () => {
  const t = await copied({ answer: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  const calls = spy(t);
  const before = t.client();
  const run = await t.stepDown({ kbps: 700 });
  assert.ok(run.request);
  await t.answer();
  assert.equal(t.requests.filter(low).length, 1, 'one ask: the answer is the session played');
  assert.equal(t.requests.length, 2);
  assert.equal(before.destroyed, true);
  assert.notEqual(t.client(), before, 'a new hls.js for the lower quality');
  assert.deepEqual(deletes(calls), ['/api/media/hls/s0'], 'the old session ended, not the new one');
  assert.match(t.note(), /^Your connection is slow\. Switching to a lower quality…$/);
  assert.ok(t.buttons().includes('Quality: Auto, playing lower for a slow connection'), t.buttons().join(' · '));
});

test('G1. refused at the account\'s limit (the NAS stopped this screen\'s own session for the answer): that one plays', async () => {
  const t = await copied({ playlist: (url) => (url === '/api/media/hls/s0/stats' ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  const calls = spy(t);
  const before = t.client();
  const run = await t.stepDown({ kbps: 700 });
  await t.answer();
  await t.flush();
  const asked = t.requests.indexOf(run.request);
  assert.equal(before.destroyed, true, 'the gone session\'s hls.js goes');
  assert.notEqual(t.client(), before, 'a new hls.js for the answer\'s session');
  assert.equal(t.requests.length, 2, 'played from the answer: no new ask');
  assert.ok(!deletes(calls).includes(`/api/media/hls/s${asked}`), 'the answer\'s session is kept');
  assert.equal(t.note(), NO_GPU);
});

test('G1. guard: a film the NAS converts anyway (its lower quality is granted) steps down in one step, as before', async () => {
  const t = await copied({ mode: 'transcode', answer: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  const before = t.client();
  const run = await t.stepDown({ kbps: 700 });
  assert.ok(run.request);
  await t.answer(); // day 13: the old stream plays on until the answer's holds the spot (warmSwitch)
  assert.equal(before.destroyed, true, 'the one-step path: the session goes at the step');
  assert.match(t.note(), /Switching to a lower quality…$/);
});

// ---------- G2: U11-7, steady speeds

// hls.js on a slow link whose speed wobbles (the measure's noise): 2 s fragments back to back at `rates` kbit/s in
// turn, the picture playing what is buffered and waiting when it runs out. Records each status line that differs.
async function wobbly(t, { rates, bytes = 150_000, seconds, from = t.video().currentTime }) {
  const v = t.video(), end = t.now() + seconds * 1000, began = t.now();
  let to = from, at = from, current = null, waiting = false, n = 0;
  const notes = [];
  v.readyState = 4;
  v.buffered = { length: 1, start: () => 0, end: () => to };
  while (t.now() < end) {
    if (current?.state === 'loaded') { to += 2; v.buffered = { length: 1, start: () => 0, end: () => to }; current = null; }
    if (!current && to - at < 30) current = t.fragment({ start: to, duration: 2, bytes, kbps: rates[n++ % rates.length], headersMs: 200 });
    if (at + 0.25 <= to) {
      if (waiting) { waiting = false; v.readyState = 4; v.emit('playing'); }
      at += 0.25; v.currentTime = at; v.emit('timeupdate');
    } else if (!waiting) {
      waiting = true; v.readyState = 2; v.emit('waiting');
    }
    await t.advance(250, { answer: false });
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - began) / 1000, note: t.note() });
  }
  return notes;
}
// The kbit/s figure (a no-break space before the unit, as mbps writes it).
const speedsIn = (notes) => [...new Set(notes.map((n) => /\((\d+)\s?kbit/.exec(n.note)?.[1]).filter(Boolean).map(Number))];

test('G2. the measure wobbles 236–262 kbit/s: the line keeps one number (before: rewritten every second)', async () => {
  const t = harness.player({ watchdog: true, position: 600, info: { mode: 'transcode', convertible: false }, session: answering, limit: 7200 });
  await t.open(); await t.answer(); await t.plays(0);
  const notes = await wobbly(t, { rates: [252, 262, 236, 248, 239, 255], seconds: 90 });
  const speeds = speedsIn(notes);
  assert.ok(notes.some((n) => SLOW.test(n.note)), 'the slow words came');
  assert.ok(speeds.length <= 2, `before: ${speeds.length} different numbers (${speeds.join(', ')})`);
  for (const s of speeds) assert.ok(s >= 236 * 0.85 && s <= 262 * 1.15 && s % 10 === 0, `${s} kbit/s: rounded, and true within 15 %`);
});

test('G2. a real move (250 → 150 kbit/s) changes the number', async () => {
  const t = harness.player({ watchdog: true, position: 600, info: { mode: 'transcode', convertible: false }, session: answering, limit: 7200 });
  await t.open(); await t.answer(); await t.plays(0);
  const first = speedsIn(await wobbly(t, { rates: [250], seconds: 45 }));
  const then = speedsIn(await wobbly(t, { rates: [150], seconds: 60 }));
  assert.ok(first.length && first.every((s) => Math.abs(s - 250) <= 10), `first: ${first}`);
  assert.ok(then.some((s) => Math.abs(s - 150) <= 15), `after the drop: ${then} (the number follows a real move)`);
});

// ---------- G3: U11-6, the end of a film

const endCard = (t) => t.elements.find((e) => e.attrs?.class === 'player-end');
const named = (t, label) => t.elements.filter((e) => e.tag === 'button' && e.getAttribute('aria-label') === label);

test('G3. at the end: "Watch again" on the play buttons and a card with Watch again and a visible Close', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd();
  assert.equal(endCard(t)?.hidden, false, 'before: nothing said the film had ended');
  const [again, close] = endCard(t).children.filter((b) => !b.hidden); // day 16, web 2: a film has no Get & play (hidden)
  assert.equal(t.text(again), 'Watch again');
  assert.equal(t.text(close), 'Close');
  assert.ok('data-close' in close.attrs, 'Close closes the player (the dialog\'s [data-close])');
  assert.ok(named(t, 'Watch again').length >= 2, `the play buttons say it too (${t.buttons().join(' · ')})`);
  // Watch again is the play button's own press: day 10's rule, the film from its 0:00 (this load began at 10:00).
  const v = t.video();
  again.emit('click', { detail: 1 });
  assert.equal(v.paused, false, 'it pressed play');
  v.emit('play');
  await t.flush();
  assert.equal(t.start(t.requests.at(-1)), 0, 'Replay from the film\'s 0:00');
  assert.equal(endCard(t).hidden, true, 'the card goes');
  assert.equal(named(t, 'Watch again').length, 0);
});

test('G3. guards: a pause mid-film says Play with no card; a seek after the end takes the card away', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  const v = t.video();
  v.currentTime = 30; v.paused = true; v.emit('pause'); await t.flush();
  assert.equal(endCard(t).hidden, true);
  assert.ok(named(t, 'Play').length >= 1 && named(t, 'Watch again').length === 0);
  v.paused = false; v.emit('play'); await t.plays(31);
  await t.toEnd();
  assert.equal(endCard(t).hidden, false);
  v.ended = false; v.currentTime = 1800; v.emit('seeking'); await t.flush(); // a seek moves the element off its end
  assert.equal(endCard(t).hidden, true, 'a move after the end plays from there (day 10)');
});

// An episode with Up next (S1 E4). `known`: what the show's availability says (null: still being asked, for ever).
async function episodeEnds(known) {
  const t = harness.player({ position: 0, info: { mode: 'remux' }, session: answering, context: {
    nextEpisodeAfter: () => ({ season: 1, episode: 4, title: 'Four' }), epShort: (s, e) => `S${s} E${e}`,
    sheetFor: () => ({ avail: known }), refreshAvailability: () => new Promise(() => {}),
    localFor: () => null, downloadFor: () => null, pressPlay: async () => {} } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx); // the end card's timing
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S01E03', kind: 'video', mtime: 1 }, null, { title: 'Mr Halfway', season: 1, episode: 3 }, {});
  await t.flush(); await t.answer(); await t.plays(0);
  await t.toEnd();
  return t;
}

test('G3. an episode: no end card while Up next starts the next one; when it can\'t (not on the NAS), the card', async () => {
  assert.equal(endCard(await episodeEnds(null)).hidden, true, 'the next episode is being started');
  const t = await episodeEnds({});
  assert.equal(endCard(t).hidden, false, 'S1 E4 isn\'t on the NAS: nothing starts by itself, so the end shows');
});

// ---------- G4: U11-10, Replay's start

test('G4. Replay of a film resumed at 10:00 asks the NAS for 0.00 and starts hls.js at 0, never past it', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd();
  await t.replay();
  await t.answer();
  assert.match(t.requests.at(-1).path, /[?&]start=0\.00(&|$)/);
  assert.equal(t.client().config.startPosition, 0, 'hls.js starts at the film\'s 0:00');
});
