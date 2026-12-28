// Get & play with stuck, queued, dead and slow copies (docs/PLAY-NOW.md "Stuck, queued and slow copies"): the user
// team's five findings on 2026-11-21, each replayed on pressPlay with a virtual clock. Run: node --test tests/gp_stuck.cjs
// PLAYNOW_SOURCE=<old app.js> runs the same scenarios on another build (the doc's "before" numbers).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync(process.env.PLAYNOW_SOURCE || 'app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));
const MB = 1024 * 1024;

const hashOf = url => ({ 'tok-1': 'a', 'tok-2': 'b', 'tok-3': 'c', 'tok-4': 'd' }[url] ?? 'f').repeat(40);
const release = n => ({ title: `Film.2021.1080p.WEB-DL-GRP${n}`, provider: 'catalog_index', torrent_url: `tok-${n}`, availability: { level: 'good' }, member_label: 'Full HD 1080p' });
const choices = (...ns) => ({ complete: true, sources: 1, errors: [], choices: ns.map((n, i) => ({ recommended: i === 0, release: release(n), alternates: [] })) });
// A row as watch.availability sends it (watch.wait_facts in `wait`).
const row = (digest, { phase = 'preparing', label = 'Getting file details', wait = {}, stream = null, dlspeed = 0, progress = 0, ...more } = {}) => ({
  hash: digest, name: 'Film (2021)', size: 4096 * MB, phase, label, progress, dlspeed, seeds: 0, stream,
  wait: { stage: 'metadata', metadata: false, connected: false, age: 0, dead: null, dead_after: 20, ...wait }, ...more });
const dead = (digest, age) => row(digest, { phase: 'error', label: 'Nobody is sharing this copy right now', wait: { age, dead: 'no_peers' } });
const opening = (head, ready = false) => ({ media: { id: 9, size: 4096 * MB, kind: 'video' }, fraction: head / (4096 * MB), need_bytes: 24 * MB, ready });
// A copy whose people connect at once and whose opening is in 8 s later.
const healthy = (digest, age) => age < 2 ? row(digest, { wait: { connected: true, age } })
  : row(digest, { phase: 'downloading', label: 'Downloading', dlspeed: 3 * MB, progress: 0.001, stream: opening((age - 2) * 3 * MB, age >= 10), wait: { stage: 'downloading', metadata: true, connected: true, age } });

function setup({ releases = choices(1, 2, 3), server, dl = null, joins = {}, rights = '1' }) {
  let clock = 0, limit = Infinity;
  const later = clockLimit();
  const calls = [], played = [], timeline = [], made = [], bodies = []; // bodies: the from-result asks' JSON
  const added = new Map();
  const node = (tag = 'div', props = {}, ...children) => {
    const n = { tag, props, children, hidden: !!props?.hidden, handlers: {}, classList: { add() {}, remove() {} },
      replaceChildren(...c) { this.children = c; }, addEventListener(k, fn) { this.handlers[k] = fn; } };
    let text = children.length === 1 && typeof children[0] === 'string' ? children[0] : '';
    Object.defineProperty(n, 'textContent', { get: () => text, set: v => { text = v; } });
    made.push(n);
    return n;
  };
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt1', title: { kind: 'movie', id: 'tt1', title: 'Film', episodes: [] }, avail: { local: [], downloads: dl ? [dl] : [] }, tracked: new Set() };
  const shown = () => {
    const caption = made.find(n => n.props?.role === 'status');
    const detail = made.find(n => n.props?.class === 'prep-detail');
    return { at: clock, step: caption?.textContent ?? '', detail: detail && !detail.hidden ? detail.textContent : '' };
  };
  const context = vm.createContext({
    URLSearchParams, URL, console: { warn() {} }, navigator: {}, state: { username: 'ana', admin: false, sheet }, responses: new Map(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    fmtSpeed: n => `${Math.round(n / 1024)} KB/s`, releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    localStorage: { getItem: () => rights, setItem() {} }, toast() {}, presentPlayer: d => d.showModal(),
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {}, epShort: () => '',
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    localFor: () => null, downloadFor: avail => avail?.downloads.find(d => d.phase !== 'ready') ?? null,
    openPlayer: item => { played.push([clock, item.id]); },
    api: async (path, opts = {}) => {
      calls.push([clock, `${opts.method ?? 'GET'} ${path}${opts.json?.torrent_url ? ` ${opts.json.torrent_url}` : ''}`]);
      if (path.includes('/releases/')) {
        timeline.push(shown()); // what the wait said while this look was asked
        return typeof releases === 'function' ? releases(clock) : releases;
      }
      if (path === '/api/torrents/from-result') {
        clock += 100;
        bodies.push(opts.json);
        const url = opts.json.torrent_url, digest = joins[url] ?? hashOf(url);
        if (!joins[url]) added.set(digest, clock);
        return { info_hash: digest, joined: !!joins[url] };
      }
      return null;
    },
    refreshAvailability: async s => {
      if (clock > limit) dialog.open = false; // the viewer closes the player
      clock += 50;
      s.avail = { local: [], downloads: [], ...server({ clock, added, calls, age: d => Math.round((clock - added.get(d)) / 1000) }) };
      timeline.push(shown());
    },
  });
  vm.runInContext(block, context);
  const play = async (ms = 400000) => {
    limit = ms;
    await context.pressPlay(sheet, null, null);
    timeline.push(shown());
  };
  const failed = () => {
    const body = nodes['#player-slot'].children[0]?.children.at(-1);
    return body?.children?.[0]?.tag === 'p' && body.children[0].props?.class === 'prep-caption' && !body.children[0].props.role
      ? { at: clock, text: [body.children[0].children[0], detail(body)].filter(Boolean).join(' '), caption: body.children[0].children[0],
        buttons: body.children.slice(1).filter(b => b.props?.class !== 'prep-more').map(b => b.children.at(-1)) } : null;
  };
  return { calls, played, timeline, added, bodies, play, failed, now: () => clock };
}
// Texts pass (batch 6): the caption is one short line; the reason sits behind "Details". Read both, as a person would.
const detail = (body) => body.children.find(k => k?.props?.class === 'prep-more')?.children?.[1]?.children?.[0] ?? '';
const named = (calls, re) => calls.filter(([, c]) => re.test(c));
const adds = calls => named(calls, /from-result/);
const touching = (calls, digest) => calls.filter(([, c]) => c.includes(`/api/torrents/${digest}/`) && !c.endsWith('/front'));

test('1. a download already here that nobody shares (Shōgun, 3 h): Play starts another copy at once and says why', async () => {
  const theirs = 's'.repeat(40);
  const t = setup({ dl: dead(theirs, 10800), server: ({ added, age }) => ({ downloads: [dead(theirs, 10800), ...[...added.keys()].map(d => healthy(d, age(d)))] }) });
  await t.play();
  assert.equal(t.timeline[0].step, 'The download already here isn’t working: nobody has been sharing it for 3 h. Looking for another copy…');
  const [[at]] = adds(t.calls);
  assert.ok(at < 1000, `the new copy was asked for at ${at} ms`);
  assert.equal(t.played.length, 1);
  assert.ok(t.played[0][0] < 15000, `played at ${t.played[0][0]} ms`);
  assert.deepEqual(touching(t.calls, theirs), [], 'someone else’s download is never paused, kept or cancelled');
});

test('1b. a download already here that dies while Play waits: the next copy starts, and it is left alone', async () => {
  const theirs = 't'.repeat(40);
  const theirRow = clock => clock < 20000 ? row(theirs, { wait: { age: 100 + Math.round(clock / 1000) } }) : dead(theirs, 100 + Math.round(clock / 1000));
  const t = setup({ dl: theirRow(0), server: ({ clock, added, age }) => ({ downloads: [theirRow(clock), ...[...added.keys()].map(d => healthy(d, age(d)))] }) });
  await t.play();
  const [[at]] = adds(t.calls);
  assert.ok(at >= 20000 && at < 22000, `${at}`);
  assert.ok(t.timeline.some(x => /^The download already here isn’t working: nobody has been sharing it for 2 min\. Trying copy 1 of 3…$/.test(x.step)), JSON.stringify(t.timeline.map(x => x.step)));
  assert.equal(t.played.length, 1);
  assert.deepEqual(touching(t.calls, theirs), []);
});

test('1c. a member’s add of that same dead download (opaque id, then its real hash) is not counted as a copy', async () => {
  const opaque = 'r' + '0'.repeat(23), real = 'e'.repeat(40);
  const t = setup({ dl: dead(opaque, 10800), joins: { 'tok-1': real },
    server: ({ added, age, calls }) => ({ downloads: [dead(opaque, 10800), ...(adds(calls).length ? [dead(real, 10800)] : []), ...[...added.keys()].map(d => healthy(d, age(d)))] }) });
  await t.play();
  assert.deepEqual(adds(t.calls).map(([, c]) => c.split(' ').pop()), ['tok-1', 'tok-2']);
  assert.equal(t.played.length, 1);
  assert.ok(!t.timeline.some(x => /Copy 1 didn’t work/.test(x.step)), 'the same download is never blamed twice');
});

test('2. Play on a queued download (Planet Earth II, "Waiting to start") moves it to the front of the queue', async () => {
  const q = 'q'.repeat(40);
  let fronted = null;
  const t = setup({ dl: row(q, { phase: 'queued', label: 'Waiting to start', wait: { stage: 'queued', queue: 4, age: 600 } }),
    server: ({ clock, calls }) => {
      fronted ??= named(calls, /\/front$/).length ? clock : null;
      const age = fronted === null ? 0 : (clock - fronted) / 1000;
      return { downloads: [fronted === null ? row(q, { phase: 'queued', label: 'Waiting to start', wait: { stage: 'queued', queue: 4, age: 600 } })
        : { ...healthy(q, age), hash: q }] };
    } });
  await t.play(120000);
  assert.deepEqual(named(t.calls, /\/front$/).map(([, c]) => c), [`POST /api/torrents/${q}/front`]);
  assert.ok(t.timeline.some(x => x.step === 'Waiting for a free download slot…' && /number 4 in the queue/.test(x.detail)));
  assert.equal(t.played.length, 1);
  assert.ok(t.played[0][0] < 15000, `${t.played[0][0]}`);
  assert.deepEqual(adds(t.calls), [], 'no second copy: the queued one started');
});

test('3. a dead swarm (Dune: every copy connected to one peer, no file details ever) ends with "No working copy found"', async () => {
  const stuck = (d, age) => row(d, { wait: { connected: true, peers: 1, age } });
  const t = setup({ releases: choices(1, 2, 3, 4), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => stuck(d, age(d))) }) });
  await t.play();
  const end = t.failed();
  assert.ok(end, 'it ends');
  assert.ok(end.at < 180000, `ended at ${end.at} ms`);
  assert.equal(adds(t.calls).length, 3, 'three copies at most');
  assert.equal(end.caption, 'No working copy found.', 'one short line; the reason behind Details');
  assert.match(end.text, /^No working copy found\. Copy 1: its file details hadn’t arrived after 45 s. Copy 2: its file details hadn’t arrived after 45 s. Copy 3: connected, but nothing arrived in 7\d s\. Try again later or choose a different version\.$/);
  assert.deepEqual(end.buttons, ['Try again']);
  // Nothing of theirs was on the NAS: each is cancelled, none kept.
  assert.equal(named(t.calls, /\/cancel$/).length, 3);
  assert.equal(named(t.calls, /\/keep$/).length, 0);
  // "Stuck" was said before the end, with what to do.
  assert.ok(t.timeline.some(x => x.step === 'Stuck: connected, but nobody is sending this copy'));
});

test('4. a slow swarm (40 KB/s) keeps its copies and their data; one more is tried alongside, not instead', async () => {
  const slow = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 40 * 1024, progress: age * 40 / (4096 * 1024),
    stream: opening(age * 40 * 1024), wait: { stage: 'downloading', metadata: true, connected: true, age } });
  const t = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => slow(d, age(d))) }) });
  await t.play(85000); // closed before copy 2's own 45 s (day 27b: then a third copy takes the slower one's place, 4c)
  assert.equal(named(t.calls, /\/cancel$/).length, 0, 'no moving copy is deleted with its data');
  assert.equal(adds(t.calls).length, 2);
  const [, [second]] = adds(t.calls);
  assert.ok(second >= 45000 && second < 47000, `${second}`);
  assert.ok(t.timeline.some(x => x.step === 'Copy 1 is slow (40 KB/s), so copy 2 of 3 is starting alongside it…'));
  // The viewer closed: both have data, so both are paused and kept for a later Play.
  assert.deepEqual(named(t.calls, /\/keep$/).map(([, c]) => c), [`POST /api/torrents/${'a'.repeat(40)}/keep`, `POST /api/torrents/${'b'.repeat(40)}/keep`]);
  assert.equal(t.failed(), null);
});

test('4b. day 27, never strand a press: a fast copy whose opening one piece holds gets a copy alongside at 30 s', async () => {
  // Production press 37: 4 MB/s, but one piece of the opening held past 300 s, and the page waited, as the copy was
  // fast. The server's stream says held once the opening hasn't grown for 30 s (partial.opening).
  const held = (d, age) => age < 2 ? row(d, { wait: { connected: true, age } })
    : row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 4 * MB, progress: Math.min(0.9, age * 0.002),
      stream: { ...opening(3 * MB), held: age >= 32 }, wait: { stage: 'downloading', metadata: true, connected: true, age } });
  const t = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => d === 'a'.repeat(40) ? held(d, age(d)) : healthy(d, age(d))) }) });
  await t.play(150000);
  const [, [second]] = adds(t.calls);
  assert.ok(second >= 32000 && second < 36000, `copy 2 at ${second} ms, not at 45 s or never`);
  assert.ok(t.timeline.some(x => x.step === 'Copy 1 is stuck, so copy 2 of 3 is starting alongside it…'), 'true words: not "slow"');
  assert.ok(!t.timeline.some(x => /was slow|is slow/.test(x.detail)), 'nor does the detail line call it slow');
  assert.equal(adds(t.calls).length, 2, 'two copies');
  assert.equal(t.played.length, 1, 'copy 2 plays');
});

// Day 27b (production press 29, getplay-d27b): copy 1 at 80-170 KB/s, the copy alongside at 8-52 KB/s, both
// "moving", so the page kept both for 5 minutes and never tried the third copy (the baseline's swap found the winner
// third). Now the third takes the slower one's place; that one is let go with its data (kept, never cancelled).
for (const [slowest, words] of [['b', 'Copy 2 is slow (30 KB/s)'], ['a', 'Copy 1 is slow (30 KB/s)']]) {
  test(`4c. day 27b: two slow copies: the third takes the slower one's place (${words.split(' is')[0].toLowerCase()})`, async () => {
    const speed = d => (d[0] === slowest ? 30 : 120) * 1024;
    const slow = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: speed(d), progress: age * 0.0001,
      stream: opening(age * speed(d)), wait: { stage: 'downloading', metadata: true, connected: true, age } });
    const t = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => d[0] === 'c' ? healthy(d, age(d)) : slow(d, age(d))) }) });
    await t.play(300000);
    const [, [second], [third] = []] = adds(t.calls);
    assert.ok(second >= 45000 && second < 47000, `copy 2 at ${second} ms`);
    assert.ok(third >= 90000 && third < 94000, `copy 3 at ${third} ms (before: never)`);
    assert.ok(t.timeline.some(x => x.step === `${words}, so copy 3 of 3 is starting in its place…`), JSON.stringify([...new Set(t.timeline.map(x => x.step))]));
    const slower = slowest.repeat(40);
    assert.deepEqual(touching(t.calls, slower).map(([at, c]) => [at >= third, c]), [[true, `POST /api/torrents/${slower}/keep`]], 'let go once copy 3 is in, kept with its data');
    assert.equal(named(t.calls, /\/cancel$/).length, 1, 'only the copy that lost to the winner, never a slow one let go');
    assert.equal(t.played.length, 1, 'copy 3 plays');
    assert.equal(adds(t.calls).length, 3);
  });
}

test('4c. day 27b: no third copy while the first, slow at 45 s, has come along since', async () => {
  // Guard (holds before too): the third copy replaces a slow one only while both are slow, never one now downloading
  // well, so a recovered copy keeps its bandwidth.
  const speed = (d, age) => (d[0] === 'a' ? (age < 50 ? 40 : 1024) : 30) * 1024;
  const slow = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: speed(d, age), progress: age * 0.0001,
    stream: opening(age * 40 * 1024), wait: { stage: 'downloading', metadata: true, connected: true, age } });
  const t = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => slow(d, age(d))) }) });
  await t.play(150000);
  assert.equal(adds(t.calls).length, 2, 'copy 2 alongside at 45 s, then no third');
  assert.deepEqual(named(t.calls, /\/(keep|cancel)$/).map(([at]) => at >= 149000), [true, true], 'nothing let go before the close');
});

test('4d. day 27b: Play’s own adds say so (`play`), so the server force-starts them in the add itself', async () => {
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => healthy(d, age(d))) }) });
  await t.play();
  assert.deepEqual(t.bodies.map(b => b.play), [true], 'before: no play flag, so force start waited for the first ask');
});

test('5. closing keeps a copy with data and cancels one without; Play again resumes the kept one as its own', async () => {
  const some = (d, age) => row(d, { phase: 'downloading', dlspeed: 2 * MB, progress: 0.002, stream: opening(age * 2 * MB), wait: { stage: 'downloading', metadata: true, connected: true, age } });
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => some(d, age(d))) }) });
  await t.play(4000);
  assert.deepEqual(named(t.calls, /\/(keep|cancel)$/).map(([, c]) => c), [`POST /api/torrents/${'a'.repeat(40)}/keep`]);
  const none = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => row(d, { wait: { age: age(d) } })) }) });
  await none.play(4000);
  assert.deepEqual(named(none.calls, /\/(keep|cancel)$/).map(([, c]) => c), [`POST /api/torrents/${'a'.repeat(40)}/cancel`]);
  // Play again: the kept copy (paused, `kept` from the server) is resumed and waited on, and closing keeps it again.
  const k = 'k'.repeat(40);
  const kept = row(k, { phase: 'paused', label: 'Paused', kept: true, added_by: 'you', progress: 0.004, stream: opening(16 * MB), wait: { stage: 'paused', metadata: true, age: 900 } });
  const again = setup({ dl: kept, server: ({ calls }) => ({ downloads: [named(calls, /\/resume$/).length
    ? row(k, { phase: 'downloading', kept: true, dlspeed: 2 * MB, progress: 0.005, stream: opening(18 * MB), wait: { stage: 'downloading', metadata: true, connected: true, age: 901 } }) : kept] }) });
  await again.play(2000);
  assert.deepEqual(again.calls.filter(([, c]) => c.startsWith('POST')).map(([, c]) => c), [`POST /api/torrents/${k}/resume`, `POST /api/torrents/${k}/keep`]);
  assert.deepEqual(adds(again.calls), []);
  // A download you asked for in the chooser (not kept by Play) is never paused or cancelled by closing Play.
  const chosen = row(k, { phase: 'downloading', added_by: 'you', dlspeed: 2 * MB, progress: 0.3, stream: opening(16 * MB), wait: { stage: 'downloading', metadata: true, connected: true, age: 900 } });
  const mine = setup({ dl: chosen, server: () => ({ downloads: [chosen] }) });
  await mine.play(2000);
  assert.deepEqual(touching(mine.calls, k), []);
});
