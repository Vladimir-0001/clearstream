// Play on a title that isn't downloaded: what the wait says, how the lookup asks, and the hand-off to the player
// (docs/PLAY-NOW.md "Client"). Run: node --test tests/playnow_status.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));
const MB = 1024 * 1024;

function load(extra = {}) {
  let clock = 0;
  const later = clockLimit();
  const calls = [];
  const context = vm.createContext({
    URLSearchParams, URL, console: { warn() {} }, navigator: {}, state: {}, responses: new Map(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    fmtSpeed: n => `${(n / MB).toFixed(1)} MB/s`, releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    ...extra,
  });
  vm.runInContext(block, context);
  return { context, calls, now: () => clock, advance: ms => (clock += ms) };
}
const row = (extra) => ({ hash: 'a'.repeat(40), phase: 'downloading', dlspeed: 3 * MB, seeds: 0, ...extra });
// `opening`: the server's share of what "ready" waits for (day 28, partial.opening_share), here of a 24 MB opening.
const stream = (head, size, ready = false) => ({ media: { id: 9, size }, fraction: head / size, ready, need_bytes: Math.min(size, 24 * MB),
  opening: ready ? 100 : Math.min(99, Math.floor(head * 100 / Math.min(size, 24 * MB))) });

test('the wait names its step: connecting, downloading the start with a percentage, starting', () => {
  const { context } = load();
  const say = (d, picked = 'Full HD 1080p') => JSON.parse(JSON.stringify(context.prepStatus(d, picked)));
  // Honest status (docs/PLAY-NOW.md): the add was answered, nothing more is known yet.
  assert.equal(say(null).step, 'Starting the download…');
  // The administrator's answer counts the people connected (`wait.peers`); a member's only says whether anyone is.
  const meta = { stage: 'metadata', connected: true, age: 4 };
  assert.deepEqual(say(row({ phase: 'preparing', wait: { ...meta, peers: 12 } })).words.filter(Boolean), ['Full HD 1080p', 'connected to 12 people', '4 s']);
  assert.deepEqual(say(row({ phase: 'preparing', wait: meta })).words.filter(Boolean), ['Full HD 1080p', 'connected to people sharing it', '4 s']);
  assert.equal(say(row({ phase: 'stalled', wait: { stage: 'stalled', connected: false } })).step, 'Nobody sharing this is connected right now…');
  // No stream yet (the library hasn't seen the file): the speed, no percentage.
  assert.deepEqual(say(row({ stream: null })).words.filter(Boolean), ['Full HD 1080p', '3.0 MB/s']);
  assert.equal(say(row({ stream: null })).step, 'Downloading the start…'); // (day 28: was "Downloading…")
  // The server's share of the opening (`opening`): 8 MB of a 24 MB opening is a third of it.
  const third = say(row({ stream: stream(8 * MB, 4096 * MB) }));
  assert.equal(third.step, 'Downloading the start…');
  assert.equal(third.pct, 33);
  // Day 27 (user team F4): and how long the rest of the opening takes at this speed: 16 MB at 3.0 MB/s.
  // Review n2: said of the opening, not of the whole wait.
  assert.deepEqual(third.words.filter(Boolean), ['Full HD 1080p', '3.0 MB/s', '33% of the opening, the rest in about 5 s']);
  assert.equal(say(row({ stream: stream(5 * MB, 10 * MB) })).pct, 50);
  // All of the opening but not ready: the player still needs pieces from the end (an index, an MKV's tags), so the
  // wait doesn't claim "Starting…" until the server says ready.
  assert.equal(say(row({ stream: stream(24 * MB, 4096 * MB) })).step, 'Getting the last pieces the player needs…');
  assert.equal(say(row({ stream: stream(1 * MB, 4096 * MB, true) })).step, 'Starting…');
  // The page shows the server's number, not its own share of `need_bytes` (round 5: as little as 8 MB once probed).
  assert.equal(say(row({ stream: { ...stream(4 * MB, 4096 * MB), need_bytes: 8 * MB, opening: 47 } })).pct, 47);
});

test('day 28 P0: no number until the server knows the opening, then the server\'s, which never goes back', () => {
  // The owner: "it shows from 1% to about 25% loading at the start, then it begins playing". Before, the page divided
  // what was in by `need_bytes`, 24 MB until the file's probe, which lowered it to 8 MB and Play started at once.
  const { context } = load();
  const shown = new Map();
  const say = (s, extra) => JSON.parse(JSON.stringify(context.prepStatus(row({ stream: s, ...extra }), 'Full HD 1080p', { shown })));
  const unsettled = { media: { id: 9, size: 4096 * MB }, fraction: 6 * MB / (4096 * MB), need_bytes: 24 * MB, ready: false, opening: null };
  const before = say(unsettled);
  assert.equal(before.step, 'Downloading the start…');
  assert.equal(before.pct, undefined, 'no meter (the spinner turns), never 25% of a stand-in');
  assert.deepEqual(before.words.filter(Boolean), ['Full HD 1080p', '3.0 MB/s']);
  // The probe lowered the opening to 8 MB: 7 of the 8 MB are in, and the server says 87.
  const near = say({ ...unsettled, fraction: 7 * MB / (4096 * MB), need_bytes: 8 * MB, opening: 87 });
  assert.equal(near.pct, 87);
  assert.match(near.words.filter(Boolean).join(' · '), / · 87% of the opening, the rest in about 1 s$/);
  // The download slowed and the opening grew back to 24 MB (partial.start_bytes): the page holds 87, never goes back.
  assert.equal(say({ ...unsettled, fraction: 8 * MB / (4096 * MB), opening: 33 }).pct, 87);
  assert.equal(say({ ...unsettled, opening: 40 }, { hash: 'b'.repeat(40) }).pct, 40, 'another copy has its own');
  assert.equal(say({ ...unsettled, ready: true, opening: 100 }).pct, 100);
});

test('the status line is polite and changes only when the step does; the percentage is not announced', async () => {
  let clock = 0, writes = 0, polls = 0;
  const news = []; // the detail line's own announcer (day 3, player errors U7): its news, not every percent
  const later = clockLimit();
  const made = [];
  const node = (tag = 'div', props = {}, ...children) => {
    const n = { tag, props, children, handlers: {}, classList: { add() {}, remove() {} },
      replaceChildren(...c) { this.children = c; }, addEventListener(k, fn) { this.handlers[k] = fn; } };
    let text = children.length === 1 && typeof children[0] === 'string' ? children[0] : '';
    Object.defineProperty(n, 'textContent', { get: () => text, set: v => { if (props?.role === 'status' && props.class === 'prep-caption') writes++; else if (props?.role === 'status') news.push(v); text = v; } });
    made.push(n);
    return n;
  };
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const steps = [];
  const release = { title: 'A', provider: 'p', torrent_url: 'tok', availability: { level: 'good' }, member_label: 'HD' };
  const { context } = load({
    state: { username: 'ana', sheet }, document: { hidden: false, body: { append() {} } },
    localStorage: { getItem: () => '1', setItem() {} }, toast() {}, presentPlayer: d => d.showModal(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {}, epShort: () => '',
    localFor: () => null, downloadFor: () => null, openPlayer() {},
    api: async path => path.includes('/releases/') ? { complete: true, sources: 1, choices: [{ recommended: true, release, alternates: [] }] }
      : path === '/api/torrents/from-result' ? { info_hash: 'a'.repeat(40) } : null,
    refreshAvailability: async s => {
      polls++;
      // Six asks per step: connecting, then the opening at 10%, 20%, ... then ready.
      const head = Math.max(0, polls - 6) * 2.4 * MB;
      // While nobody is found the seconds count up in the detail line, never in the announced status line.
      const meta = row({ phase: 'preparing', wait: { stage: 'metadata', connected: false, peers: 0, age: polls } });
      s.avail = { local: [], downloads: [polls <= 6 ? meta : row({ stream: stream(head, 4096 * MB, head >= 24 * MB) })] };
      const caption = made.find(n => n.props?.role === 'status');
      steps.push(caption.textContent);
    },
  });
  await context.pressPlay(sheet, null, null);
  const caption = made.find(n => n.props?.role === 'status');
  const meter = made.find(n => n.tag === 'progress');
  assert.equal(caption.tag, 'p');
  assert.equal(meter.props['aria-label'], 'Downloading the start'); // a native progress bar: read on demand, not announced
  assert.ok(!meter.props.role && !meter.props['aria-live']);
  const distinct = steps.filter((s, i) => s !== steps[i - 1]);
  assert.deepEqual(distinct, ['Starting the download…', 'Looking for people sharing this…', 'Downloading the start…']);
  // "Asking your sources…" (built with it), then one write per change of step: never a write per percentage.
  assert.ok(writes <= distinct.length + 1, `${writes} writes for ${distinct.length} steps`);
  // The detail line is read at its news only: the opening in quarters, never each percentage or second.
  assert.ok(news.length >= 2 && news.length <= 8, `${news.length} detail announcements: ${news.join(' | ')}`);
  assert.ok(polls >= 15);
});

test('Play looks at what the server knows at once, then in short steps, and never asks in a busy loop', async () => {
  const asked = [];
  // A server that answers at once, unfinished and with nothing to start (the worst case for the loop).
  const t = load({ api: async path => { asked.push([t.now(), Number(new URL(path, 'http://x').searchParams.get('wait'))]); return { complete: false, choices: [] }; } });
  await t.context.releaseChoices({ kind: 'movie', id: 'tt1' }, null, { eager: true });
  const waits = asked.map(([, w]) => w);
  assert.equal(waits[0], 0);
  assert.ok(waits.slice(1, 5).every(w => w === 0.5), `${waits}`);
  assert.equal(waits.at(-1), 4);
  // Spaced by at least each step's wait, and bounded over the 25 s of patience.
  for (let i = 2; i < asked.length; i++) assert.ok(asked[i][0] - asked[i - 1][0] >= asked[i - 1][1] * 1000 - 1);
  assert.ok(asked.length <= 20, `${asked.length} asks`);
});

test('the title sheet’s own lookup keeps its old cadence: 1.5 s, then 4 s', async () => {
  const waits = [];
  const t = load({ api: async path => { waits.push(Number(new URL(path, 'http://x').searchParams.get('wait'))); t.advance(1000); return { complete: waits.length >= 3, choices: [] }; } });
  await t.context.releaseChoices({ kind: 'movie', id: 'tt1' }, null);
  assert.deepEqual(waits, [1.5, 4, 4]);
});

test('Play’s quick asks update the answer without redrawing the covered title sheet', async () => {
  const start = source.indexOf('// `quiet`: Play');
  const fn = source.slice(start, source.indexOf('\nfunction schedulePoll('));
  let drawn = 0;
  const sheet = { title: { kind: 'movie', id: 'tt1', title: 'Film' }, tracked: new Set(), avail: { local: [], downloads: [] }, listeners: new Set([() => drawn++]) };
  const context = vm.createContext({
    URLSearchParams, state: { sheet }, schedulePoll() {}, toast() {}, $: () => ({ hidden: false }),
    api: async () => ({ local: [], downloads: [] }),
  });
  vm.runInContext(fn, context);
  await context.refreshAvailability(sheet, { quiet: true });
  assert.equal(drawn, 0);
  await context.refreshAvailability(sheet);
  assert.equal(drawn, 1);
});

test('the player keeps the wait’s artwork until its first frame', () => {
  const open = source.slice(source.indexOf('async function openPlayer('), source.indexOf('const capabilities = document.createElement("video");'));
  assert.match(open, /art = null(, plan = null)?(, choose = null)?(, fresh = null)? \} = \{\}\)/); // `plan`: day 2, hand-off (tests/d2_handoff.cjs); `choose`: day 3; `fresh`: day 31
  assert.match(open, /art \? h\("img", \{ class: "prep-art", src: art/);
  const poster = source.slice(source.indexOf('if (item.kind === "video" && !info.downloading && item.has_poster)'), source.indexOf('const positiveDuration'));
  assert.match(poster, /else if \(item\.kind === "video" && art\) \{\s*el\.poster = art;/);
  assert.match(poster, /loadeddata", \(\) => el\.removeAttribute\("poster"\)/);
});
