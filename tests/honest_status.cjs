// Play on a title that isn't downloaded says only what the server says is happening (docs/PLAY-NOW.md "Honest
// status"): for each server state, the matching message, never "Trying copy 2" unless Play really moved on, and
// never 15 s of an unchanged spinner. Run: node --test tests/honest_status.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync(process.env.PLAYNOW_SOURCE || 'app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));
const MB = 1024 * 1024;

const RELEASE = n => `Some.Film.2021.1080p.WEB-DL.x264-GRP${n}`; // never shown to anyone in the wait
const hashOf = url => ({ 'tok-1': 'a', 'tok-2': 'b', 'tok-3': 'c' }[url] ?? 'f').repeat(40);
const release = n => ({ title: RELEASE(n), provider: 'catalog_index', torrent_url: `tok-${n}`, availability: { level: 'good' }, member_label: 'Full HD 1080p' });
const choices = (...ns) => ({ complete: true, sources: 1, errors: [], choices: ns.map((n, i) => ({ recommended: i === 0, release: release(n), alternates: [] })) });

// A download row as watch.availability sends it: `wait` is watch.wait_facts; members get no peers/seeds.
const row = (digest, { phase = 'preparing', label = 'Getting file details', wait = {}, stream = null, dlspeed = 0, member = false } = {}) => {
  const facts = { stage: 'metadata', metadata: false, connected: false, peers: wait.connected ? 5 : 0, seeds: 0, age: 0, dead: null, dead_after: 20, ...wait };
  if (member) { delete facts.peers; delete facts.seeds; }
  return { hash: digest, name: 'Film (2021)', phase, label, progress: 0, dlspeed, seeds: 0, stream, wait: facts };
};
const opening = (head, ready = false) => ({ media: { id: 9, size: 4096 * MB, kind: 'video' }, fraction: head / (4096 * MB), need_bytes: 24 * MB, ready,
  opening: ready ? 100 : Math.min(99, Math.floor(head * 100 / (24 * MB))) }); // the server's share (day 28)

// `server(view)`: the availability answer at view.clock, given the copies added so far (view.added: hash -> clock).
function setup({ releases = choices(1, 2, 3), server, admin = false, dl = null }) {
  let clock = 0, limit = Infinity;
  const later = clockLimit();
  const calls = [], played = [], timeline = [];
  const added = new Map();
  const made = [];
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
    const way = made.find(n => n.tag === 'button' && /version/.test(n.textContent));
    const fold = made.find(n => n.props?.class === 'prep-more');
    return { at: clock, step: caption?.textContent ?? '', detail: detail && !detail.hidden ? detail.textContent : '', action: way && !way.hidden ? way.textContent : '', // #309: '' while not offered
      fold: fold ? { hidden: fold.hidden, summary: fold.children[0]?.children?.[0], holdsDetail: fold.children.includes(detail) } : null };
  };
  const context = vm.createContext({
    URLSearchParams, URL, console: { warn() {} }, navigator: {}, state: { username: 'ana', admin, sheet }, responses: new Map(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    fmtSpeed: n => `${(n / MB).toFixed(1)} MB/s`, releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    localStorage: { getItem: () => '1', setItem() {} }, toast() {}, presentPlayer: d => d.showModal(),
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {}, epShort: () => '',
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    localFor: () => null, downloadFor: avail => avail?.downloads[0] ?? null,
    openPlayer: item => { played.push([clock, item.id]); },
    api: async (path, opts = {}) => {
      calls.push([clock, `${opts.method ?? 'GET'} ${path}${opts.json?.torrent_url ? ` ${opts.json.torrent_url}` : ''}`]);
      if (path.includes('/releases/')) {
        timeline.push(shown()); // what the wait said while this look was asked
        return typeof releases === 'function' ? releases(clock) : releases;
      }
      if (path === '/api/torrents/from-result') {
        clock += 100;
        added.set(hashOf(opts.json.torrent_url), clock);
        return { info_hash: hashOf(opts.json.torrent_url), joined: false };
      }
      return null;
    },
    refreshAvailability: async s => {
      // A viewer who has seen enough closes the player; Play stops at this look.
      if (clock > limit) dialog.open = false;
      clock += 50;
      s.avail = { local: [], downloads: [], ...server({ clock, added, age: d => Math.round((clock - added.get(d)) / 1000) }) };
      timeline.push(shown());
    },
  });
  vm.runInContext(block, context);
  const play = async (ms = 200000, onChoose = null) => {
    limit = ms;
    await context.pressPlay(sheet, null, null, onChoose);
    timeline.push(shown());
  };
  const failed = () => {
    const body = nodes['#player-slot'].children[0]?.children.at(-1);
    return body?.children?.[0]?.tag === 'p' && body.children[0].props?.class === 'prep-caption' && !body.children[0].props.role
      ? { text: [body.children[0].children[0], detail(body)].filter(Boolean).join(' '), caption: body.children[0].children[0],
        buttons: body.children.slice(1).filter(b => b.props?.class !== 'prep-more').map(b => b.children.at(-1)) } : null;
  };
  return { context, calls, played, timeline, added, dialog, play, failed, made, now: () => clock };
}
// Texts pass (batch 6): the caption is one short line; the reason sits behind "Details". Read both, as a person would.
const detail = (body) => body.children.find(k => k?.props?.class === 'prep-more')?.children?.[1]?.children?.[0] ?? '';
const steps = timeline => timeline.map(x => x.step).filter((s, i, all) => s && s !== all[i - 1]);
const cancels = calls => calls.filter(([, c]) => c.endsWith('/cancel'));
const SWITCH = /Trying copy|didn’t work|another copy/;

// The spinner never sits on unchanged words for more than ~15 s while Play waits.
function assertNeverFrozen(timeline, limit = 15000) {
  let since = timeline[0];
  for (const x of timeline.slice(1)) {
    if (x.step !== since.step || x.detail !== since.detail) since = x;
    else assert.ok(x.at - since.at <= limit, `"${x.step} · ${x.detail}" unchanged for ${x.at - since.at} ms`);
  }
}

test('nobody found yet: it says it is looking, how many it found and for how long, and never that it switched', async () => {
  const t = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => row(d, { wait: { age: Math.min(age(d), 15) } })) }) });
  await t.play(14000);
  const looking = t.timeline.filter(x => x.step === 'Looking for people sharing this…');
  assert.ok(looking.length >= 8, steps(t.timeline).join(' | '));
  assert.match(looking.at(-1).detail, /^Full HD 1080p · 0 found so far · 1[3-5] s$/);
  assert.ok(!t.timeline.some(x => SWITCH.test(x.step)), 'no switch was made, so none is claimed');
  assert.ok(cancels(t.calls).every(([at]) => at > 14000), 'only closing the player cancelled the copy');
  assertNeverFrozen(t.timeline);
});

test('connected but slow: the administrator reads the people, the speed and the share of the opening', async () => {
  const slow = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 120 * 1024, stream: opening(Math.min(age, 40) * 120 * 1024),
    wait: { stage: 'downloading', metadata: true, connected: true, peers: 8, seeds: 3, age } });
  const t = setup({ admin: true, server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => slow(d, age(d))) }) });
  await t.play(30000);
  const last = t.timeline.filter(x => x.step === 'Downloading the start…').at(-1);
  assert.match(last.detail, /^Full HD 1080p · connected to 8 people · 0\.1 MB\/s · \d+% of the opening, the rest in about \d+ (?:s|min)$/);
  assert.ok(!t.timeline.some(x => SWITCH.test(x.step)));
  assertNeverFrozen(t.timeline);
  // A member's row has no counts (watch.member_wait): the speed alone says someone is sending.
  const m = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => ({ ...slow(d, age(d)), wait: { stage: 'downloading', connected: true, age: age(d) } })) }) });
  await m.play(10000);
  assert.match(m.timeline.at(-2).detail, /^Full HD 1080p · 0\.1 MB\/s · \d+% of the opening, the rest in about \d+ (?:s|min)$/);
});

test('day 32: the numbers sit behind "Details"; after about 45 s the one clear action says why', async () => {
  const slow = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 20 * 1024, stream: opening(Math.min(age, 80) * 20 * 1024),
    wait: { stage: 'downloading', metadata: true, connected: true, peers: 3, seeds: 1, age } });
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => slow(d, age(d))) }) });
  await t.play(70000, () => {});
  const early = t.timeline.find(x => x.at >= 10000 && x.detail);
  assert.deepEqual(early.fold, { hidden: false, summary: 'Details', holdsDetail: true }, 'the line is inside a closed "Details" disclosure');
  // #309 (a real iPhone press): no way out under the spinner while the wait is young; it invited a tap at the worst moment.
  assert.equal(early.action, '', 'not offered while the wait is young');
  assert.deepEqual([...new Set(t.timeline.filter(x => x.at < 44000).map(x => x.action))], ['']);
  assert.equal(t.timeline.filter(x => x.at > 50000).at(-1).action, 'Taking a while — try another version');
});

test('#297: under best quality the slow big 4K copy stays first; "Taking a while — try 1080p" starts the quick copy the sheet named, in one tap', async () => {
  const big = { ...release(1), tier: '2160', member_label: '4K Ultra HD' };
  const quick = { ...release(2), tier: '1080' };
  const releases = { complete: true, sources: 1, errors: [], choices: [
    { recommended: true, release: big, alternates: [], quick_other: quick.title }, { recommended: false, release: quick, alternates: [] }] };
  const slow = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 20 * 1024, stream: opening(Math.min(age, 80) * 20 * 1024),
    wait: { stage: 'downloading', metadata: true, connected: true, peers: 3, seeds: 1, age } });
  let t, tapped = null, chose = 0;
  t = setup({ releases, server: ({ clock, added, age }) => {
    const way = t.made.find(n => n.tag === 'button' && n.textContent.startsWith('Taking a while'));
    if (clock > 50000 && tapped === null && way) { tapped = [clock, way.textContent]; way.props.onclick(); }
    return { downloads: [...added.keys()].map(d => slow(d, age(d))) };
  } });
  await t.play(70000, () => { chose += 1; });
  assert.deepEqual(tapped?.[1], 'Taking a while — try 1080p', 'the way out names the quick copy\'s quality');
  assert.equal(chose, 0, 'the tap did not open the chooser');
  const adds = t.calls.filter(([, c]) => c.startsWith('POST /api/torrents/from-result'));
  assert.deepEqual(adds.map(([, c]) => c.split(' ').at(-1)), ['tok-1', 'tok-2'], 'the quick copy, and only after the tap');
  assert.ok(adds[1][0] >= tapped[0]);
  assert.ok(t.calls.some(([at, c]) => at >= tapped[0] && c === `POST /api/torrents/${'a'.repeat(40)}/keep`), 'the big copy is let go, its bytes kept');
  assert.ok(t.timeline.some(x => x.step === 'Trying a quicker copy…'));
  // Without a named quick copy the same button opens the chooser, as before.
  const plain = setup({ releases: choices(1), server: ({ clock, added, age }) => {
    const way = plain.made.find(n => n.tag === 'button' && n.textContent === 'Taking a while — try another version');
    if (clock > 50000 && way && !chose) way.props.onclick();
    return { downloads: [...added.keys()].map(d => slow(d, age(d))) };
  } });
  await plain.play(70000, () => { chose += 1; });
  assert.equal(chose, 1);
});

test('day 32 round 2 (#309): past 45 s the way out stays unoffered while the copy is coming along (moving, fast enough, its opening seconds away)', async () => {
  const MB = 1024 * 1024;
  const along = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 0.5 * MB, stream: opening(Math.min(age * 0.5 * MB, 20 * MB)),
    wait: { stage: 'downloading', metadata: true, connected: true, peers: 6, seeds: 2, age } });
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => along(d, age(d))) }) });
  await t.play(70000, () => {});
  const late = t.timeline.filter(x => x.at > 50000 && x.detail);
  assert.ok(late.length > 3, 'the wait was still on');
  assert.match(late.at(-1).detail, /the rest in about \d+ s$/, 'the line says it is nearly there');
  assert.ok(late.every(x => x.action === ''), 'not offered while the copy is coming along (#309): ' + late.map(x => x.action).join(' | '));
});

test('#309 batch 8: nothing of the copy arrives: from about 8 s the choice shows, quiet, and stays; the words say it still waits', async () => {
  // Nobody found, then connected with not one byte ("downloading" with no speed): no copy has anything to show.
  const empty = (d, age) => age < 12 ? row(d, { wait: { age } })
    : row(d, { phase: 'downloading', label: 'Downloading', wait: { stage: 'downloading', metadata: true, connected: true, peers: 2, seeds: 1, age } });
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => empty(d, age(d))) }) });
  await t.play(30000, () => {});
  assert.deepEqual([...new Set(t.timeline.filter(x => x.at < 7500).map(x => x.action))], [''], 'not in the first seconds');
  const from = t.timeline.find(x => x.action);
  assert.ok(from && from.at >= 8000 && from.at <= 11000, 'offered about 8 s in, at ' + from?.at);
  assert.equal(from.action, 'Choose a different version', 'quiet: the chooser, not the slow wait\u2019s words');
  assert.ok(t.timeline.filter(x => x.at >= from.at).every(x => x.action === 'Choose a different version'), 'it stays');
  assert.ok(steps(t.timeline).includes('Still waiting for the copy…'), 'no "Downloading" before a byte: ' + steps(t.timeline).join(' | '));
  assert.ok(!steps(t.timeline).includes('Downloading the start…'));
});
test('#309 batch 8: bytes from the first seconds keep the choice hidden past 8 s', async () => {
  const MB = 1024 * 1024;
  const moving = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 0.3 * MB, stream: opening(Math.min(age * 0.3 * MB, 20 * MB)),
    wait: { stage: 'downloading', metadata: true, connected: true, peers: 4, seeds: 1, age } });
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => moving(d, age(d))) }) });
  await t.play(30000, () => {});
  assert.ok(t.timeline.filter(x => x.at > 9000).length > 5, 'the wait was still on');
  assert.deepEqual([...new Set(t.timeline.map(x => x.action))], [''], 'bytes flowing: hidden until slow (45 s)');
});

test('day 32 round 3: the way out turns quiet again when the copy comes along, and a speed hovering at the threshold does not flicker it', async () => {
  const MB = 1024 * 1024;
  // Slow (20 kB/s) until 50 s, then a copy with its opening seconds away.
  const comes = (d, age) => age < 50
    ? row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 20 * 1024, stream: opening(age * 20 * 1024), wait: { stage: 'downloading', metadata: true, connected: true, peers: 3, age } })
    : row(d, { phase: 'downloading', label: 'Downloading', dlspeed: 1 * MB, stream: opening(20 * MB), wait: { stage: 'downloading', metadata: true, connected: true, peers: 9, age } });
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => comes(d, age(d))) }) });
  await t.play(100000, () => {});
  const loud = 'Taking a while — try another version', quiet = 'Choose a different version';
  const at = (from, to) => t.timeline.filter(x => x.at >= from && x.at < to).map(x => x.action).filter(Boolean);
  const turned = t.timeline.find(x => x.action === loud)?.at;
  assert.ok(turned >= 45000 && turned < 52000, `loud once the wait is old and the copy slow (at ${turned})`);
  assert.ok(t.timeline.filter(x => x.at >= 50000 && x.at < turned + 10000).every(x => x.action === loud),
    'the copy came along at 50 s, but it stays loud until 10 s after it turned loud (no flicker)');
  assert.equal(at(80000, 100000).at(-1), quiet, 'and returns to quiet when the copy is coming along');
  // A rate hovering at the threshold (0.3 and 0.6 MB/s on alternate polls) never turns it quiet inside 10 s of turning loud.
  let n = 0;
  const hover = (d, age) => row(d, { phase: 'downloading', label: 'Downloading', dlspeed: (++n % 2 ? 0.3 : 0.6) * MB, stream: opening(Math.min(age * 0.3 * MB, 20 * MB)), wait: { stage: 'downloading', metadata: true, connected: true, peers: 5, age } });
  const h = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => hover(d, age(d))) }) });
  await h.play(75000, () => {});
  const acts = h.timeline.filter(x => x.at >= 46000).map(x => [x.at, x.action]).filter(([, a]) => a);
  const firstLoud = acts.find(([, a]) => a === loud)?.[0];
  assert.ok(firstLoud != null, 'it turned loud');
  assert.ok(acts.filter(([at]) => at >= firstLoud && at < firstLoud + 10000).every(([, a]) => a === loud), 'loud for at least 10 s: ' + JSON.stringify(acts));
});

test('queued: it says it waits for a download slot, not that it is connecting', async () => {
  const t = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => row(d, { phase: 'queued', label: 'Waiting to start',
    wait: { stage: 'queued', queue: 2, age: age(d) } })) }) });
  await t.play(8000);
  assert.ok(t.timeline.some(x => x.step === 'Waiting for a free download slot…' && /number 2 in the queue · \d+ s$/.test(x.detail)));
  assert.ok(!t.timeline.some(x => /Connecting/.test(x.step)));
});

test('a copy nobody shares: the switch is said when, and only when, Play cancels it and starts the next', async () => {
  // Copy 1 is dead at 20 s (watch.dead_start); copy 2 finds people and its opening arrives.
  const t = setup({ server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => d === 'a'.repeat(40)
    ? age(d) >= 20 ? row(d, { phase: 'error', label: 'Nobody is sharing this copy right now', wait: { age: age(d), dead: 'no_peers' } }) : row(d, { wait: { age: age(d) } })
    : age(d) < 3 ? row(d, { wait: { connected: true, peers: 5, age: age(d) } })
      : row(d, { phase: 'downloading', dlspeed: 3 * MB, stream: opening((age(d) - 3) * 3 * MB, age(d) >= 11), wait: { stage: 'downloading', connected: true, age: age(d) } })) }) });
  await t.play();
  const switched = t.timeline.findIndex(x => SWITCH.test(x.step));
  assert.ok(switched > 0);
  assert.equal(t.timeline[switched].step, 'Copy 1 didn’t work: nobody was sharing it (none found in 20 s). Trying copy 2 of 3…');
  // Before the switch nothing claimed one; the cancel of copy 1 went out at that moment.
  assert.ok(t.timeline.slice(0, switched).every(x => !SWITCH.test(x.step)));
  const [[cancelAt, cancel]] = cancels(t.calls);
  assert.equal(cancel, `POST /api/torrents/${'a'.repeat(40)}/cancel`);
  assert.ok(cancelAt <= t.timeline[switched].at && t.timeline[switched].at - cancelAt < 1500);
  // While copy 2 is fetched, the detail line keeps which copy this is and why copy 1 was dropped.
  const later = t.timeline.find(x => x.step === 'Downloading the start…');
  assert.match(later.detail, /copy 2 of 3 · copy 1: nobody was sharing it \(none found in 20 s\)$/);
  assert.equal(t.played.length, 1);
  assertNeverFrozen(t.timeline);
});

test('every copy dead: "No working copy found", why each failed, and what to do', async () => {
  const t = setup({ releases: choices(1, 2), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => age(d) >= 20
    ? row(d, { phase: 'error', label: 'Nobody is sharing this copy right now', wait: { age: age(d), dead: 'no_peers' } })
    : row(d, { wait: { age: age(d) } })) }) });
  await t.play();
  const end = t.failed();
  // Day 27 (user team F4): the reason both copies share, once. Was "Copy 1: nobody was sharing it (none found in 20 s).
  // Copy 2: nobody was sharing it (none found in 20 s)." (three times over with three copies).
  assert.equal(end.text, 'No working copy found. Nobody was sharing it (none found in 20 s). Try again later or choose a different version.');
  assert.equal(end.caption, 'No working copy found.', 'one short line; the reason behind Details');
  assert.deepEqual(end.buttons, ['Try again']);
  assert.equal(cancels(t.calls).length, 2);
});

test('the NAS’s download client off the network (0 DHT nodes): it says so, not "looking"', async () => {
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({
    downloads: [...added.keys()].map(d => row(d, { wait: { age: age(d) } })), network: { status: 'firewalled', dht_nodes: 0 } }) });
  await t.play(10000);
  assert.ok(t.timeline.some(x => x.step === 'Your library can’t reach anyone sharing files right now'));
  assert.ok(!t.timeline.some(x => x.step === 'Looking for people sharing this…'));
  // Its dead-start copies are not blamed on the copies: the end names the NAS's own outage.
  const dead = setup({ releases: choices(1), server: ({ added, age }) => ({ network: { status: 'firewalled', dht_nodes: 0 },
    downloads: [...added.keys()].map(d => age(d) >= 20 ? row(d, { phase: 'error', label: 'Nobody is sharing this copy right now', wait: { age: age(d), dead: 'no_peers' } })
      : row(d, { wait: { age: age(d) } })) }) });
  await dead.play();
  assert.match(dead.failed().text, /^No working copy found\. Copy 1: your library couldn’t reach anyone sharing it \(its download client is offline\)\./);
  // Firewalled with DHT nodes is this NAS's normal state behind the VPN: not offline.
  const ok = setup({ releases: choices(1), server: ({ added, age }) => ({
    downloads: [...added.keys()].map(d => row(d, { wait: { age: age(d) } })), network: { status: 'firewalled', dht_nodes: 150 } }) });
  await ok.play(5000);
  assert.ok(ok.timeline.some(x => x.step === 'Looking for people sharing this…'));
  // A member's answer carries only the server's verdict (day-1 review: no DHT count for members).
  const member = setup({ releases: choices(1), server: ({ added, age }) => ({
    downloads: [...added.keys()].map(d => row(d, { wait: { age: age(d) } })), network: { status: 'firewalled', reachable: false } }) });
  await member.play(10000);
  assert.ok(member.timeline.some(x => x.step === 'Your library can’t reach anyone sharing files right now'));
});

test('stuck with nothing else to try: it says it is stuck and what to do, and keeps waiting', async () => {
  const t = setup({ releases: choices(1), server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => row(d, { phase: 'stalled', label: 'Waiting for sources',
    stream: opening(2 * MB), wait: { stage: 'stalled', metadata: true, age: age(d) } })) }) });
  await t.play(70000);
  const before = t.timeline.filter(x => x.at < 59000 && x.step === 'Nobody sharing this is connected right now…');
  assert.ok(before.length > 5);
  const stuck = t.timeline.find(x => x.step === 'Stuck: nobody sharing this copy can be reached');
  assert.ok(stuck && stuck.at >= 60000, `${stuck?.at}`);
  assert.match(stuck.detail, /try again later or choose a different version/);
  assert.equal(t.failed(), null); // a slow copy is still better than none: the viewer decides
  assertNeverFrozen(t.timeline);
});

test('ready: the lookup says what it has found so far, and the opening hands over to the player', async () => {
  // The local index answers one thinly shared copy at once; a public source is still asked for 3 s.
  const lookups = clock => clock < 3000
    ? { complete: false, sources: 2, errors: [], pending: ['1337x'], choices: [{ recommended: true, release: { ...release(1), availability: { level: 'slow' } }, alternates: [] }] }
    : choices(1);
  const run = admin => {
    const t = setup({ admin, releases: lookups, server: ({ added, age }) => ({ downloads: [...added.keys()].map(d => row(d, { phase: 'downloading', dlspeed: 3 * MB,
      stream: opening(age(d) * 3 * MB, age(d) >= 8), wait: { stage: 'downloading', connected: true, age: age(d) } })) }) });
    return t.play().then(() => t);
  };
  const t = await run(false);
  const asking = t.timeline.filter(x => x.step === 'Asking your sources for a copy…' && x.detail);
  assert.ok(asking.length >= 2, JSON.stringify(t.timeline.slice(0, 6)));
  assert.match(asking[0].detail, /^1 copy found so far · none well shared and quick to start yet · waiting on 1 source · \d+ s$/);
  // The opening's arrival hands straight over to the player (pressPlay's winner), which draws its own stage.
  assert.equal(t.played.length, 1);
  assert.equal(t.timeline.filter(x => x.at < t.played[0][0]).at(-1).step, 'Downloading the start…');
  assertNeverFrozen(t.timeline);
  // A member never reads a source name, a release name or an info hash anywhere in the wait.
  const text = JSON.stringify(t.timeline);
  assert.ok(!text.includes('WEB-DL') && !text.includes('1337x') && !text.includes('a'.repeat(40)), text);
  // The administrator is told which source is still answering.
  const a = await run(true);
  assert.ok(a.timeline.some(x => /waiting on 1337x/.test(x.detail)));
});

test('the chooser’s download strip says what qBittorrent says, not "no source has it"', () => {
  const strip = source.slice(source.indexOf('function progressStrip('), source.indexOf('function primaryTarget('));
  const ages = source.slice(source.indexOf('function waitAge('), source.indexOf('// Who is connected.'));
  const node = (tag, props, ...children) => ({ tag, props, children, style: {} });
  const context = vm.createContext({ h: node, icon: () => null, timeLeft: () => null, fmtSpeed: n => `${n} B/s`, playButton: () => null, $: () => null });
  vm.runInContext(`${ages}\n${strip}`, context);
  const small = d => context.progressStrip({ progress: 0.02, label: 'x', ...d }).children[0].children[1].children[1].children[0];
  assert.equal(small({ phase: 'stalled', wait: { connected: true } }), '2% · connected, but nobody is sending');
  assert.equal(small({ phase: 'stalled', wait: { connected: false } }), '2% · nobody sharing it is connected');
  assert.equal(small({ phase: 'stalled' }), '2% · nothing arriving right now'); // an older server: no claim about sources
  assert.equal(small({ phase: 'preparing', wait: { connected: false, age: 12 } }), 'looking for people sharing it, 0 found so far · 12 s');
});
