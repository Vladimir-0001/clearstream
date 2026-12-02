// The per-test clock limit of the Play harnesses (tests/virtual_clock.js, docs/SANDBOX.md "Test helpers"): a wait
// that never ends fails its test with a clear message instead of hanging node's test runner. Run:
// node --test tests/virtual_clock.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { clockLimit } = require('./virtual_clock.js');

const HELPER = path.join(__dirname, 'virtual_clock.js');
const APP = path.resolve(__dirname, '..', 'app', 'static', 'app.js');

// Runs `body` as a test file of its own in a child `node --test` (a hang there must not hang this file).
function runFile(body) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'vclock-'));
  try {
    const file = path.join(dir, 'case.cjs');
    fs.writeFileSync(file, body);
    const env = { ...process.env };
    delete env.NODE_TEST_CONTEXT; // else the child thinks it is a file of this run and runs nothing
    const t0 = Date.now();
    const out = spawnSync(process.execPath, ['--test', '--test-reporter=spec', file], { encoding: 'utf8', timeout: 60000, env });
    return { ...out, seconds: (Date.now() - t0) / 1000, text: `${out.stdout}${out.stderr}` };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test('under the limit the timers run in order, as before', async () => {
  let clock = 0;
  const later = clockLimit(10);
  const ran = [];
  const sleep = ms => new Promise(resolve => { clock += ms; later(resolve, clock); });
  for (const ms of [1000, 2000, 3000]) { await sleep(ms); ran.push(clock); }
  assert.deepEqual(ran, [1000, 3000, 6000]);
});

test('Play waiting forever on a copy that crawls fails with the clock message, and the next test still runs', () => {
  // The press_play harness's "at most two copies" case without the viewer ever closing the player: before the limit
  // this spun at 100% CPU until killed (2026-11-21: `timeout 30` killed it with no output).
  const out = runFile(`
const { test } = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require(${JSON.stringify(HELPER)});
const source = fs.readFileSync(${JSON.stringify(APP)}, 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\\nfunction renderTitle('));
const node = (tag = 'div', props = {}, ...children) => ({ tag, props, children, textContent: '', handlers: {},
  classList: { add() {}, remove() {} }, replaceChildren(...c) { this.children = c; }, addEventListener(k, fn) { this.handlers[k] = fn; } });
test('a wait that never ends', async () => {
  let clock = 0;
  const later = clockLimit(600);
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const release = t => ({ title: t, provider: 'p', torrent_url: 'tok-' + t, availability: { level: 'good' } });
  const context = vm.createContext({
    state: { username: 'ana', sheet }, URLSearchParams, URL, navigator: {}, toast() {}, console: { warn() {} },
    presentPlayer: d => d.showModal(), document: { hidden: false, body: { append() {} } },
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    localStorage: { getItem: () => '1', setItem() {} }, responses: new Map(), releaseUrl: () => '/r?',
    epShort: () => '', fmtSpeed: n => n + ' B/s', h: node, icon: () => node(), $: sel => nodes[sel] ?? null,
    stopCardPreview() {}, openPlayer() {}, localFor: () => null, downloadFor: a => a?.downloads[0] ?? null,
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    refreshAvailability: async s => { s.avail = { local: [], downloads: [...s.tracked].map(h => ({ hash: h, phase: 'downloading',
      progress: 0.01, dlspeed: 8192, stream: { ready: false }, wait: { stage: 'downloading', connected: true, age: 1 } })) }; },
    api: async (p, o = {}) => p.includes('/r?') || p.includes('/releases/')
      ? { complete: true, sources: 1, choices: [{ recommended: true, release: release('A'), alternates: [release('B')] }] }
      : p === '/api/torrents/from-result' ? { info_hash: (o.json.torrent_url === 'tok-A' ? 'a' : 'b').repeat(40) } : null,
  });
  vm.runInContext(block, context);
  await context.pressPlay(sheet, null, null);
});
test('the next test', () => {});
`);
  assert.notEqual(out.status, 0, out.text);
  assert.equal(out.signal, null, `the child hung until killed:\n${out.text}`);
  assert.match(out.text, /virtual clock passed 600 s without the test finishing: a wait never ended/);
  assert.match(out.text, /✔ the next test/);
  assert.match(out.text, /✖ a wait that never ends/);
  assert.ok(out.seconds < 30, `took ${out.seconds} s`);
});

test('a loop of 0 ms waits, which never moves the clock, is stopped by the timer count', () => {
  const out = runFile(`
const { test } = require('node:test');
const { clockLimit } = require(${JSON.stringify(HELPER)});
test('spins', async () => {
  let clock = 0;
  const later = clockLimit(60, { timers: 5000 });
  for (;;) await new Promise(function tick(resolve) { later(resolve, clock); });
});
`);
  assert.equal(out.signal, null, out.text);
  assert.match(out.text, /virtual clock ran 5000 timers without the test finishing/);
});
