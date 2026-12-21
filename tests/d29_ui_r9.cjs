'use strict';
// Day 29, UI round 9 (docs/UI.md "Day 29: round 9, the first launch"). The owner: "notice each have a lovely loading
// animation on first launch" (Netflix's and Prime's, on their iPhone).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_ui_r9.cjs
// D29_APP / D29_HTML / D29_CSS / D29_BOOT: another app.js / index.html / styles.css / boot.js (the code before).
// O  the launch plays once a session: boot.js marks a start in the same session warm, and a warm start shows it still
// R  it leaves when the session check answers: a fade, then the splash is gone (and a cold relaunch over the
//    remembered Home: tests/d17_relaunch.cjs R9)
// M  reduced motion: the global rule stills the sweep and the fade (a static logo, gone at once); transform and opacity
// S  the skeleton Home is in the real rows' sizes and leaves as soon as a shelf arrives
// Z  Switch account: the picked picture grows first; never under reduced motion, and nothing waits when it doesn't
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.env.D29_APP || 'app/static/app.js', 'utf8');
const html = fs.readFileSync(process.env.D29_HTML || 'app/static/index.html', 'utf8');
const css = fs.readFileSync(process.env.D29_CSS || 'app/static/styles.css', 'utf8');
const base = fs.readFileSync('app/static/base.css', 'utf8');
const boot = fs.readFileSync(process.env.D29_BOOT || 'app/static/boot.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  return source.slice(at, source.indexOf(to, at) + to.length);
};
const rule = (selector) => {
  const m = new RegExp(`\\n${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`).exec(css);
  return m ? m[1] : '';
};

function start(storage) {
  const classes = new Set();
  const ctx = vm.createContext({ sessionStorage: storage, location: { hash: '' }, URLSearchParams,
    fetch: () => ({ catch() {} }), window: {}, document: { documentElement: { classList: { add: (c) => classes.add(c) } } } });
  vm.runInContext(boot, ctx);
  return classes.has('warm');
}

test('O. the launch plays once a session: a second start in it is warm, and a warm start shows the splash still', () => {
  const session = {};
  assert.equal(start(session), false, 'the first start plays it');
  assert.equal(start(session), true, 'before: every reload replayed it (there was nothing to replay)');
  // Storage off (a private window): a cold start each time, never an error.
  const off = new Proxy({}, { get() { throw new Error('off'); }, set() { throw new Error('off'); } });
  assert.equal(start(off), false);
  assert.match(css, /\n\.warm \.boot-mark::after,\n\.warm \.boot::before \{\n\s+animation:none;/, 'warm: still');
});

test('R. the splash leaves when the session check answers: it fades (is-done), then is removed', () => {
  const timers = [], el = { classes: new Set(), removed: false };
  el.classList = { add: (c) => el.classes.add(c) };
  el.remove = () => { el.removed = true; };
  const ctx = vm.createContext({ $: (s) => (s === '#boot' ? el : null), setTimeout: (fn, ms) => timers.push({ fn, ms }) });
  vm.runInContext(`${between('function launchDone(', '\n}\n')}this.launchDone = launchDone;`, ctx);
  ctx.launchDone();
  assert.ok(el.classes.has('is-done'), 'before: removed at once, no fade');
  assert.equal(el.removed, false);
  assert.deepEqual(timers.map((t) => t.ms), [350], 'the 0.3 s fade, then gone');
  timers[0].fn();
  assert.ok(el.removed);
  assert.match(between('function setChrome(', '\n}\n'), /launchDone\(\);/, 'at the session check\'s answer');
  assert.match(rule('.boot.is-done'), /opacity:0;\n\s+transition:opacity 0\.3s;\n\s+pointer-events:none;/,
    'a tap during the fade reaches the page (tests/d27_slow_catalog.cjs\'s search click hit the fading splash)');
});

test('M. the launch moves by transform and opacity only, and reduced motion stills it (a static logo, gone at once)', () => {
  assert.match(html, /<span class="boot-mark"><svg class="boot-wordmark" aria-hidden="true"><use href="#i-wordmark" \/><\/svg><\/span>/,
    'inline: the sprite\'s wordmark, no request');
  assert.match(rule('.boot-mark::after'), /mix-blend-mode:overlay;\n\s+transform:translateX\(-100%\);\n\s+animation:boot-shine 1\.1s/);
  assert.match(css, /\n\.boot::before \{\n\s+background:radial-gradient[^}]*animation:boot-bloom 1\.2s both;/);
  assert.match(css, /@keyframes boot-shine \{\n\s+to \{\n\s+transform:translateX\(100%\);\n\s+\}\n\}/);
  assert.match(css, /@keyframes boot-bloom \{\n\s+from \{\n\s+opacity:0;\n\s+\}\n\}/);
  assert.match(base, /@media \(prefers-reduced-motion: reduce\) \{\n\s+\*,\n\s+\*::before,\n\s+\*::after \{\n\s+animation-duration: 0\.01ms !important;/,
    'the band jumps to its end (off the letters) and the fade is instant');
});

test('S. the skeleton Home is in the real rows\' sizes and leaves as soon as a shelf arrives', () => {
  const sk = /<div class="home-sk" aria-hidden="true">(.*)<\/div>\n/.exec(html);
  assert.ok(sk, 'before: only the hero had a skeleton; the rows were empty until they arrived');
  // The real rails' own classes, so their own sizes on every screen: a wide row (Continue watching's), a poster row.
  assert.match(sk[1], /<div class="rail-wrap"><div class="rail rail-wide">(<div class="sk"><\/div>){3}<\/div><\/div>/);
  assert.match(sk[1], /<div class="rail-wrap"><div class="rail">(<div class="sk"><\/div>){4}<\/div><\/div>/);
  assert.match(rule('.home-sk .sk'), /aspect-ratio:2 \/ 3;/, 'a poster\'s shape');
  assert.match(rule('.home-sk .rail-wide .sk'), /aspect-ratio:16 \/ 9;/, 'a Continue card\'s shape');
  assert.match(css, /\n\.home-rows:has\(#home-shelves > \*, #continue-shelf > \*\) \.home-sk \{\n\s+display:none;/);
});

function switcher(reduce) {
  const calls = [], picked = new Set();
  const row = { av: { classList: { add: (c) => picked.add(c) } } };
  const timers = [];
  // Day 32: a tap is the server's switch (one request, no sign-out, no password), then the page enters as the account.
  const ctx = vm.createContext({ $: (s, root) => (root === row && s === '.av' ? row.av : { value: '', focus() {} }),
    matchMedia: () => ({ matches: reduce }), closeMenu: () => calls.push('close'), AbortSignal, // round 9 of #625 (authApi)
    state: { accounts: [{ username: 'ana', asks: false }] },
    api: async (path, o) => { calls.push(`switch ${o.json.username}`); return { username: o.json.username }; },
    history: { replaceState() {} }, location: { pathname: '/' }, toast() {}, refreshSession: async () => {}, identitySeq: 0, sessionGeneration: 0, localOp: 0, checking: 0, heard() {}, ownsPage: () => true, opLost() {}, // day 32 r5-r7 (#641, #648): tickets as authApi sends
    forgetResumeCheckpoints() {}, announceSwitch() {}, showAuth: () => calls.push('auth'), setIdentity: () => calls.push('identity'), enterApp: () => calls.push('enter'),
    setTimeout: (fn, ms) => { timers.push(ms); fn(); } });
  vm.runInContext(between('function authApi(', '// One controller per rendered page'), ctx); // round 8: the switch goes through it
  vm.runInContext(`${between('async function switchAccount(', '\n}\n')}this.switchAccount = switchAccount;`, ctx);
  return { ctx, row, calls, picked, timers };
}

test('Z. Switch account: the picked picture grows into place first; never under reduced motion', async () => {
  const s = switcher(false);
  await s.ctx.switchAccount('ana', s.row);
  assert.ok(s.picked.has('is-picked'), 'before: the sheet closed at once');
  assert.deepEqual(s.timers, [320]);
  assert.deepEqual(s.calls, ['close', 'switch ana', 'auth', 'identity', 'enter'], 'then the switch itself, no sign-out');
  const r = switcher(true);
  await r.ctx.switchAccount('ana', r.row);
  assert.equal(r.picked.size, 0, 'reduced motion: no zoom');
  assert.deepEqual(r.timers, [], 'and nothing waits');
  assert.match(rule('.av.is-picked'), /transform:translateY\(-70px\) scale\(1\.4\);\n\s+transition:transform 0\.32s/);
});

// Desk review (#334): on a cold relaunch over the remembered Home (d17 R9's 1.2 s), the splash sat under the rows (z 1,
// later in the page), the top bar and the dock (z 40): Home looked half-loaded under it. Fails before (z-index:1).
test('Q. the splash is drawn above the remembered Home, the top bar and the dock, and under the reach note', () => {
  const z = (block) => Number((/z-index:\s*(\d+)/.exec(block) || [])[1]);
  const boot = z(rule('.boot'));
  assert.ok(boot > z(rule('.appbar')), `.boot ${boot} above .appbar`);
  assert.ok(boot > z(rule('.page.home-rows')), `.boot ${boot} above the rows`);
  const tab = /\.tabbar \{[^}]*z-index:\s*(\d+)/.exec(css);
  assert.ok(tab && boot > Number(tab[1]), `.boot ${boot} above the phone dock`);
  const reach = /\.reach-note \{[^}]*z-index:\s*(\d+)/.exec(css);
  assert.ok(reach && boot < Number(reach[1]), `.boot ${boot} under the reach note (its Try again)`);
});
