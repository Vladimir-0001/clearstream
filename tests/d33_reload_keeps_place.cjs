// Day 33 P0 (docs/STREAMING.md "Day 33: a reload keeps the place"): a reload of the player page, or closing it, must
// leave the spot the viewer was at as the saved watch point. Chrome fires `pagehide` and then `visibilitychange`
// (hidden) 3 ms later; `pagehide` ends the HLS session, which detaches the element, so its time falls to 0 while the
// session's offset stays. The second event saved that (the session's start, or 0:00 for a film played from the
// beginning) as a newer local checkpoint, and the next page took it over the NAS's right point.
//
// H1  film playing 20 s into a session that began at 580 s; the page is reloaded (pagehide, the element's time falls
//     to 0 as it does on detach, visibilitychange hidden): the checkpoint and every save stay at 600 s
// H2  the same for a film played from the beginning (session start 0): nothing is saved as 0:00 after the leave
// H3  a page kept for Back (pagehide persisted) is not ended: coming back to it saves again from where it plays
// H4  the next page's resume choice: the local checkpoint holds the true spot, so a reload comes back there
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const KEY = 'clearstream:resume:viewer:1';
const vod = (start) => (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=t${i}`, start, timeline: 'vod' });

function chrome({ start = 580, position = 580 } = {}) {
  const winListeners = new Map();
  const t = harness.player({ position, mediaEvents: true, session: vod(start) });
  t.ctx.window.addEventListener = (name, fn) => winListeners.set(name, [...(winListeners.get(name) || []), fn]);
  t.saves = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ ...(opts.json ?? {}) });
    return api(url, opts);
  };
  // Every checkpoint the page writes (it clears its own once the NAS has acknowledged the save).
  t.written = [];
  const set = t.ctx.localStorage.setItem;
  t.ctx.localStorage.setItem = (k, v) => { if (k === KEY) t.written.push(JSON.parse(v)); return set(k, v); };
  // What Chrome does on a reload: pagehide, the detached element's time falls to 0, then the page turns hidden.
  t.reload = async () => {
    t.markWritten = t.written.length; t.markSaves = t.saves.length; // what the leave itself writes and sends
    for (const fn of winListeners.get('pagehide') || []) fn({ persisted: false });
    await t.flush();
    t.video().currentTime = 0;
    t.document.hidden = true; t.document.visibilityState = 'hidden';
    for (const fn of t.docListeners.get('visibilitychange') || []) fn({});
    await t.flush();
  };
  t.leaveKept = async () => {
    for (const fn of winListeners.get('pagehide') || []) fn({ persisted: true });
    await t.flush();
  };
  return t;
}
async function playingFor(t, seconds) {
  await t.open();
  await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.currentTime = 0; v.emit('play'); v.emit('playing');
  await t.flush();
  for (let s = 1; s <= seconds; s++) { v.currentTime = s; v.emit('timeupdate'); await t.advance(1000, { answer: false }); }
}

test('H1. a reload 26 s into a session that began at 580 s leaves the checkpoint and every save at 600 s', async () => {
  const t = chrome();
  await playingFor(t, 20);
  const before = t.written.at(-1);
  assert.ok(before && Math.abs(before.position - 600) < 8, `playing at about 600 s (checkpoint ${before?.position})`);
  await t.reload();
  assert.ok(t.written.length > t.markWritten, 'the leave writes the spot');
  for (const w of t.written.slice(t.markWritten)) assert.ok(w.position >= before.position, `a checkpoint at ${w.position} s after the leave: playing at ${before.position}, the session's start is 580`);
  for (const s of t.saves.slice(t.markSaves)) assert.ok(s.position >= before.position, `a save at ${s.position} s after the leave: playing at ${before.position}, the session's start is 580`);
});

test('H2. a film played from the beginning is never saved as 0:00 by the reload', async () => {
  const t = chrome({ start: 0, position: 0 });
  await playingFor(t, 40);
  const before = t.written.at(-1);
  assert.ok(before && before.position > 30, `playing at about 40 s (checkpoint ${before?.position})`);
  await t.reload();
  assert.deepEqual(t.written.slice(t.markWritten).filter((w) => w.position < before.position), [], 'no checkpoint at 0:00 after the leave');
  assert.deepEqual(t.saves.slice(t.markSaves).filter((s) => s.position < before.position), [], 'no save at 0:00 after the leave');
});

test('H3. a page kept for Back (pagehide persisted) still saves from where it plays when it comes back', async () => {
  const t = chrome();
  await playingFor(t, 20);
  await t.leaveKept();
  const kept = t.written.at(-1).position;
  assert.ok(kept > 590, `saved at the leave: ${kept}`);
  const writes = t.written.length;
  t.document.hidden = false; t.document.visibilityState = 'visible';
  for (let s = 21; s <= 60; s++) { t.video().currentTime = s; t.video().emit('timeupdate'); await t.advance(1000, { answer: false }); }
  assert.ok(t.written.length > writes && t.written.at(-1).position > 630, `it saves again after coming back: ${t.written.at(-1).position}`);
});

test('H4. the next page opens its session at the saved spot, not at the session start', async () => {
  const t = chrome();
  await playingFor(t, 20);
  await t.reload();
  const next = harness.player({ position: 580, mediaEvents: true, session: vod(580) }); // the NAS still has the old point
  next.storage.set(KEY, JSON.stringify({ ...t.written.at(-1), updated_at: 1_700_000_030 }));
  await next.open();
  const start = /[?&]start=(\d+(?:\.\d+)?)/.exec(next.requests[0].path);
  assert.ok(start && Number(start[1]) > 590, `asks the session to start near 600 s, not 580 or 0: ${next.requests[0].path}`);
});
