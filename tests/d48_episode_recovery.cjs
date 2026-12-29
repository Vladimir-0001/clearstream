'use strict';
// Exercise the same lookup the chooser renders and pressPlay repeats on a tap.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const lookups = source.slice(source.indexOf('function localFor('), source.indexOf('// "Resume" / "Stopped at"'));
const press = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));
const target = { season: 5, episode: 10 };
const old = { hash: 'b'.repeat(40), phase: 'error', season: 5, seasons: [5], episodes: [10],
  progress: 0, stream: null, wait: { stage: 'metadata', age: 37 * 3600, connected: false, stuck: true } };
const replacement = { hash: 'c'.repeat(40), phase: 'downloading', season: 5, seasons: [5], episodes: [10],
  tracked: true, progress: 0.4, stream: { ready: true, media: { id: 510 } } };
const other = { ...replacement, hash: 'd'.repeat(40), episodes: [1], stream: { ready: true, media: { id: 501 } } };

function setup(downloads, bad = []) {
  const title = { kind: 'series', id: 'tt0000001', title: 'Sandbox Show' };
  const sheet = { title, avail: { local: [], downloads }, tracked: new Set([replacement.hash]) };
  const opened = [], requests = [], toasts = [];
  const ctx = vm.createContext({
    state: { sheet, bad: new Set(bad) }, $: () => null, toast: m => toasts.push(m),
    api: async (path, opts) => { requests.push([opts?.method ?? 'GET', path]); },
    openPlayer: (media, opener, series) => opened.push([media.id, series.title.id, series.season, series.episode]),
  });
  vm.runInContext(lookups + press, ctx);
  return { pick: (episode = target) => ctx.downloadFor(sheet.avail, episode), opened, requests, toasts, sheet, ctx,
    play: guard => ctx.pressPlay(sheet, target, null, null, guard) };
}

for (const first of [true, false]) {
  test(first ? 'Play takes the replacement for S5 E10 past the abandoned request'
    : 'control: the replacement already came before the abandoned request', async () => {
    const rows = first ? [old, other, replacement] : [other, replacement, old];
    const t = setup(Object.freeze(rows));
    assert.equal(t.pick(), replacement);
    await t.play(() => true);
    assert.deepEqual(t.opened, [[510, 'tt0000001', 5, 10]]);
    assert.deepEqual(t.requests, []);
  });
}

test('a closed Next player cannot resume, claim or open the replacement', async () => {
  for (const row of [{ ...replacement, phase: 'paused' }, { ...replacement, ahead: true }, replacement]) {
    const t = setup([row, old]);
    await t.play(() => false);
    assert.deepEqual(t.requests, []);
    assert.deepEqual(t.opened, []);
  }
});

test('Next checks before fetching and again after awaiting availability', async () => {
  for (const open of [false, true]) {
    const t = setup([]), paused = { ...replacement, phase: 'paused' };
    let current = open;
    t.sheet.avail.partial = true;
    t.ctx.refreshAvailability = async sheet => {
      t.requests.push('availability');
      current = false;
      sheet.avail = { local: [], downloads: [old, paused] };
    };
    await t.play(() => current);
    assert.deepEqual(t.requests, open ? ['availability'] : []);
    assert.deepEqual(t.opened, []);
  }
});

test('a current Next press still resumes its paused episode', async () => {
  const t = setup([old, { ...replacement, phase: 'paused' }]);
  await t.play(() => true);
  assert.deepEqual(t.requests, [['POST', '/api/torrents/' + replacement.hash + '/resume']]);
  assert.deepEqual(t.opened, [[510, 'tt0000001', 5, 10]]);
});

test('skip a known bad opening without asking for another download', async () => {
  const good = { ...replacement, hash: 'e'.repeat(40), stream: { ready: true, media: { id: 511 } } };
  const t = setup([old, replacement, good], [510]);
  assert.equal(t.pick(), good);
  await t.play();
  assert.deepEqual(t.opened, [[511, 'tt0000001', 5, 10]]);
  assert.deepEqual(t.requests, []);
});

test('a rejected opening cannot hide the waiting fallback or offer Play on its own', () => {
  assert.equal(setup([old, replacement], [510]).pick(), old);
  assert.equal(setup([replacement, old], [510]).pick(), old);
  assert.equal(setup([replacement], [510]).pick(), null);
  assert.equal(setup([replacement], [510]).pick(null), replacement, 'movie lookup stays in order');
});

for (const first of [true, false]) {
  test('the ready file of an unmapped pack cannot play E1 for E10, pack ' + (first ? 'first' : 'last'), async () => {
    const pack = { ...other, episodes: [] };
    const rows = first ? [pack, old] : [old, pack];
    const wait = setup(rows).pick();
    assert.equal(wait.hash, rows[0].hash);
    assert.equal(wait.stream, null);
    const t = setup([...rows, replacement]);
    await t.play();
    assert.deepEqual(t.opened, [[510, 'tt0000001', 5, 10]]);
    assert.deepEqual(t.requests, []);
    assert.equal(pack.stream.media.id, 501, 'do not rewrite the shared answer');
  });
}

test('no episode fields or an empty map cannot identify the ready file', () => {
  const bare = { hash: other.hash, phase: 'downloading', stream: other.stream };
  for (const row of [bare, { ...other, episodes: [], stream: { ...other.stream, episodes: [] } }]) {
    assert.equal(setup([row]).pick().stream, null);
    assert.equal(setup([row, replacement]).pick(), replacement);
  }
});

test('unready, finished and unrelated rows leave the first matching wait alone', () => {
  const waiting = { ...replacement, stream: { ...replacement.stream, ready: false } };
  const wrongSeason = { ...replacement, season: 4, seasons: [4] };
  const finished = { ...replacement, phase: 'ready' };
  assert.equal(setup([old, other, wrongSeason, finished, waiting]).pick(), old);
  assert.equal(setup([waiting, old]).pick(), waiting);
  assert.equal(setup([other, wrongSeason, finished]).pick(), null);
  assert.equal(setup([old, replacement]).pick(null), old, 'movie order stays unchanged');
  assert.equal(setup([replacement, { ...replacement }]).pick(), replacement, 'first playable still wins');
});

test('only the requested file in a pack can supersede the wait', () => {
  const pack = { ...replacement, episodes: [], stream: { ...other.stream, episodes: [
    { season: 5, episode: 1, ...other.stream }, { ...target, ready: false },
  ] } };
  assert.equal(setup([old, pack]).pick(), old);
  assert.equal(setup([pack, replacement]).pick(), replacement);
  pack.stream.episodes[1] = { ...target, ...replacement.stream };
  assert.equal(setup([old, pack]).pick().stream.media.id, 510);
});

for (const first of [true, false]) {
  test('the episode map outranks a range, pack ' + (first ? 'first' : 'last'), async () => {
    const ninth = { season: 5, episode: 9, ready: true, media: { id: 509 } };
    const pack = { ...other, episodes: [9, 10], stream: { ...ninth, episodes: [ninth] } };
    const rows = first ? [pack, old] : [old, pack];
    pack.stream.episodes.push({ ...target, ready: false });
    const t = setup([...rows, replacement]);
    await t.play();
    assert.deepEqual(t.opened, [[510, 'tt0000001', 5, 10]]);
    assert.deepEqual(t.requests, []);
    assert.equal(setup([pack]).pick().stream, null);
    pack.stream.episodes.pop();
    assert.equal(setup([pack]).pick(), null, 'no mapped E10, even though the range includes it');
    pack.stream.episodes[1] = { ...target, ...replacement.stream };
    const ready = setup(rows);
    await ready.play();
    assert.deepEqual(ready.opened, [[510, 'tt0000001', 5, 10]]);
    assert.deepEqual(ready.requests, []);
    assert.equal(pack.stream.media.id, 509);
  });
}

test('one combined file still covers both episodes and Next starts after the file', async () => {
  const combined = { ...replacement, episodes: [10, 11] };
  const t = setup([old, combined]);
  assert.equal(t.pick(), combined);
  assert.equal(t.pick({ ...target, episode: 11 }), combined);
  await t.play();
  assert.deepEqual(t.opened, [[510, 'tt0000001', 5, 11]]);
  assert.deepEqual(t.requests, []);
});

test('only a stuck or failed download yields to another ready opening during normal progress', () => {
  const active = { ...replacement, dlspeed: 2e6, stream: { ready: false, media: { id: 520 } } };
  const ready = { ...other, episodes: [10], tracked: false, stream: { ready: true, media: { id: 521 } } };
  for (const row of [ready, { ...ready, phase: 'paused' }, { ...ready, ahead: true }, { ...ready, tracked: true }]) {
    assert.equal(setup([active, row]).pick(), active);
  }
  const stalled = { ...active, phase: 'stalled', dlspeed: 0, wait: { stage: 'stalled', stuck: true } };
  assert.equal(setup([stalled, ready]).pick(), ready);
});

test('a moving row must match the episode and pass the bad-media check before it gets priority', async () => {
  const paused = { ...replacement, phase: 'paused', tracked: false };
  const moving = { ...other, dlspeed: 2e6, progress: 0.4 };
  for (const [row, bad] of [
    [moving, []],
    [{ ...moving, episodes: [10], season: 4, seasons: [4] }, []],
    [{ ...moving, episodes: [10] }, [501]],
  ]) {
    for (const rows of [[row, paused, old], [old, paused, row], [paused, row, old]]) {
      const t = setup(rows, bad);
      assert.equal(t.pick(), paused);
      await t.play(() => false);
      assert.deepEqual(t.requests, []);
      assert.deepEqual(t.opened, []);
    }
  }
});

test('chooser evidence survives a new answer on the same sheet but does not leak to another sheet', () => {
  const pack = { ...other, episodes: [9, 10], stream: { ...other.stream, episodes: [
    { ...target, episode: 9, ...other.stream }, { ...target, ready: false },
  ] } };
  const t = setup([pack]);
  assert.equal(t.pick().stream, null);
  const range = { ...pack, stream: other.stream };
  t.sheet.avail = { local: [], downloads: [range] };
  assert.equal(t.pick().stream, null, 'the new answer cannot turn an observed pack into a combined file');
  assert.equal(setup([range]).pick(), range, 'an independent title sheet has no previous map');
});

// Drive the actual Up next countdown, availability await and guarded Play in the same player.
const harness = require('./player_harness.js');
for (const action of ['pause', 'dismiss', 'seek back', 'close', 'continue', 'end', 'manual while paused',
  'end during lookup', 'pause and resume', 'seek to countdown start', 'dead', 'dead metadata', 'manual decline',
  'seek and catch up', 'drag', 'partial pause', 'partial dismiss', 'partial continue']) {
  test('pending Next availability after ' + action, async () => {
    const title = { kind: 'series', id: 'tt1', title: 'Sandbox', episodes: [] };
    const sheet = { title, tracked: new Set() };
    const partial = action.startsWith('partial');
    if (partial) sheet.avail = { partial: true, local: [], downloads: [replacement] };
    const requests = [], opened = [];
    let resolve;
    const t = harness.player({ position: 0, info: { mode: 'remux', duration: 1800 }, nas: harness.fakeNas({ others: [] }),
      context: {
        nextEpisodeAfter: () => ({ ...target, title: 'Ten', released: '2018-04-01' }),
        epShort: (s, e) => `S${s} E${e}`, sheetFor: () => (t.ctx.state.sheet = sheet), // as sheetFor does
        refreshAvailability: s => new Promise(done => {
          resolve = () => {
            const row = action === 'dead metadata' ? { ...old, phase: 'preparing' }
              : action === 'dead' || action === 'manual decline' ? old : { ...replacement, phase: 'paused' };
            s.avail = { local: [], downloads: [row] };
            done();
          };
        }),
      } });
    vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter(') + lookups + press, t.ctx);
    let asks = 0;
    t.ctx.rightsRemembered = () => false;
    t.ctx.confidentOffer = () => null;
    t.ctx.confidentOffer = () => null;
    t.ctx.rightsAcknowledged = async () => { asks++; return false; };
    const api = t.ctx.api, open = t.ctx.openPlayer;
    t.ctx.api = async (url, opts) => {
      if (url.endsWith('/credits')) return { start: 1700 };
      if (url.endsWith('/display')) return { title: title.title, kind: title.kind, title_id: title.id, season: 5, episode: 9,
        next_status: { ...target, title: 'Ten', state: 'downloading', media_id: 510, progress: 0.4 } };
      if (url.startsWith('/api/torrents/')) return void requests.push([opts.method, url]);
      return api(url, opts);
    };
    t.ctx.openPlayer = (item, opener, series) => opened.push([item.id, series.season, series.episode]);
    open({ id: 1, title: 'Sandbox S05E09', kind: 'video', mtime: 1 }, null, { title, season: 5, episode: 9 }, {});
    await t.flush(); await t.answer(); await t.plays(0);
    const v = t.video();
    const click = name => t.elements.find(e => e.attrs?.class?.split(' ').includes(name)).emit('click', { detail: 1 });
    const at = async time => { v.currentTime = time; v.emit('timeupdate'); await t.flush(); };
    await at(1700); await at(1701);
    if (action === 'end') await t.toEnd();
    else if (action === 'manual while paused' || action === 'manual decline') { v.pause(); v.emit('pause'); click('upnext-go'); await t.flush(); }
    else if (action === 'end during lookup') await at(1799);
    else await at(1717);
    assert.equal(typeof resolve, 'function', 'availability pending');
    await t.advance(500);
    if (action === 'end during lookup') {
      await at(1800); // final timeupdate clears the visual countdown before ended
      await t.toEnd();
    }
    if (action === 'pause and resume') {
      v.pause(); v.emit('pause'); await t.flush();
      await v.play(); v.emit('play'); await at(1718);
    }
    if (action === 'seek to countdown start') {
      v.emit('seeking'); await at(1700); v.emit('seeked'); await at(1700);
    }
    if (action === 'seek and catch up') {
      v.emit('seeking'); await at(1716); v.emit('seeked'); await at(1718);
    }
    if (action === 'drag') {
      const bar = t.elements.find(e => e.tag === 'input' && e.attrs?.type === 'range');
      bar.value = 800;
      bar.emit('input');
      await t.flush();
    }
    if (action.endsWith('pause')) { v.pause(); v.emit('pause'); }
    if (action.endsWith('dismiss')) click('upnext-stay');
    if (action === 'seek back') { v.emit('seeking'); await at(800); v.emit('seeked'); }
    if (action === 'close') t.ctx.$('#player-dialog').open = false;
    await t.advance(1500);
    const pending = [!!t.ctx.state.playerHandoff, t.ctx.state.unattended];
    resolve(); await t.flush();
    const play = ['continue', 'partial continue', 'end', 'end during lookup', 'manual while paused'].includes(action);
    assert.equal(asks, action === 'manual decline' ? 1 : 0, 'only an explicit tap can ask for consent');
    assert.deepEqual(requests, play ? [['POST', `/api/torrents/${replacement.hash}/resume`]] : []);
    assert.deepEqual(opened, play ? [[510, 5, 10]] : []);
    assert.deepEqual([!!t.ctx.state.playerHandoff, t.ctx.state.unattended], [play, play && action !== 'manual while paused' ? 1 : 0]);
    assert.deepEqual(pending, [false, 0], 'handoff only commits after the last availability answer');
  });
}

// Day 49 (docs/DOWNLOADS.md "Day 49: one press, one intent"): a press is one intent. A later press, a closed title
// page or an account switch (it closes the page) ends an earlier press that is still waiting on the library's answer.
function pending(t) {
  const answers = [];
  t.sheet.avail.partial = true;
  t.ctx.refreshAvailability = sheet => new Promise(resolve => answers.push(() => {
    if (t.ctx.state.sheet === sheet) sheet.avail = { local: [], downloads: [replacement, episode9] }; // else stale()
    resolve();
  }));
  return answers;
}
const episode9 = { ...replacement, hash: 'f'.repeat(40), episodes: [9], stream: { ready: true, media: { id: 509 } } };

test('two quick presses: the episode pressed last plays, whatever answer lands last', async () => {
  for (const order of [[1, 0], [0, 1]]) {
    const t = setup([]), answers = pending(t);
    const first = t.ctx.pressPlay(t.sheet, target, null, null);
    const second = t.ctx.pressPlay(t.sheet, { season: 5, episode: 9 }, null, null);
    for (const i of order) { answers[i](); await new Promise(r => setImmediate(r)); }
    await Promise.all([first, second]);
    assert.deepEqual(t.opened, [[509, 'tt0000001', 5, 9]], `answers in order ${order}`);
    assert.deepEqual(t.toasts, []);
  }
});

test('a press waiting on the library ends quietly when its title page closes', async () => {
  const t = setup([]), answers = pending(t);
  const press = t.play();
  t.ctx.state.sheet = null; // closeSheet (also how an account switch ends it: showAuth closes every dialog)
  answers[0]();
  await press;
  assert.deepEqual([t.opened, t.toasts, t.requests], [[], [], []]);
});

test('a broken copy after an unattended Next never asks for consent', async () => {
  const lookup = source.slice(source.indexOf('async function freshCopy('), source.indexOf('$("#reindex-library")'));
  for (const unattended of [1, 0]) {
    const t = setup([]);
    let asks = 0;
    vm.runInContext(lookup, t.ctx);
    Object.assign(t.ctx.state, { playerHandoff: !!unattended, unattended });
    t.ctx.sheetFor = () => t.sheet;
    t.sheet.title.episodes = [];
    t.ctx.rightsRemembered = () => false;
    t.ctx.confidentOffer = () => null;
    t.ctx.rightsAcknowledged = async () => { asks++; return false; };
    const ok = await t.ctx.freshCopy({ id: 510 }, null, { title: t.sheet.title, season: 5, episode: 10 }, null, 0, null, () => true);
    await new Promise(r => setImmediate(r));
    // Unattended: the player's own card (Try again, Choose another version) waits for the viewer instead.
    assert.deepEqual([ok, asks], unattended ? [false, 0] : [true, 1]);
    assert.deepEqual(t.requests, []);
  }
});

test('an episode row played while a press waits on the library: the row keeps the player', async () => {
  const title = { kind: 'series', id: 'tt1', title: 'Sandbox', episodes: [] };
  const sheet = { title, tracked: new Set(), avail: { partial: true, local: [], downloads: [] } };
  let answer;
  const t = harness.player({ position: 0, info: { mode: 'remux', duration: 1800 }, nas: harness.fakeNas({ others: [] }),
    context: { nextEpisodeAfter: () => null, epShort: (s, e) => `S${s} E${e}`, refreshAvailability: s => new Promise(done => {
      answer = () => { s.avail = { local: [], downloads: [replacement] }; done(); };
    }) } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter(') + lookups + press, t.ctx);
  t.ctx.state.sheet = sheet;
  const open = t.ctx.openPlayer, opened = [];
  t.ctx.openPlayer = item => opened.push(item.id);
  const waiting = t.ctx.pressPlay(sheet, target, null, null); // Get & play S5 E10, its full answer still out
  open({ id: 1, title: 'Sandbox S05E09', kind: 'video', mtime: 1 }, null, { title, season: 5, episode: 9 }, {}); // E9's row
  await t.flush(); await t.answer(); await t.plays(0);
  answer();
  await waiting;
  assert.deepEqual(opened, [], 'E10 never takes over E9');
});

// docs/LIBRARY-HEALTH.md "Switch copy" (a copy that plays wrong kept coming back): a copy the server passed over
// (`health_behind`: bad, switched away from, or set aside) is Play's last choice even when it is the biggest and
// holds the same place; the order was place, playable, size, so the 4K kept winning on the web.
test('Play takes the title\'s other copy over one passed over, whatever its size', () => {
  const t = setup([]);
  const copy = (id, size, behind) => ({ season: 5, episodes: [10], position: 900,
    media: { id, size, browser_playable: true }, ...(behind ? { health_behind: true } : {}) });
  t.sheet.avail.local = [copy(1, 9e9, true), copy(2, 3e9), copy(3, 1e9)];
  assert.equal(t.ctx.localFor(t.sheet.avail, target).media.id, 2);
  t.sheet.avail.local = [copy(1, 9e9), copy(2, 3e9), copy(3, 1e9)];
  assert.equal(t.ctx.localFor(t.sheet.avail, target).media.id, 1, 'control: nothing passed over, the biggest');
});
