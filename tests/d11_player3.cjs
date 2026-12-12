'use strict';
// Day 11, player team 3 (docs/IOS-PLAYBACK.md "Day 11: player 3"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d11_player3.cjs
// K1  the NAS's refusal codes: a film playback-info says has no lower quality (`low_code: not_lower`) shows Lower greyed
//     out with the reason before any ask, and Auto never steps down; a permanent `quality_code` on an answer keeps
//     Lower greyed out for the viewing, `gpu_failed` for 10 minutes, a temporary one (busy) for today's 2 minutes
// C2  the screens card's time is a clock time that can't be read as a spot in the film: a 2-digit hour, "since" for a
//     screen that still holds the place, "at" for one that stopped
// Q3  the card's `quiet` (U11-4): "was playing … Your NAS hasn't heard from it since 03:09", which stays true while the
//     card shows, and "Play here instead" still takes the place back
// L4  the viewer's first Lower on a film the NAS copies asks while the film plays on: refused, the reason at once and
//     the session kept; granted, played from that answer; Auto picked meanwhile, or a failed ask: back to Auto
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const NOT_LOWER = "This film is already small: a lower quality wouldn't load any faster. This one keeps the original quality.";
const NO_GPU = 'A lower quality of this film needs the graphics card, which isn’t available right now. This one keeps the original quality.';
const BUSY = 'A lower quality needs a converter, and every one is in use on another screen. This one keeps the original quality.';
const GPU_FAILED = 'The graphics card couldn’t make a lower quality of this film. This one keeps the original quality.';
const lowerItem = (t) => t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === 'low');
const qualityNote = (t) => t.elements.find((e) => e.attrs?.id === 'player-quality-note');
const checked = (t) => t.menu('Quality').items.find((i) => i.checked)?.label;

// Every api call the page makes (the harness answers them; this only records method and url).
function spy(t) {
  const calls = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method || 'GET' }); return api(url, opts); };
  return calls;
}
const deletes = (calls) => calls.filter((c) => c.method === 'DELETE').map((c) => c.url);

// A film the NAS copies (remux), from 10:00, playing. `refuse`: the answer's fields for a `low` ask (null: granted).
async function copied({ info = {}, refuse = { quality_reason: NO_GPU, quality_code: 'no_gpu' }, watchdog = false } = {}) {
  const t = harness.player({ watchdog, position: 600, limit: 7200, info: { mode: 'remux', ...info },
    session: (r, i) => ({ ...answering(r, i), quality: low(r) && !refuse ? 'low' : 'auto', ...(low(r) && refuse ? refuse : {}) }) });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}

// ---------- K1: the refusal codes

test('K1. playback-info says not_lower: Lower is greyed out with its words before any ask, and a press asks nothing', async () => {
  const t = await copied({ info: { low_code: 'not_lower', low_reason: NOT_LOWER } });
  const lower = lowerItem(t);
  assert.equal(lower.disabled, true, 'before: Lower on offer, and its first press restarted the film for the refusal');
  assert.equal(lower.getAttribute('aria-disabled'), 'true');
  assert.equal(qualityNote(t)?.textContent, NOT_LOWER, 'the NAS\'s own words, on the line under it');
  assert.equal(t.menu('Quality').element.getAttribute('aria-describedby'), 'player-quality-note');
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.filter(low).length, 0, 'no ask for a refusal known in advance');
  assert.equal(checked(t), 'Auto');
  await t.advance(30 * 60_000);
  assert.equal(lowerItem(t).disabled, true, 'for the whole viewing, not 2 minutes');
});

test('K1. playback-info says not_lower: Auto never steps down on a slow link (before: one restart for the refusal)', async () => {
  const t = await copied({ watchdog: true, info: { low_code: 'not_lower', low_reason: NOT_LOWER } });
  const run = await t.stepDown({ kbps: 700, within: 240_000 });
  assert.equal(run.request, null, `no quality=low ask in ${run.seconds} s of a 700 kbit/s link`);
  assert.equal(t.requests.length, 1, 'nothing restarted');
});

test('K1. guard: no low_code (any other film): Lower is on offer, and Auto still steps down on a slow link', async () => {
  const t = await copied({ watchdog: true });
  assert.ok(!lowerItem(t).disabled, 'Lower on offer');
  assert.equal(qualityNote(t), undefined);
  const run = await t.stepDown({ kbps: 700, within: 240_000 });
  assert.ok(run.request, 'the step down asked');
});

test('K1. an answer\'s permanent quality_code keeps Lower greyed out for the viewing; gpu_failed for 10 minutes', async () => {
  for (const [code, words, back] of [['not_lower', NOT_LOWER, null], ['no_vod', 'A lower quality of this film isn’t offered in this player yet. This one keeps the original quality.', null],
    ['gpu_failed', GPU_FAILED, 600_000]]) {
    const t = await copied({ refuse: { quality_reason: words, quality_code: code } });
    await t.choose('Quality', 'Lower');
    await t.answer(); await t.flush();
    assert.equal(lowerItem(t).disabled, true, code);
    await t.advance(121_000);
    assert.equal(lowerItem(t).disabled, true, `${code}: still greyed out after 2 minutes (before: on offer again)`);
    assert.equal(qualityNote(t).textContent, words);
    await t.advance(back ? back - 121_000 + 1000 : 20 * 60_000);
    assert.equal(!!lowerItem(t).disabled, !back, back ? `${code}: on offer after the NAS's 10 minutes` : `${code}: for the whole viewing`);
  }
});

// Day 12 follow-up: `no_gpu` now holds for the viewing (tests/d12_followup.cjs G2); `gpu_busy` is the temporary GPU code.
test('K1. guard: a temporary code (busy, kept, parked, gpu_busy) or none: greyed out for 2 minutes, as before', async () => {
  for (const refuse of [{ quality_reason: BUSY, quality_code: 'busy' }, { quality_reason: NO_GPU, quality_code: 'gpu_busy' }, { quality_reason: NO_GPU }]) {
    const t = await copied({ refuse });
    await t.choose('Quality', 'Lower');
    await t.answer(); await t.flush();
    assert.equal(lowerItem(t).disabled, true, refuse.quality_code);
    await t.advance(121_000);
    assert.equal(lowerItem(t).disabled, false, `${refuse.quality_code ?? 'no code'}: back after 2 minutes`);
  }
});

// ---------- C2 and Q3: the screens card

function refusedPlayer(taken) {
  // The clock moves to 03:13:20 UTC first (the harness starts at 22:13:20), so the hour has one digit.
  const t = harness.player({ limit: 30_000, session: (r, i) => (i === 0 ? Object.assign(new Error('Your account is already playing on 2 other screens.'), { status: 409 }) : answering(r, i)) });
  const base = t.ctx.api;
  t.asked = [];
  // Day 12, player 2: the card asks again while it shows (U12-6); the NAS's `ago` and `quiet` then count on.
  let first = null;
  const aged = () => {
    first ??= t.now();
    const by = (t.now() - first) / 1000, on = (n) => (Number.isFinite(n) ? n + by : n);
    return { ...taken, ago: on(taken.ago), ...('quiet' in taken ? { quiet: on(taken.quiet) } : {}) };
  };
  t.ctx.api = (url, opts = {}) => {
    if (url.startsWith('/api/media/screens/')) t.asked.push(`${opts.method ?? 'GET'} ${url}`);
    return url === '/api/media/screens/taken' ? Promise.resolve(aged())
      : url === '/api/media/screens/take-back' ? Promise.resolve(null) : base(url, opts);
  };
  return t;
}
// Day 30: the expected clock time as the page's (the harness's pinned Date: en-US, UTC; fixed_locale.js) shows it
const PinnedDate = require('./fixed_locale.js').pinnedDate(Date);
const clock = (t, ago) => new PinnedDate(t.now() - ago * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
const LIMIT = 'one account can play on 2 screens at once';
const HOLDS = (when) => `Your other screen (Chrome on Android) ${when}: ${LIMIT}. Play here instead to stop it there, or watch here once one of your screens stops.`;
const STOPPED = (when) => `Your other screen (Chrome on Android) ${when}: ${LIMIT}. It has stopped since. Play here instead to watch here.`;

test('C2. the card\'s time has a 2-digit hour and clock words: "since 03:11" while that screen holds the place', async () => {
  const t = refusedPlayer({ text: HOLDS("took this screen's place 2 minutes ago"), holds: true, ago: 120 });
  await t.advance(5 * 3600_000);
  await t.open(); await t.answer();
  const at = clock(t, 120);
  assert.match(at, /^03:11/, `a 2-digit hour (${at})`);
  assert.equal(t.card().text, HOLDS(`has had this screen's place since ${at}`), 'before: "took this screen\'s place at 3:11 AM"');
  assert.doesNotMatch(t.card().text, /(^|[^\d])3:11/, 'never a film-like "3:11"');
  await t.advance(60_000);
  assert.equal(t.card().text, HOLDS(`has had this screen's place since ${at}`), 'still true a minute later');
});

test('C2. a screen that stopped since: "took this screen\'s place at 03:11", with the 2-digit hour', async () => {
  const t = refusedPlayer({ text: STOPPED("took this screen's place 2 minutes ago"), holds: false, ago: 120 });
  await t.advance(5 * 3600_000);
  await t.open(); await t.answer();
  assert.equal(t.card().text, STOPPED(`took this screen's place at ${clock(t, 120)}`));
  assert.match(t.card().text, /at 03:11/);
});

test('C2. guard: words of another shape, or no `ago` (an older server), stay as the server wrote them', async () => {
  for (const taken of [{ text: HOLDS("took this screen's place 1 s ago"), holds: true }, { text: 'Another screen took this one.', holds: true, ago: 3 }]) {
    const t = refusedPlayer(taken);
    await t.open(); await t.answer();
    assert.equal(t.card().text, taken.text);
  }
});

const QUIET = (when, silent) => `Your other screen (Chrome on Linux, was playing Mr Halfway S2 · E2) ${when}: ${LIMIT}. Your NAS hasn't heard from it ${silent}. Play here instead to watch here.`;

test('Q3. a quiet screen: "was playing … hasn\'t heard from it since 03:12", true while the card shows; Play here instead', async () => {
  const t = refusedPlayer({ text: QUIET("took this screen's place just now", 'for 25 s'), holds: true, ago: 0.4, quiet: 25.2 });
  await t.advance(5 * 3600_000);
  await t.open(); await t.answer();
  const want = QUIET(`has had this screen's place since ${clock(t, 0.4)}`, `since ${clock(t, 25.2)}`);
  assert.equal(t.card().text, want, 'before: "for 25 s", true only when the card was asked for');
  assert.match(t.card().text, /was playing Mr Halfway/, 'the server\'s words: it was playing, not playing');
  assert.deepEqual(t.card().buttons, ['Play here instead', 'Close']);
  await t.advance(90_000);
  assert.equal(t.card().text, want, 'still true 90 s later (before: still "for 25 s")');
  const here = t.elements.find((e) => e.tag === 'button' && t.text(e) === 'Play here instead');
  here.attrs.onclick();
  await t.flush();
  assert.deepEqual(t.asked.filter((a, i) => a !== t.asked[i - 1]), ['GET /api/media/screens/taken', 'POST /api/media/screens/take-back']); // day 12, player 2: asked again while it shows
  assert.equal(t.requests.length, 2, 'then a fresh start here');
});

test('Q3. a quiet screen for minutes: "for 2 minutes" becomes the clock time too', async () => {
  const t = refusedPlayer({ text: QUIET("took this screen's place 3 minutes ago", 'for 2 minutes'), holds: true, ago: 200, quiet: 130 });
  await t.open(); await t.answer();
  assert.equal(t.card().text, QUIET(`has had this screen's place since ${clock(t, 200)}`, `since ${clock(t, 130)}`));
});

// ---------- L4: the viewer's first Lower on a film the NAS copies

test('L4. refused: the ask goes out while the film plays on; the reason at once, the session and its buffer kept', async () => {
  const t = await copied();
  const calls = spy(t);
  const before = t.client();
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.filter(low).length, 1, 'one ask');
  assert.equal(before.destroyed, false, 'before: hls.js and its buffer were thrown away before the NAS answered');
  assert.deepEqual(deletes(calls), [], 'before: the playing session was ended before the NAS answered');
  assert.equal(t.note(), 'Asking your library for a lower quality…', 'what is happening (not "your connection is slow")');
  assert.equal(checked(t), 'Lower', 'the viewer\'s choice, while it asks');
  await t.answer();
  assert.equal(t.note(), NO_GPU, 'before: said once the restarted film played');
  assert.equal(t.client(), before, 'the same hls.js');
  assert.equal(before.destroyed, false);
  assert.deepEqual(deletes(calls), ['/api/media/hls/s1'], 'the refused answer\'s own session ended, not the playing one');
  assert.equal(t.requests.length, 2, 'no restart');
  assert.equal(lowerItem(t).disabled, true, 'Lower greyed out with the reason');
  assert.equal(checked(t), 'Auto', 'what plays');
  assert.ok(t.buttons().includes('Quality: Auto'), t.buttons().join(' · '));
});

test('L4. granted: the lower quality plays from that answer (no second ask), and the old session goes', async () => {
  const t = await copied({ refuse: null });
  const calls = spy(t);
  const before = t.client();
  await t.choose('Quality', 'Lower');
  await t.answer();
  assert.equal(t.requests.filter(low).length, 1);
  assert.equal(t.requests.length, 2, 'played from the answer');
  assert.equal(before.destroyed, true);
  assert.notEqual(t.client(), before);
  assert.deepEqual(deletes(calls), ['/api/media/hls/s0']);
  assert.equal(t.note(), 'Switching to a lower quality…');
  await t.plays(0);
  assert.equal(checked(t), 'Lower');
  assert.ok(t.buttons().includes('Quality: Lower'), t.buttons().join(' · '));
});

test('L4. Auto picked while the NAS answers: the answer is dropped, nothing restarts', async () => {
  const t = await copied({ refuse: null });
  const calls = spy(t);
  const before = t.client();
  await t.choose('Quality', 'Lower');
  await t.choose('Quality', 'Auto');
  await t.answer(); await t.flush();
  assert.equal(t.client(), before);
  assert.equal(before.destroyed, false);
  assert.deepEqual(deletes(calls), ['/api/media/hls/s1'], 'the unwanted answer\'s session ended');
  assert.equal(checked(t), 'Auto');
  assert.equal(t.note(), '');
});

test('L4. a failed ask (the NAS busy): the menu back on Auto, the film plays on, Lower not greyed out', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' },
    session: (r, i) => (low(r) ? Object.assign(new Error('Your library is busy with other films.'), { status: 503 }) : { ...answering(r, i), quality: 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  const before = t.client();
  await t.choose('Quality', 'Lower');
  await t.answer(); await t.flush();
  assert.equal(t.client(), before);
  assert.equal(t.requests.length, 2, 'no restart (before: "The NAS is busy…" and a restart)');
  assert.equal(checked(t), 'Auto');
  assert.ok(!lowerItem(t).disabled, 'Lower on offer');
  assert.equal(t.note(), 'Your library couldn’t play this film at a lower quality just now');
});

test('L4. guard: a film the NAS converts anyway keeps the one-step Lower (its lower quality is granted)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  const before = t.client();
  await t.choose('Quality', 'Lower');
  await t.answer(); // day 13: the old stream plays on until the answer's holds the spot (warmSwitch)
  assert.equal(before.destroyed, true, 'the session goes at the press, as before');
  assert.equal(t.requests.filter(low).length, 1);
});
