// Day 3, sessions (docs/PLAY-NOW.md "Day 3: screens", U6): Play's wait line once a second copy races a slow one, on
// the real pressPlay with a virtual clock (the harness of tests/gp_stuck.cjs). Run: node --test tests/d3_sessions_wait.cjs
// The user team saw "Quality not stated · 150 KB/s · 37% of the opening · copy 1 of 3": copy 2's quality beside copy
// 1's speed and progress, and nothing said a second copy had started. The line now follows one copy, and says so.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync(process.env.PLAYNOW_SOURCE || 'app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));
const MB = 1024 * 1024, KB = 1024;

const hashOf = url => ({ 'tok-1': 'a', 'tok-2': 'b', 'tok-3': 'c' }[url] ?? 'f').repeat(40);
const LABELS = { 1: 'Full HD 1080p', 2: 'Quality not stated', 3: 'HD 720p' };
const release = n => ({ title: `Film.2021.GRP${n}`, provider: 'catalog_index', torrent_url: `tok-${n}`, availability: { level: 'good' }, member_label: LABELS[n] });
const choices = (...ns) => ({ complete: true, sources: 1, errors: [], choices: ns.map((n, i) => ({ recommended: i === 0, release: release(n), alternates: [] })) });
const opening = head => ({ media: { id: 9, size: 4096 * MB, kind: 'video' }, fraction: head / (4096 * MB), need_bytes: 24 * MB, ready: head >= 24 * MB,
  opening: Math.min(100, Math.floor(head * 100 / (24 * MB))) }); // the server's share (day 28, partial.opening_share)
// A copy downloading at `speed` B/s from its start.
const moving = (digest, age, speed) => ({ hash: digest, name: 'Film (2021)', size: 4096 * MB, phase: 'downloading', label: 'Downloading',
  progress: age * speed / (4096 * MB), dlspeed: speed, seeds: 3, stream: opening(age * speed),
  wait: { stage: 'downloading', metadata: true, connected: true, age, dead: null, dead_after: 20 } });

function setup(server) {
  let clock = 0, limit = Infinity;
  const later = clockLimit();
  const timeline = [], made = [], added = new Map();
  const node = (tag = 'div', props = {}, ...children) => {
    const n = { tag, props, children, hidden: !!props?.hidden, handlers: {}, classList: { add() {}, remove() {} },
      replaceChildren(...c) { this.children = c; }, addEventListener(k, fn) { this.handlers[k] = fn; }, after() {} };
    let text = children.length === 1 && typeof children[0] === 'string' ? children[0] : '';
    Object.defineProperty(n, 'textContent', { get: () => text, set: v => { text = v; } });
    made.push(n);
    return n;
  };
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const shown = () => {
    const caption = made.find(n => n.props?.role === 'status' && n.props?.class === 'prep-caption');
    const detail = made.find(n => n.props?.class === 'prep-detail');
    return { at: clock, step: caption?.textContent ?? '', detail: detail && !detail.hidden ? detail.textContent : '' };
  };
  const context = vm.createContext({
    URLSearchParams, URL, console: { warn() {} }, navigator: {}, state: { username: 'ana', admin: false, sheet }, responses: new Map(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    fmtSpeed: n => `${Math.round(n / 1024)} KB/s`, releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    localStorage: { getItem: () => '1', setItem() {} }, toast() {}, presentPlayer: d => d.showModal(),
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {}, epShort: () => '',
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    localFor: () => null, downloadFor: avail => avail?.downloads.find(d => d.phase !== 'ready') ?? null,
    openPlayer() {},
    api: async (path, opts = {}) => {
      if (path.includes('/releases/')) return choices(1, 2, 3);
      if (path === '/api/torrents/from-result') {
        clock += 100;
        const digest = hashOf(opts.json.torrent_url);
        added.set(digest, clock);
        return { info_hash: digest, joined: false };
      }
      return null;
    },
    refreshAvailability: async s => {
      if (clock > limit) dialog.open = false; // the viewer closes the player
      clock += 50;
      s.avail = { local: [], downloads: server({ clock, added, age: d => Math.round((clock - added.get(d)) / 1000) }) };
      timeline.push(shown());
    },
  });
  vm.runInContext(block, context);
  return { timeline, play: async (ms) => { limit = ms; await context.pressPlay(sheet, null, null); } };
}

// Day 27 (user team F4, docs/GET-AND-PLAY.md "Day 27: the wait's words"): the line said "copy 1 of 3 · copy 2 of 3
// started alongside (copy 1 is slow, 150 KB/s)" for 3 minutes, with no time estimate. Now "2 copies at once" while they
// race (the step said why when copy 2 started), and how long the opening takes at the lead copy's speed.
const left = (detail) => {
  const pct = +detail.match(/(\d+)% of the opening/)[1], speed = +detail.match(/(\d+) KB\/s/)[1] * KB;
  return (24 * MB * (1 - pct / 100)) / speed; // the opening still to come at this speed, in seconds
};

test('U6: the line follows the slow copy 1 (its own quality), says two copies are coming, and how long', async () => {
  // Copy 1 crawls at 150 KB/s; copy 2 (started alongside at 45 s) gets nothing yet: copy 1 leads.
  const t = setup(({ added, age }) => [...added.keys()].map(d => moving(d, age(d), d === 'a'.repeat(40) ? 150 * KB : 0)));
  await t.play(80000);
  const late = t.timeline.filter(x => x.at > 50000 && x.step === 'Downloading the start…').at(-1);
  assert.ok(late, JSON.stringify(t.timeline.slice(-3)));
  // Before: "Quality not stated · … · 150 KB/s · …% of the opening · copy 1 of 3" (copy 2's quality, copy 1's progress).
  // Review n2: the estimate is the opening's ("the rest in about 85 s"), not the whole wait's.
  const [, eta] = late.detail.match(/^Full HD 1080p · .*150 KB\/s · \d+% of the opening, the rest in about (\d+) s · 2 copies at once$/) ?? [];
  assert.ok(eta, late.detail);
  assert.ok(Math.abs(eta - left(late.detail)) <= 3, `${eta} s against ${left(late.detail)} s`); // a whole percent's worth
  assert.ok(!t.timeline.some(x => x.at > 46000 && x.step === 'Downloading the start…' && x.detail.startsWith('Quality not stated · ') && /copy 1 of 3/.test(x.detail)));
  assert.ok(!t.timeline.some(x => /started alongside|is slow, /.test(x.detail)), 'the detail line talks plumbing again');
});

test('U6: once copy 2 leads, the line is copy 2\'s throughout, with its own estimate', async () => {
  // Copy 2 gets 300 KB/s, copy 1 still crawls at 150 KB/s: copy 2 leads.
  const t = setup(({ added, age }) => [...added.keys()].map(d => moving(d, age(d), d === 'a'.repeat(40) ? 150 * KB : 300 * KB)));
  await t.play(80000);
  const late = t.timeline.filter(x => x.at > 50000 && x.step === 'Downloading the start…').at(-1);
  assert.match(late.detail, /^Quality not stated · .*300 KB\/s · \d+% of the opening, the rest in about \d+ s · 2 copies at once$/);
});

test('U6: one copy alone says no copies, only its estimate', async () => {
  const t = setup(({ added, age }) => [...added.keys()].map(d => moving(d, age(d), 2 * MB)));
  await t.play(8000);
  const late = t.timeline.filter(x => x.step === 'Downloading the start…').at(-1);
  assert.match(late.detail, /^Full HD 1080p · .*2048 KB\/s · \d+% of the opening, the rest in about \d+ s$/);
});

test('F4: nothing arriving this second gives no estimate', async () => {
  const t = setup(({ added, age }) => [...added.keys()].map(d => ({ ...moving(d, age(d), 0), stream: opening(4 * MB) })));
  await t.play(8000);
  const late = t.timeline.filter(x => x.step === 'Downloading the start…').at(-1);
  assert.ok(late && !/the rest in/.test(late.detail), late?.detail);
});
