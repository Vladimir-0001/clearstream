// Day 9, tools team (docs/SANDBOX.md "Day 9: the harness"): the shared player harness, as the day-8 teams asked.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d9_tools.cjs
// C1  element children and textContent are one thing: the Quality menu's checked item and the button's label read back
// L1  the page's console in the vm context, kept in t.logs
// R1  Replay: play to the end (toEnd), press play (replay)
// S1  the step down to Lower: Auto on a slow link (stepDown), and the viewer's pick (choose)
// H1  hls.js's stopLoad/startLoad, chained to t.fragment(): a stop cancels the fragment on its way, nothing loads
//     until startLoad (loadAhead)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
// The NAS's answer, as the day-8 server gives it: the quality it plays.
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: low(r) ? 'low' : 'auto' });
const STEPPING = 'Your connection is slow. Switching to a lower quality…';
const STEPPED = 'Playing a lower quality because your connection is slow';

// A converted film from 10:00 over hls.js, playing.
async function converted(options = {}) {
  const t = harness.player({ position: 600, session: answering, info: { mode: 'transcode' }, ...options });
  await t.open();
  await t.answer();
  await t.plays(0);
  return t;
}

// Choice state excludes the Options navigation row and explanatory text.
const choices = menu => menu.element.children.filter(child => child.getAttribute('role') === 'menuitemradio')
  .map(child => ({ label: child.textContent, checked: child.getAttribute('aria-checked') === 'true' }));

// ---------- C1: children and text

test('C1. the fake element: kids, children and textContent agree, as in the DOM', () => {
  const t = harness.player();
  const { h } = t.ctx;
  const label = h('span', {}, 'Quality');
  const menu = h('div', { role: 'menu' }, h('button', { 'aria-checked': 'false' }, 'Auto'), null, false, h('button', { 'aria-checked': 'true' }, 'Lower', ' ', 2));
  assert.equal(label.textContent, 'Quality');
  label.textContent = 'Quality: Lower';
  assert.deepEqual(label.kids, ['Quality: Lower']);
  assert.equal(harness.text(label), 'Quality: Lower', 'the older text() reads the same');
  assert.equal(menu.children.length, 2, 'null and false dropped, as app.js\'s h() does');
  assert.equal(menu.textContent, 'AutoLower 2', 'numbers are text');
  assert.equal(menu.querySelector('[aria-checked="true"]').textContent, 'Lower 2');
  assert.equal(menu.firstElementChild.textContent, 'Auto');
  assert.equal(menu.querySelector('[role]'), null, 'descendants only');
  menu.replaceChildren(h('button', {}, 'Only'));
  assert.equal(menu.textContent, 'Only');
  assert.equal(menu.shown.length, 1, '`shown` kept for the older tests');
  menu.append('!', h('i', { class: 'x y' }));
  assert.equal(menu.textContent, 'Only!');
  assert.ok(menu.querySelector('.y'));
  label.textContent = '';
  assert.deepEqual(label.kids, []);
});

test('C1. the real Quality menu: Auto checked, then Lower picked; the label and aria-label say so', async () => {
  const t = await converted();
  assert.deepEqual(choices(t.menu('Quality')), [{ label: 'Auto', checked: true }, { label: 'Lower', checked: false }],
    'before day 9 the fake menu had no children: markChoice checked nothing');
  assert.ok(t.buttons().includes('Quality: Auto'), t.buttons().join(' · '));
  const after = await t.choose('Quality', 'Lower');
  assert.deepEqual(choices(after).map((i) => i.checked), [false, true]);
  assert.equal(after.open, false, 'the menu closes on a pick');
  assert.equal(t.requests.length, 2);
  assert.ok(low(t.requests[1]), t.requests[1].path);
  await t.answer();
  await t.plays(0);
  const quality = t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs['aria-label'] ?? ''));
  assert.equal(quality.kids.at(-1).textContent, 'Quality: Lower', 'the span the player wrote into');
  assert.ok(t.buttons().includes('Quality: Lower'), t.buttons().join(' · '));
  await assert.rejects(t.choose('Quality', 'Highest'), /has no "Highest" \(it has ← Options, Auto, Lower\)/);
});

// ---------- L1: console

test('L1. the page\'s console is there, kept in t.logs and silent; or printed when asked', async () => {
  const t = harness.player();
  vm.runInContext("console.warn('hls.js said', 3); console.info('x')", t.ctx); // before day 9: ReferenceError
  assert.deepEqual(t.logs, [{ level: 'warn', args: ['hls.js said', 3] }, { level: 'info', args: ['x'] }]);
  const said = [];
  const loud = harness.player({ console: { warn: (...a) => said.push(a) } });
  vm.runInContext("console.warn('to the test')", loud.ctx);
  assert.deepEqual(said, [['to the test']]);
  assert.deepEqual(loud.logs, []);
});

// ---------- R1: Replay

const GONE = { ok: false, status: 404 };
test('R1. toEnd and replay: a finished film whose session is gone replays from the film\'s 0:00 with a new session', async () => {
  let probe = { ok: true, status: 200 };
  const t = harness.player({ position: 600, session: answering, info: { mode: 'transcode', duration: 700 },
    intervals: (fn) => fn.toString().includes('probeSession'), playlist: (url) => (url.includes('/s0/') ? probe : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd();
  assert.equal(t.video().currentTime, 100, '700 s film from 10:00: this load\'s end is at 100 s');
  assert.ok(t.video().ended && t.video().paused);
  probe = GONE;
  await t.advance(31_000);
  assert.equal(t.requests.length, 1, 'nothing at the end (U8-4)');
  await t.replay();
  assert.equal(t.requests.length, 2, 'Replay starts a session');
  assert.equal(t.start(t.requests[1]), 0, 'the film\'s 0:00 (day 10, the owner: before, where this load began, 600)');
});

test('R1. replay on a film whose session still runs: the element replays from its own session', async () => {
  const t = harness.player({ session: answering, info: { mode: 'transcode', duration: 30 },
    intervals: (fn) => fn.toString().includes('probeSession') });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd();
  await t.advance(31_000);
  await t.replay();
  assert.equal(t.requests.length, 1);
});

// ---------- S1: the step down to Lower

test('S1. stepDown: 700 kbit/s for a 2.2 Mbit/s film: Auto asks for the lower quality where the picture waits', async () => {
  const t = await converted({ watchdog: true });
  const r = await t.stepDown({ kbps: 700 });
  assert.ok(r.request, `a quality=low ask within 5 minutes (${r.fragments} fragments, ${r.seconds} s)`);
  assert.equal(t.start(r.request), 600 + r.at, 'at the spot the picture waits');
  assert.ok(r.fragments >= 2 && r.seconds > 15 && r.seconds < 60, JSON.stringify(r));
  assert.equal(t.note(), STEPPING);
  await t.answer();
  await t.plays(0);
  assert.equal(t.note(), STEPPED);
  assert.deepEqual(choices(t.menu('Quality')).map((i) => i.checked), [true, false], 'still Auto: the viewer chose nothing');
  assert.ok(t.buttons().some((b) => /^Quality: Auto, playing lower/.test(b)), t.buttons().join(' · '));
});

test('S1. stepDown: a link fast enough never steps down; and it says when the watchdog is off', async () => {
  const t = await converted({ watchdog: true });
  const r = await t.stepDown({ kbps: 8000, within: 120_000 });
  assert.equal(r.request, null);
  assert.ok(r.fragments > 20, `${r.fragments} fragments in 2 minutes`);
  const off = await converted();
  await assert.rejects(off.stepDown(), /needs player\(\{ watchdog: true \}\)/);
});

// ---------- H1: stopLoad / startLoad

test('H1. stopLoad cancels the fragment on its way and nothing loads until startLoad', async () => {
  const t = await converted();
  const c = t.client();
  const seen = [];
  c.on(t.Hls.Events.FRAG_LOADING, () => seen.push('loading'));
  const f = t.fragment({ start: 0, duration: 2, bytes: 550_000, kbps: 400 });
  await t.advance(2000);
  c.stopLoad();
  assert.equal(f.state, 'cancelled');
  assert.deepEqual(c.loads, { stops: 1, starts: 0, stopped: true, startAt: [] });
  const g = t.fragment({ start: 0, duration: 2 });
  assert.equal(g.state, 'stopped');
  await t.advance(20_000);
  assert.equal(g.attempts, 0);
  assert.deepEqual(seen, ['loading'], 'only the first one was asked for');
  c.startLoad(12);
  assert.deepEqual(c.loads.startAt, [12]);
  const h = t.fragment({ start: 0, duration: 2, bytes: 550_000, kbps: 8000 });
  await t.advance(1000);
  assert.equal(h.state, 'loaded');
});

test('H1. loadAhead: the buffer grows while hls.js loads, holds while it is stopped, and grows again', async () => {
  const t = await converted();
  const c = t.client();
  const a = await t.loadAhead(0, 30, { kbps: 2200 }); // 2 s fragments, 2 s each on the wire
  assert.ok(a >= 24 && a <= 30, `buffered to ${a}`);
  c.stopLoad();
  const b = await t.loadAhead(a, 30, { kbps: 2200 });
  assert.equal(b, a, 'stopped: nothing more');
  c.startLoad(-1);
  const d = await t.loadAhead(b, 10, { kbps: 2200 });
  assert.ok(d > b, `${d} > ${b}`);
  assert.equal(t.video().buffered.end(0), d);
});
