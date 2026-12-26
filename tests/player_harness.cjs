// The shared player harness itself (tests/player_harness.js; docs/SANDBOX.md "Day 4: the player harness").
// Run: node --test tests/player_harness.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

test('slices: each named cut is in app.js, and a marker that moved fails naming it', () => {
  for (const name of Object.keys(harness.SLICES)) assert.ok(harness.slice(name).length > 100, name);
  assert.match(harness.slice('openPlayer'), /^async function openPlayer\(/);
  assert.match(harness.slice('pressPlay'), /async function pressPlay\(/);
  assert.throws(() => harness.between('function nowhere(', 'x'), /app\.js has function nowhere\(/);
  assert.throws(() => harness.slice('nope'), /knows no slice nope/);
  // load() runs them in a context: pressPlay's block brings its helpers along.
  const ctx = harness.load(vm.createContext({}), 'pressPlay');
  assert.equal(typeof ctx.pressPlay, 'function');
  assert.equal(typeof ctx.playCandidates, 'function');
});

test('answer() answers what is asked so far; answerAll() keeps answering until nothing is pending', async () => {
  const t = harness.player();
  const ask = (n) => t.ctx.api(`/api/media/1/hls?start=${n}`);
  const chain = ask(0).then(() => ask(10)).then(() => ask(20)); // each answer asks for the next session
  assert.equal(t.pending().length, 1);
  assert.equal(await t.answer(), 1);
  assert.equal(t.requests.length, 2, 'the answer led to a second ask, still pending');
  assert.equal(await t.answerAll(), 2);
  await chain;
  assert.deepEqual(t.requests.map((r) => [t.start(r), r.answered]), [[0, true], [10, true], [20, true]]);
  assert.equal(t.pending().length, 0);
});

test('answerAll() fails, naming the loop, when every answer asks again', async () => {
  const t = harness.player();
  const forever = () => t.ctx.api('/api/media/1/hls?start=0').then(forever);
  forever();
  await assert.rejects(t.answerAll(10), /still asking after 10 rounds/);
});

test('sessions can be answered your way, or refused', async () => {
  const t = harness.player({ session: (r, i) => (i === 0 ? new Error('409 busy') : { session: 'x', playlist: '/p', start: 5 }) });
  const first = t.ctx.api('/api/media/1/hls?start=0').catch((e) => e.message);
  const second = t.ctx.api('/api/media/1/hls?start=0');
  await t.answer();
  assert.equal(await first, '409 busy');
  assert.equal((await second).start, 5);
});

test('advance() runs timers in due order with intervals; cancelled ones never run; step() runs all that wait', async () => {
  const t = harness.player({ intervals: () => true });
  const ran = [];
  t.ctx.setTimeout(function b() { ran.push(`b@${t.elapsed()}`); }, 2000);
  t.ctx.setTimeout(function a() { ran.push(`a@${t.elapsed()}`); }, 1000);
  const gone = t.ctx.setTimeout(function c() { ran.push('c'); }, 1500);
  t.ctx.clearTimeout(gone);
  const tick = t.ctx.setInterval(function i() { ran.push(`i@${t.elapsed()}`); }, 1500);
  await t.advance(3000);
  assert.deepEqual(ran, ['a@1000', 'i@1500', 'b@2000', 'i@3000']);
  t.ctx.clearInterval(tick);
  assert.equal(t.elapsed(), 3000);
  // The day-2 step: every waiting timer at once, the clock moved by the longest wait.
  const s = harness.player();
  const order = [];
  s.ctx.setTimeout(function late() { order.push('late'); }, 5000);
  s.ctx.setTimeout(function soon() { order.push('soon'); }, 10);
  s.ctx.setTimeout(function slowStart() { order.push('ignored'); }, 1); // in IGNORED: never run
  assert.equal(await s.step(), 2);
  assert.deepEqual(order.sort(), ['late', 'soon']);
  assert.equal(s.elapsed(), 5000);
});

test('a wait that never ends fails with the clock limit’s message instead of spinning (tests/virtual_clock.js)', () => {
  // In a child process: the limit throws from a real macrotask, which fails whichever test is running.
  const script = `
    const { test } = require('node:test');
    const harness = require(${JSON.stringify(path.join(__dirname, 'player_harness.js'))});
    test('endless', async () => {
      const t = harness.player({ intervals: () => true, limit: 60 });
      t.ctx.setInterval(function poll() {}, 1000);
      await t.advance(10 * 60 * 1000);
      await new Promise((r) => setTimeout(r, 50));
    });`;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-harness-'));
  const file = path.join(dir, 'endless.cjs');
  fs.writeFileSync(file, script);
  let out = '';
  try {
    // Without NODE_TEST_CONTEXT, or the child reports to this runner instead of printing.
    const env = { ...process.env };
    delete env.NODE_TEST_CONTEXT;
    execFileSync(process.execPath, ['--test', '--test-reporter=tap', file], { encoding: 'utf8', timeout: 30000, stdio: 'pipe', env });
  } catch (e) {
    out = `${e.stdout}${e.stderr}`;
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
  assert.match(out, /virtual clock passed 60 s without the test finishing: a wait never ended \(the last timer was poll\)/);
});

test('the real openPlayer runs in it: open, answer, play, a decode error, a repair (as d3_player_errors uses it)', async () => {
  const t = harness.player();
  await t.open();
  assert.equal(t.requests.length, 1);
  assert.match(t.requests[0].path, /^\/api\/media\/1\/hls\?/);
  await t.answer();
  assert.equal(t.client().source, '/api/media/hls/s0/index.m3u8', 'hls.js got the session’s playlist');
  await t.plays(12.5);
  await t.decodeError(); // #83: the same spot again first, in calm words
  assert.equal(t.requests.length, 2);
  assert.doesNotMatch(t.requests[1].path, /force=true/);
  assert.equal(t.start(t.requests[1]), 12.5);
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  await t.decodeError(); // it fails there again: the re-encode
  assert.equal(t.requests.length, 3);
  assert.match(t.requests[2].path, /force=true/);
  assert.equal(t.start(t.requests[2]), 12.5);
  assert.match(t.note(), /^This copy is damaged at 0:12\./);
});
