// Native HLS in the shared iPhone player. Only the network, media events and timers are simulated.
'use strict';
const assert = require('node:assert/strict');
const { test } = require('node:test');
const { player } = require('./player_harness.js');

const english = { id: 'e0', language: 'en', forced: false, label: 'English' };
const spanish = { id: 'e1', language: 'es', forced: false, label: 'Spanish' };
const stamp = s => new Date(s * 1000).toISOString().slice(11, 23);
const cue = (at, text) => `${stamp(at)} --> ${stamp(at + 2)}\n${text}\n`;
// Match app/subtitles.py: a cold window starts eight seconds before the requested
// clock, lasts 240 seconds and guarantees coverage from the requested point.
function windowAt(at, cues) {
  const start = Math.max(0, at - 8);
  return `WEBVTT\n\nNOTE clearstream-partial\n\nNOTE clearstream-covers ${start ? at : 0} ${start + 240}\n\n`
    + cues.filter(([s]) => s >= start && s < start + 240).map(([s, line]) => cue(s, line)).join('\n');
}
function held() {
  let finish, fail;
  const reply = new Promise((resolve, reject) => { finish = resolve; fail = reject; });
  return { reply, finish, fail };
}

async function reopen({ position = 600, offset = 0, subtitle = english, list = [english, spanish],
  cues = [[600, 'Here'], [900, 'There']], first, last } = {}) {
  const t = player({ apple: true, saved: { position, duration: 1800, tracks: { subtitle } },
    info: { duration: 1800, language: 'en', audio: [{ language: 'eng', codec: 'aac', channels: 2, default: true }] },
    session: () => ({ session: 'reopened', timeline: offset ? 'event' : 'vod',
      playlist: '/api/media/hls/reopened/index.m3u8', start: offset }),
    ignore: ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'] });
  const lifecycle = new EventTarget();
  t.ctx.window.addEventListener = lifecycle.addEventListener.bind(lifecycle);
  t.ctx.window.removeEventListener = lifecycle.removeEventListener.bind(lifecycle);
  const bridge = event => lifecycle.dispatchEvent(new Event('clearstream:app-' + event));
  const { api, fetch } = t.ctx;
  const asks = [], writes = [], notices = [];
  if (last) t.storage.set('clearstream.player.subtitles.last', last);
  t.ctx.toast = message => notices.push(message);
  t.ctx.api = (url, options) => {
    if (url === '/api/media/1/subtitles') return Promise.resolve(list);
    if (url.endsWith('/tracks')) writes.push(options.json);
    return api(url, options);
  };
  t.ctx.fetch = async (url, options) => {
    if (!url.includes('/subtitles/')) return fetch(url, options);
    const query = new URL(url, 'https://unit.invalid');
    const at = Number(query.searchParams.get('at'));
    asks.push({ at, track: query.pathname.split('/').pop(), ahead: query.searchParams.has('ahead') });
    if (first && asks.length === 1) return first.reply;
    return { ok: true, text: async () => windowAt(at, cues) };
  };
  const text = () => t.elements.findLast(el => el.attrs.class === 'player-subs').textContent;
  const seek = async to => {
    t.video().currentTime = to - offset;
    t.video().emit('seeked');
    t.video().emit('timeupdate');
    await t.flush();
  };
  await t.open({ known: { movie: true } });
  await t.answer();
  t.video().duration = 1800 - offset;
  t.video().emit('loadedmetadata');
  await t.plays(position - offset);
  return Object.assign(t, { textShown: text, asks, writes, notices, jump: seek, bridge });
}

for (const shift of [0, -15, 15]) {
  test('reopen and seek use the caption clock, saved shift ' + shift, async () => {
    const t = await reopen({ subtitle: { ...english, shift }, offset: 597,
      cues: [[600 + shift, 'Here'], [900 + shift, 'There']] });
    assert.equal(t.textShown(), 'Here');
    await t.jump(900);
    assert.equal(t.textShown(), 'There');
    assert.deepEqual(t.asks.map(a => a.at), [600 + shift, 900 + shift]);
    await t.jump(600);
    assert.equal(t.textShown(), 'Here');
    assert.equal(t.asks.length, 2, 'return to a held window does not refetch');
    assert.deepEqual(t.writes, []);
  });
}

for (const result of ['success', 'refusal', 'failed window']) {
  test('zero shift, a late ' + result + ' for the old position cannot lose the new line', async () => {
    const first = held();
    const t = await reopen({ first });
    await t.jump(900);
    assert.equal(t.asks.length, 1, 'one in-flight request on the selected track');
    first.finish(result === 'refusal' ? { ok: false, status: 503 } : { ok: true, text: async () =>
      result === 'success' ? windowAt(600, [[600, 'Old']]) : 'WEBVTT\n\nNOTE clearstream-partial\n\nNOTE clearstream-failed Read interrupted\n' });
    await t.flush();
    await t.advance(0);
    assert.deepEqual(t.asks.map(a => a.at), [600, 900]);
    assert.equal(t.textShown(), 'There');
    assert.deepEqual(t.notices, []);
    assert.deepEqual(t.writes, []);
  });
}

test('near the start only the query is clamped, the delayed first line stays hidden', async () => {
  const t = await reopen({ position: 0, subtitle: { ...english, shift: -15 }, cues: [[0, 'First']] });
  assert.deepEqual(t.asks.map(a => a.at), [0]);
  assert.equal(t.textShown(), '');
  await t.jump(15);
  assert.equal(t.textShown(), 'First');
  assert.equal(t.asks.length, 1);
});

test('warm English arriving after reopen cannot undo saved Off or a later Spanish choice', async () => {
  const first = held();
  const t = await reopen({ first, last: 'en', subtitle: 'off', cues: [[600, 'Hola']] });
  assert.equal(t.textShown(), '');
  assert.ok(t.asks.every(a => a.ahead), 'nothing was selected automatically');
  await t.choose('Subtitles', 'Spanish');
  first.finish({ ok: true, text: async () => windowAt(600, [[600, 'English']]) });
  await t.flush();
  assert.equal(t.textShown(), 'Hola');
  assert.equal(t.asks.at(-1).track, 'e1.vtt');
  assert.deepEqual(t.writes.map(w => w.subtitle.id), ['e1']);
});

test('manually switching Off while a request is pending survives an old answer and a seek', async () => {
  const first = held();
  const t = await reopen({ first });
  await t.choose('Subtitles', 'Off');
  first.finish({ ok: true, text: async () => windowAt(600, [[600, 'Old']]) });
  await t.flush();
  await t.jump(900);
  assert.equal(t.textShown(), '');
  assert.equal(t.asks.length, 1);
  assert.deepEqual(t.writes.map(w => w.subtitle), ['off']);
});

test('previous player request cannot post an error into a reopened player', async () => {
  const first = held();
  const t = await reopen({ first });
  const old = t.ctx.state.player;
  await t.open({ known: { movie: true } });
  await t.answer();
  const video = t.ctx.state.player.el;
  assert.notEqual(video, old.el);
  video.duration = 1800;
  video.emit('loadedmetadata');
  video.currentTime = 600;
  video.paused = false;
  video.emit('playing');
  video.emit('timeupdate');
  await t.flush();
  assert.equal(t.textShown(), 'Here');
  first.finish({ ok: false, status: 503 });
  await t.flush();
  assert.equal(t.textShown(), 'Here');
  assert.deepEqual(t.notices, []);
  assert.deepEqual(t.writes, []);
});

test('ordinary ten-second rewind catches the line even while the first successful window is pending', async () => {
  const first = held();
  const t = await reopen({ first, cues: [[590, 'Rewind']] });
  await t.jump(590);
  assert.equal(t.asks.length, 1);
  first.finish({ ok: true, text: async () => windowAt(600, [[590, 'Rewind'], [600, 'Old']]) });
  await t.flush();
  await t.advance(0);
  assert.deepEqual(t.asks.map(a => a.at), [600, 590]);
  assert.equal(t.textShown(), 'Rewind');
});

for (const when of ['hidden', 'visible']) {
  test('app resume recovers an interrupted first caption request settling while ' + when, async () => {
    const first = held();
    const t = await reopen({ first });
    const v = t.video();
    v.readyState = 4;
    v.paused = true;
    t.document.hidden = true;
    t.bridge('suspend');
    if (when === 'hidden') first.fail(new TypeError('Load failed'));
    await t.flush();
    assert.equal(t.asks.length, 1, 'no extra request while hidden');
    t.document.hidden = false;
    t.bridge('resume');
    if (when === 'visible') first.fail(new TypeError('Load failed'));
    await t.flush();
    await t.advance(0);
    await t.plays(600);
    assert.equal(t.textShown(), 'Here');
    assert.deepEqual(t.asks.map(a => a.at), [600, 600]);
    assert.deepEqual(t.writes, []);
    assert.deepEqual(t.notices, []);
  });
}

const unreadable = { ok: false, status: 422, json: async () => ({ detail: 'Cannot read captions' }) };

for (const result of ['partial', '422']) {
  test('an HLS reload sends the new caption target before seeked after an old ' + result, async () => {
    const first = held();
    const t = await reopen({ position: 101, first, cues: [[1500, 'Far']] });
    const bar = t.elements.find(el => el.attrs.class === 'player-seek');
    bar.value = 1500;
    bar.emit('change');
    await t.flush();
    assert.equal(t.requests.length, 2, 'out of buffer, a new HLS session was requested');
    assert.equal(t.start(t.requests[1]), 1500);
    assert.deepEqual(t.asks.map(a => a.at), [101], 'share the pending request until it settles');
    first.finish(result === '422' ? unreadable : { ok: true, text: async () => windowAt(101, [[101, 'Near']]) });
    await t.flush();
    await t.advance(0, { answer: false });
    assert.deepEqual(t.asks.map(a => a.at), [101, 1500], 'no 1.5 s poll or media event needed');
    assert.deepEqual(t.notices, []);
    await t.answer();
    await t.jump(1500);
    assert.equal(t.textShown(), 'Far');
    assert.equal(t.asks.length, 2, 'landing inside the new window must not refetch');
    assert.deepEqual(t.writes, []);
  });
}

test('a current 422 after a resume retry explains the gap once and keeps earlier cues', async () => {
  const t = await reopen({ position: 101, cues: [[101, 'Near']] });
  assert.equal(t.textShown(), 'Near');
  const interrupted = held(), fetch = t.ctx.fetch, targets = [];
  t.ctx.fetch = async (url, options) => {
    if (!url.includes('/subtitles/')) return fetch(url, options);
    targets.push(Number(new URL(url, 'https://unit.invalid').searchParams.get('at')));
    return targets.length === 1 ? interrupted.reply : unreadable;
  };
  await t.jump(1500);
  t.document.hidden = true;
  t.bridge('suspend');
  interrupted.fail(new TypeError('Load failed'));
  await t.flush();
  assert.deepEqual(targets, [1500]);
  t.document.hidden = false;
  t.bridge('resume');
  await t.flush();
  assert.deepEqual(targets, [1500, 1500]);
  assert.deepEqual(t.notices, ['Cannot read captions.']);
  assert.equal(t.textShown(), '', 'no permanent loading notice');
  await t.advance(14999);
  await t.jump(1500);
  assert.equal(targets.length, 2, 'time updates and seeks cannot evade backoff');
  await t.jump(101);
  assert.equal(t.textShown(), 'Near');
  await t.advance(15001);
  assert.equal(targets.length, 2, 'no timer keeps asking for the failed window');
  await t.jump(1500);
  assert.equal(targets.length, 3, 'a later seek can ask again');
  assert.deepEqual(t.notices, ['Cannot read captions.']);
  assert.deepEqual(t.writes, []);
});

test('a stationary clock never requests the same refused window on timeupdate', async () => {
  const t = await reopen({ position: 101, cues: [[101, 'Near'], [900, 'There']] });
  assert.equal(t.textShown(), 'Near');
  const fetch = t.ctx.fetch, targets = t.asks.map(a => a.at);
  t.ctx.fetch = async (url, options) => {
    if (url.includes('/subtitles/')) {
      const at = Number(new URL(url, 'https://unit.invalid').searchParams.get('at'));
      targets.push(at);
      if (at === 1500) return unreadable;
    }
    return fetch(url, options);
  };
  await t.jump(1500);
  for (let i = 0; i < 4; i++) {
    await t.advance(15001);
    assert.equal(t.video().currentTime, 1500);
    t.video().emit('timeupdate');
    await t.flush();
  }
  assert.deepEqual(targets, [101, 1500], 'elapsed time alone cannot revive a refused window');
  assert.deepEqual(t.notices, ['Cannot read captions.']);
  assert.equal(t.textShown(), '', 'no loading notice');
  assert.equal(t.timers.some(timer => timer.fn.name === 'subtitlesAgain'), false);
  await t.jump(900);
  assert.deepEqual(targets, [101, 1500, 900], 'a different uncovered position can still load');
  assert.equal(t.textShown(), 'There');
  assert.deepEqual(t.writes, []);
});

test('ordinary playback after a 422 recovers on timeupdate alone once backoff expires', async () => {
  const t = await reopen({ position: 101, cues: [[101, 'Near'], [1501, 'Playing on']] });
  assert.equal(t.textShown(), 'Near');
  const fetch = t.ctx.fetch, targets = t.asks.map(a => a.at);
  t.ctx.fetch = async (url, options) => {
    if (url.includes('/subtitles/')) {
      const at = Number(new URL(url, 'https://unit.invalid').searchParams.get('at'));
      targets.push(at);
      if (at === 1500) return unreadable;
    }
    return fetch(url, options);
  };
  const video = t.video();
  await t.advance(1501); // let the normal window request interval elapse
  video.currentTime = 1500;
  video.emit('timeupdate');
  await t.flush();
  assert.deepEqual(t.notices, ['Cannot read captions.']);
  assert.equal(t.textShown(), '');
  await t.advance(15001);
  assert.deepEqual(targets, [101, 1500], 'no timer requested a new window');
  video.currentTime = 1501;
  video.emit('timeupdate');
  await t.flush();
  assert.deepEqual(targets, [101, 1500, 1501]);
  assert.equal(t.textShown(), 'Playing on');
  assert.deepEqual(t.notices, ['Cannot read captions.']);
  assert.deepEqual(t.writes, []);
});
