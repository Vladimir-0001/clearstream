'use strict';
// Day 16 tools (docs/SANDBOX.md "Day 16", 4): one fake page and one constants source for the player tests (the day-15
// review-fix teams' wishes: `lastElementChild` differed between the fake pages; the switch timings live in app.js and
// transcode.py and were copied into tests as numbers).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_tools.cjs
// P1  fakePage(): children and text are one thing; firstElementChild/lastElementChild/children follow append and
//     replaceChildren; h() drops null/undefined/false; a label set through lastElementChild is the button's text
// P2  app.js's own watchRailEnds on fakePage(): the observer watches the rail's real first and last cards
// P3  player() draws on fakePage()'s Element: t.Element is one, and h() in the player's context builds it
// C1  appConstants(): the numbers app.js runs with (each checked against its declaration evaluated in a vm)
// C2  constantsIn(): a name set twice, set to an expression or missing fails naming it
// C3  switchTimings(): every WARM_*/GAPLESS_* number, WARM_KEEP_SECONDS from app/transcode.py, the longest switch
//     (20.9 s) and the server's bound above it, as tests/test_d15_security.py holds them
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const APP = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');

// ---------- P: one fake page

test('P1. fakePage: children and text are one thing, and the element children follow every change', () => {
  const { h, $, elements, Element } = harness.fakePage();
  const label = h('span', { class: 'label' }, 'Get');
  const button = h('button', {}, h('svg'), null, false, undefined, label);
  assert.equal(button.childElementCount, 2, 'null, undefined and false are dropped, as app.js\'s h() does');
  assert.equal(button.firstElementChild.tag, 'svg');
  assert.equal(button.lastElementChild, label);
  button.lastElementChild.textContent = 'Starting…'; // app.js's Get button: btn.lastElementChild.textContent = busy
  assert.equal(button.textContent, 'Starting…');
  button.append('!', h('i'));
  assert.equal(button.lastElementChild.tag, 'i', 'append moves lastElementChild; text is not an element');
  assert.equal(button.lastChild.tag, 'i');
  button.replaceChildren('only text');
  assert.equal(button.lastElementChild, null);
  assert.equal(button.firstElementChild, null);
  assert.equal(button.textContent, 'only text');
  assert.equal($('#a'), $('#a'), 'one node per selector');
  assert.ok(elements.includes(label) && label instanceof Element);
  assert.equal(button.querySelector('.label'), null, 'gone with replaceChildren');
});

test('P2. app.js\'s watchRailEnds on fakePage(): the observer watches the rail\'s real first and last cards, and a new last card', () => {
  const { h } = harness.fakePage();
  const observers = [];
  class IO {
    constructor(cb, opts) { this.cb = cb; this.opts = opts; this.targets = new Set(); observers.push(this); }
    observe(el) { this.targets.add(el); }
    disconnect() { this.targets.clear(); }
  }
  let mutate;
  class MO { constructor(cb) { mutate = cb; } observe() {} }
  const ctx = vm.createContext({ IntersectionObserver: IO, MutationObserver: MO });
  vm.runInContext(harness.between('function watchRailEnds(', '// Horizontal rail with scroll-snap'), ctx);
  const cards = [1, 2, 3].map((n) => h('article', { 'data-n': n }));
  const rail = h('div', { class: 'rail' }, ...cards);
  ctx.watchRailEnds(rail, { hidden: false }, { hidden: false });
  assert.deepEqual([...observers[0].targets], [cards[0], cards[2]]);
  const more = h('article', { 'data-n': 4 });
  rail.append(more);
  mutate();
  assert.deepEqual([...observers[0].targets], [cards[0], more], 'the new last card is watched');
});

test('P3. player() draws on fakePage()\'s Element: the dialog\'s nodes and h() in the player\'s context are one class', async () => {
  const t = harness.player();
  await t.open();
  const made = t.ctx.h('div', {}, t.ctx.h('b'));
  assert.ok(made instanceof t.Element && made.lastElementChild instanceof t.Element);
  assert.ok(t.video() instanceof t.Element, 'the player\'s video is one too');
  assert.ok(t.elements.includes(made));
});

// ---------- C: one constants source

test('C1. appConstants: the numbers app.js runs with, each the same as its declaration evaluated', () => {
  const names = ['WARM_MAX_MS', 'WARM_LOOK_MS', 'GAPLESS_NEAR', 'GAPLESS_INTO', 'GAPLESS_BYTES_MS', 'GAPLESS_EDGE_MS'];
  const got = harness.appConstants(...names);
  for (const name of names) {
    const line = APP.split('\n').find((l) => new RegExp(`^\\s*const .*\\b${name} = `).test(l));
    assert.ok(line, `app.js declares ${name} with const`);
    const ctx = vm.createContext({});
    vm.runInContext(line.replace(/^\s*const /, 'var '), ctx);
    assert.equal(got[name], ctx[name], name);
    assert.equal(typeof got[name], 'number');
  }
  assert.equal(got.GAPLESS_NEAR, 0.4); // (today's values; C3 checks the arithmetic, not these)
});

test('C2. constantsIn: a name set twice, set to an expression or missing fails naming it', () => {
  assert.deepEqual(harness.constantsIn('const A = 1, B_MS = 2_500;\nconst C = -0.5;', ['A', 'B_MS', 'C']),
    { A: 1, B_MS: 2500, C: -0.5 });
  assert.throws(() => harness.constantsIn('const A = 1;\nlet A = 2;', ['A']), /sets A once.*found 2/);
  assert.throws(() => harness.constantsIn('const A = 2 * B;', ['A']), /sets A once, to a plain number \(found 0\)/);
  assert.throws(() => harness.constantsIn('const AB = 1;', ['B']), /found 0/, 'whole names only');
  assert.throws(() => harness.appConstants('NO_SUCH_CONSTANT'), /NO_SUCH_CONSTANT/);
});

test('C3. switchTimings: the WARM_*/GAPLESS_* numbers, WARM_KEEP_SECONDS from transcode.py, and the longest switch below it', () => {
  const s = harness.switchTimings();
  for (const name of ['WARM_MAX_MS', 'WARM_LOOK_MS', 'WARM_AHEAD', 'WARM_PROBE', 'GAPLESS_NEAR', 'GAPLESS_FAR',
    'GAPLESS_COVER', 'GAPLESS_FRAGS', 'GAPLESS_INTO', 'GAPLESS_BYTES_MS', 'GAPLESS_EDGE_MS', 'GAPLESS_STILL_MS',
    'GAPLESS_SPIN_MS', 'GAPLESS_KEEP_MS']) assert.equal(typeof s[name], 'number', name);
  const py = fs.readFileSync(path.join(__dirname, '..', 'app', 'transcode.py'), 'utf8');
  assert.equal(s.WARM_KEEP_SECONDS, Number(/^WARM_KEEP_SECONDS = ([\d.]+)/m.exec(py)[1]));
  assert.equal(s.longestSwitchMs, s.WARM_MAX_MS + s.GAPLESS_BYTES_MS + s.WARM_LOOK_MS + s.GAPLESS_EDGE_MS + 100);
  // tests/test_d15_security.py: 20.9 s today, and the server keeps the old session at least 5 s longer.
  assert.equal(s.longestSwitchMs, 20900);
  assert.ok(s.longestSwitchMs + 5000 <= s.WARM_KEEP_SECONDS * 1000);
});
