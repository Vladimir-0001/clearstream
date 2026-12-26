'use strict';
// P0 cold reopen position (docs/PHONE-REOPEN.md). The real openPlayer and flushResumeCheckpoints in one page.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/phone_reopen.cjs
// Closing and reopening the phone app skipped ahead or lost the subtitles. A phone killed after a rewind (80 s) keeps
// that point only on the device; the NAS still has the older 180 s. On the next start enterApp sends the device's
// points (flushResumeCheckpoints) while the screen restores (route). The player reads the NAS's point (GET
// /api/playback/ID, or the title page's warm copy of it) and then the device's. When the flush is acknowledged
// between the two, the device's copy is gone and the old NAS answer wins: the film skips ahead to 180 s, and the
// player's next save writes 180 s over the rewind.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const NOW = 1_700_000_000; // the harness clock, seconds (its NAS clock agrees: server_time)
const KEY = (user = 'viewer') => `clearstream:resume:${user}:1`;
const DURATION = 5657.12;

function reopened({ user = 'viewer', local = 80, localAt = NOW - 30, server = 180, serverAt = NOW - 3600, warm = false, holdPuts = false, keeps = false } = {}) {
  const t = harness.player({ position: server });
  const { ctx, storage } = t;
  ctx.state.csrf = 'tok';
  ctx.state.username = user;
  ctx.state.view = 'watch';
  ctx.sessionGeneration = 1;
  ctx.state.resumeAcked = new Map(); // the page's own (state literal, accountStores)
  ctx.state.resumeSeq = 0;
  ctx.forgetHome = () => {};
  ctx.loadContinue = () => {};
  ctx.encodeURIComponent = encodeURIComponent;
  ctx.localStorage = {
    get length() { return storage.size; },
    key: (i) => [...storage.keys()][i] ?? null,
    getItem: (k) => storage.get(k) ?? null,
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  };
  storage.set(KEY('viewer'), JSON.stringify({ position: local, duration: DURATION, updated_at: localAt }));
  // The NAS: a GET is held until the test lets it answer (`release`), with what it held when it was asked.
  t.nasPoint = { position: server, duration: DURATION, updated_at: serverAt };
  t.puts = [];
  t.held = [];
  t.heldPuts = [];
  t.getFails = false;
  t.failWith = {};
  t.holdPuts = holdPuts;
  t.gets = 0;
  // The NAS's save (playback.py save): the newer observation wins. `keeps`: a protected short play (a few seconds from
  // the start over a point well in) is kept apart and the NAS keeps its point, and still answers 204.
  const apply = (json) => {
    const at = Math.min(json.observed_at ?? NOW, NOW);
    if (!keeps && at >= t.nasPoint.updated_at) t.nasPoint = { position: json.position, duration: json.duration, updated_at: at };
  };
  const base = ctx.api;
  ctx.api = (url, opts = {}) => {
    if (url === '/api/playback/1' && opts.method === 'PUT') {
      t.puts.push(opts.json);
      // `holdPuts`: the acknowledgement comes late, when the test says. By default the NAS keeps that write apart (an
      // old session's); `ack(i, true)` saves it as it answers.
      if (t.holdPuts) return new Promise((resolve) => t.heldPuts.push((saved) => { if (saved) apply(opts.json); resolve(null); }));
      apply(opts.json);
      return Promise.resolve(null);
    }
    if (url === '/api/playback/1') {
      t.gets++;
      // `getFails`: every ask fails, or a function of the ask's number (1 = the first) says which; `failWith`, how (a 503
      // with Retry-After by default: api()'s error carries it as `retryAfter`; status 0 is a dropped connection).
      if (typeof t.getFails === 'function' ? t.getFails(t.gets) : t.getFails) {
        const how = { status: 503, retryAfter: 1, ...t.failWith };
        return new Promise((resolve, reject) => t.held.push(() => reject(Object.assign(new Error('busy'), how))));
      }
      const snapshot = { ...t.nasPoint, server_time: NOW }; // what the NAS held as it was asked
      return new Promise((resolve) => t.held.push(() => resolve(snapshot)));
    }
    return base(url, opts);
  };
  // The title page opens (the real warmPlayback, takeWarmStart): its own ask of the NAS's point, before the flush
  // unless a test opens it later with `t.warm()`.
  t.warm = () => {
    if (!ctx.warmStarts) {
      Object.assign(ctx, { hevcParam: () => '', preloadPlayerEngine: () => {} });
      vm.runInContext(harness.between('const warmedPlayback = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md')
        + 'globalThis.warmStarts = warmStarts;', ctx);
    }
    ctx.warmPlayback({ id: 1 });
  };
  if (warm) t.warm();
  vm.runInContext(harness.between('async function flushResumeCheckpoints(', 'function enterApp(')
    + harness.between('async function putCheckpoint(', '// Day 29 P0 (docs/STREAMING.md'), ctx);
  // Answer every GET asked so far, and any asked again meanwhile, until none waits.
  t.release = async () => { while (t.held.length) { for (const go of t.held.splice(0)) go(); await t.flush(); } };
  // Answer the held PUT `i` (its acknowledgement lands now); `saved`: the NAS saved it as it answered.
  t.ack = async (i, saved = true) => { t.heldPuts[i](saved); await t.flush(); };
  t.startAt = (i = 0) => t.start(t.requests[i]);
  // Let the player's asks of the point run their course: answer each, and let its waits between asks pass.
  t.settle = async () => { for (let i = 0; i < 4; i++) { await t.release(); await t.advance(2100, { answer: false }); } };
  // The player plays on and saves where it is: every later write.
  t.playsOn = async () => { await t.plays(1); t.video().emit('seeked'); await t.flush(); return t.puts.slice(1).map((p) => p.position); };
  return t;
}

test('R1. cold reopen on the watch screen: the boot flush acknowledged while the player waits on the NAS keeps the rewind (80 s, not the stale 180 s)', async () => {
  const t = reopened();
  await t.open(); // route() restores the watch screen: openPlayer asks the NAS (held)
  await t.ctx.flushResumeCheckpoints(); // enterApp's flush, concurrently: the rewind reaches the NAS
  assert.deepEqual(t.puts.map((p) => p.position), [80], 'the rewind is sent');
  assert.equal(t.storage.has(KEY()), false, 'and the device forgets it once acknowledged');
  await t.release(); // the NAS's answer from before the flush: 180 s
  assert.equal(t.requests.length, 1, 'the session is asked for');
  assert.ok(Math.abs(t.startAt() - 80) < 15, `starts near the rewind at 80 s, not the stale 180 s: start=${t.startAt()}`);
  await t.plays(1); // it plays, and saves where it is (journey team, fb65d1db: the reopen wrote 180.263 back)
  t.video().emit('seeked');
  await t.flush();
  const later = t.puts.slice(1).map((p) => p.position);
  assert.ok(later.length > 0, 'the player saves its point');
  assert.ok(later.every((at) => at < 170), `no save writes the stale point over the rewind: ${later}`);
});

test('R2. Home Continue / title page: a warm NAS answer taken before the flush does not skip ahead past the rewind', async () => {
  const t = reopened({ warm: true });
  await t.ctx.flushResumeCheckpoints();
  assert.equal(t.storage.has(KEY()), false);
  await t.open();
  await t.release();
  assert.ok(Math.abs(t.startAt() - 80) < 15, `starts near the rewind at 80 s: start=${t.startAt()}`);
});

test('R3. a newer save from another screen, after the flush, still wins over the flushed point', async () => {
  const t = reopened({ localAt: NOW - 600 });
  await t.ctx.flushResumeCheckpoints();
  t.nasPoint = { position: 2400, duration: DURATION, updated_at: NOW - 60 }; // the laptop saved after the phone's point
  await t.open();
  await t.release();
  assert.ok(Math.abs(t.startAt() - 2400) < 15, `the newer save from another screen wins: start=${t.startAt()}`);
});

test('R4. another account on the same device never resumes from this account\'s flushed point', async () => {
  const t = reopened();
  await t.ctx.flushResumeCheckpoints();
  t.ctx.state.username = 'other';
  t.nasPoint = { position: 180, duration: DURATION, updated_at: NOW - 3600 }; // the other account's own NAS point
  await t.open();
  await t.release();
  assert.ok(Math.abs(t.startAt() - 180) < 15, `the other account starts at its own NAS point: start=${t.startAt()}`);
});

test('R5. a late acknowledgement from a session that has ended (sign-out, the same name signed in again) never revives its point', async () => {
  const t = reopened({ holdPuts: true });
  const flushing = t.ctx.flushResumeCheckpoints(); // the old session's flush: its PUT is still on the way
  await t.flush();
  assert.equal(t.heldPuts.length, 1, 'the rewind is on its way');
  // Sign-out (showAuth: clearResponses empties the page's stores, forgetResumeCheckpoints the device's points), then
  // an account of the same name signs in: a new session with nothing saved on the NAS.
  t.ctx.sessionGeneration++;
  t.ctx.state.resumeAcked.clear();
  t.storage.delete(KEY());
  t.nasPoint = { position: 0, duration: 0, updated_at: 0 };
  await t.open(); // the new session opens the film: it asks the NAS (held)
  for (const go of t.heldPuts.splice(0)) go(); // the old session's acknowledgement lands now
  await flushing;
  await t.flush();
  assert.equal(t.ctx.state.resumeAcked.size, 0, 'the old session\'s acknowledgement is not kept');
  await t.release();
  assert.ok(t.startAt() < 15, `the new session starts from the beginning, not the old session's 80 s: start=${t.startAt()}`);
});

for (const [name, fails] of [['fails', true], ['answers an empty point', false]]) {
  test(`R6. a later open, after the flushed point was superseded, never revives it when the NAS ${name}`, async () => {
    const t = reopened();
    await t.ctx.flushResumeCheckpoints(); // 80 s acknowledged
    await t.advance(600000, { answer: false }); // ten minutes on: it was watched on, then finished (the NAS cleared it)
    t.nasPoint = { position: 0, duration: 0, updated_at: 0 };
    t.getFails = fails;
    await t.open(); // a fresh open, asked after the acknowledgement
    await t.settle();
    // An NAS that keeps failing leaves the point unknown (docs/PHONE-REOPEN.md "Unknown place"): the card, no session.
    if (fails) assert.equal(t.card()?.title, 'Couldn’t find where you left off');
    else assert.ok(t.startAt() < 15, `the superseded 80 s is not revived: start=${t.startAt()}`);
    assert.equal(t.puts.length, 1, 'and nothing is written over the NAS\'s point');
  });
}

// R1 review (docs/PHONE-REOPEN.md "R1"). A 204 is not proof the NAS took the point, and acknowledgements can land in
// any order: the page counts its asks and acknowledgements in one sequence (state.resumeSeq), and a NAS answer asked
// before an acknowledgement of this title is asked again, as long as one lands while it is asked.
const reconnect = (t, position, updatedAt) => {
  // The phone reconnects with a newer point than the boot flush's (the exit save of the session after it).
  const raw = JSON.stringify({ position, duration: DURATION, updated_at: updatedAt });
  t.storage.set(KEY(), raw);
  t.ctx.state.exitSave = { key: KEY(), raw, clear() { t.ctx.state.exitSave = null; } };
  return t.ctx.flushResumeCheckpoints(KEY());
};

test('R7. reversed acknowledgements: the boot flush (340 s) answered after the newer reconnect (210 s) never wins', async () => {
  const t = reopened({ holdPuts: true, local: 340, localAt: NOW - 100 });
  const boot = t.ctx.flushResumeCheckpoints();
  await t.flush();
  await t.advance(2000, { answer: false });
  const newer = reconnect(t, 210, NOW - 1);
  await t.flush();
  await t.open(); // asks the NAS while both writes are on their way
  assert.equal(t.heldPuts.length, 2);
  await t.ack(1); // the NAS takes the newer 210 s and says so
  await newer;
  await t.advance(100, { answer: false });
  await t.ack(0); // then the old boot write's answer: the NAS kept 210 s (older observation)
  await boot;
  assert.equal(t.nasPoint.position, 210);
  await t.release();
  assert.ok(Math.abs(t.startAt() - 210) < 15, `starts at the newer 210 s, not the older 340 s: start=${t.startAt()}`);
  const later = await t.playsOn();
  assert.ok(later.length > 0 && later.every((at) => at < 300), `no save writes the older point over 210 s: ${later}`);
});

test('R7b. the newer acknowledgement lands while the NAS is asked again: it is asked once more', async () => {
  const t = reopened({ holdPuts: true, local: 340, localAt: NOW - 100 });
  const boot = t.ctx.flushResumeCheckpoints();
  await t.flush();
  await t.advance(2000, { answer: false });
  const newer = reconnect(t, 210, NOW - 1);
  await t.flush();
  await t.open();
  await t.ack(0); // the boot write lands first: 340 s
  await boot;
  for (const go of t.held.splice(0)) go(); // the first answer (180 s): asked before it, so asked again (held)
  await t.flush();
  assert.equal(t.held.length, 1, 'asked again');
  assert.equal(t.nasPoint.position, 340);
  await t.advance(100, { answer: false });
  await t.ack(1); // the newer 210 s lands while that ask waits (it read 340 s)
  await newer;
  await t.release();
  assert.ok(Math.abs(t.startAt() - 210) < 15, `starts at the newer 210 s: start=${t.startAt()}`);
});

for (const [name, before] of [['asked before the answer', true], ['opened after it', false]]) {
  test(`R8. a protected short play: 204 without saving keeps the NAS's 2400 s (${name})`, async () => {
    const t = reopened({ holdPuts: true, keeps: true, local: 9.8, server: 2400 });
    const boot = t.ctx.flushResumeCheckpoints();
    await t.flush();
    if (before) await t.open();
    await t.advance(100, { answer: false });
    await t.ack(0); // 204: the NAS kept 2400 s apart from the 9.8 s
    await boot;
    await t.advance(100, { answer: false });
    if (!before) await t.open();
    await t.release();
    assert.ok(Math.abs(t.startAt() - 2400) < 15, `starts at the NAS's 2400 s: start=${t.startAt()}`);
    const later = await t.playsOn();
    assert.ok(later.length > 0 && later.every((at) => at > 2000), `nothing near the start is written over 2400 s: ${later}`);
  });
}

test('R9. an open in the same tick as the acknowledgement takes the NAS\'s answer, empty included (no 80 s)', async () => {
  const t = reopened();
  await t.ctx.flushResumeCheckpoints();
  t.nasPoint = { position: 0, duration: 0, updated_at: 0 }; // finished on another screen: the NAS cleared it
  await t.open();
  await t.release();
  assert.ok(t.startAt() < 15, `the acknowledged 80 s is not revived: start=${t.startAt()}`);
});

test('R10. a warm answer and an acknowledgement with time between: before it, asked again; after it, used at once', async () => {
  const t = reopened({ warm: true });
  await t.advance(100, { answer: false });
  await t.ctx.flushResumeCheckpoints();
  await t.advance(100, { answer: false });
  await t.open();
  await t.release();
  assert.equal(t.gets, 2, 'the warm answer from before the flush is asked again');
  assert.ok(Math.abs(t.startAt() - 80) < 15, `starts near the rewind at 80 s: start=${t.startAt()}`);
  const fresh = reopened();
  await fresh.ctx.flushResumeCheckpoints();
  await fresh.advance(100, { answer: false });
  fresh.warm(); // the title page opens after the flush: its answer already has the 80 s
  await fresh.advance(100, { answer: false });
  await fresh.open();
  await fresh.release();
  assert.equal(fresh.gets, 1, 'a warm answer from after the flush starts at once (its own ask only)');
  assert.ok(Math.abs(fresh.startAt() - 80) < 15, `start=${fresh.startAt()}`);
});

test('R11. the player\'s last save, answered while the same film opens again, is not lost to that open\'s older answer', async () => {
  const t = reopened();
  await t.ctx.flushResumeCheckpoints();
  await t.advance(1000, { answer: false });
  await t.open();
  await t.release();
  await t.plays(1);
  t.holdPuts = true; // from here the NAS answers the player's saves late
  await t.keepsPlaying(220); // the film plays on to 300 s
  await t.advance(6000, { answer: false });
  await t.open(); // the film opens again (the player closes with its last save): the NAS still holds 81 s
  const last = t.puts.at(-1).position;
  assert.ok(last > 290, `the player's last save: ${last}`);
  for (let i = 0; i < t.heldPuts.length; i++) await t.ack(i); // its saves land, in order
  await t.release();
  const start = t.startAt(t.requests.length - 1);
  assert.ok(Math.abs(start - last) < 15, `the new open starts at the player's ${last} s, not 81 s: start=${start}`);
});

// Unknown place (docs/PHONE-REOPEN.md "Unknown place"). A failed ask of the saved point (GET /api/playback/ID: a 503, a
// 500, a dropped connection) was taken as 0:00: the film opened at the start, and once it had played ~30 s the NAS took
// that as a start over (playback.py _started_over) and wrote it over a 40:00 point. Now a failed ask is asked again;
// still failing, the point is unknown: a card says so, and nothing is saved.
const away = (options = {}) => {
  const t = reopened({ server: 2400, ...options });
  t.storage.delete(KEY()); // nothing newer on this device
  return t;
};
const LOST = 'Couldn’t find where you left off';

for (const [name, failWith] of [['a busy 503 (Retry-After: 1)', {}], ['a 500', { status: 500, retryAfter: null }], ['a dropped connection', { status: 0, retryAfter: null }]]) {
  for (const warm of [false, true]) {
    test(`U1. a lasting failure to ask the point (${name}${warm ? ', the Home Continue warm ask' : ''}) is never 0:00 and never saved over 40:00`, async () => {
      const t = away();
      t.getFails = true;
      t.failWith = failWith;
      if (warm) t.warm(); // the shelf's ask at page load fails first
      await t.open();
      await t.settle();
      assert.equal(t.gets, 3, 'asked three times');
      assert.equal(t.requests.length, 0, 'no film starts from a guessed point');
      const card = t.card();
      assert.equal(card?.title, LOST);
      assert.deepEqual(card.buttons, ['Play from the start', 'Try again', 'Close']);
      await t.advance(60000, { answer: false });
      assert.deepEqual(t.puts, [], 'nothing is saved');
      assert.equal(t.nasPoint.position, 2400, 'the 40:00 point stays');
    });
  }
}

test('U2. a brief failure (one 503 with Retry-After: 1) recovers by itself: the film resumes at 40:00, no card', async () => {
  for (const warm of [false, true]) {
    const t = away();
    t.getFails = (n) => n === 1;
    if (warm) t.warm();
    await t.open();
    await t.release();
    assert.equal(t.requests.length, 0, 'it waits the second the server asked for');
    await t.advance(1000, { answer: false });
    await t.release();
    assert.equal(t.gets, 2);
    assert.equal(t.card(), undefined, 'no card');
    assert.ok(Math.abs(t.startAt() - 2400) < 15, `resumes at 40:00: start=${t.startAt()}`);
  }
});

test('U3. "Play from the start" on the card plays from 0:00 and saves nothing over 40:00', async () => {
  const t = away();
  t.getFails = true;
  await t.open();
  await t.settle();
  assert.equal(t.card()?.title, LOST);
  const asked = t.gets;
  t.document.activeElement.attrs.onclick(); // the card's own way on, focused
  await t.flush();
  assert.equal(t.gets, asked, 'it does not wait on the NAS again');
  assert.ok(t.startAt() < 15, `plays from the start: start=${t.startAt()}`);
  await t.plays(1);
  await t.keepsPlaying(60);
  await t.advance(6000, { answer: false });
  assert.deepEqual(t.puts, [], 'nothing is saved');
  assert.equal(t.storage.has(KEY()), false, 'not even on this device');
  assert.equal(t.nasPoint.position, 2400);
});

test('U4. the re-ask only fails (a point of this page\'s was acknowledged while it asked): the card, not 0:00', async () => {
  const t = reopened();
  await t.open();
  await t.ctx.flushResumeCheckpoints(); // 80 s acknowledged after the first ask: asked again
  t.getFails = (n) => n > 1;
  await t.settle();
  assert.equal(t.gets, 4, 'the first ask, then the re-ask three times');
  assert.equal(t.requests.length, 0);
  assert.equal(t.card()?.title, LOST);
  assert.equal(t.puts.length, 1, 'only the flushed 80 s');
});

test('U5. a lasting failure leaves the rest as it was: a newer point on this device, and a film handed over', async () => {
  const t = reopened({ server: 2400 }); // this device's newer 80 s, not yet sent
  t.getFails = true;
  await t.open();
  await t.settle();
  assert.equal(t.card(), undefined, 'no card');
  assert.ok(Math.abs(t.startAt() - 80) < 15, `this device's point: start=${t.startAt()}`);
  const handed = away();
  handed.getFails = true;
  await handed.open({ at: 1200 }); // Static Play: where it was on the other screen
  await handed.settle();
  assert.equal(handed.card(), undefined, 'no card');
  assert.ok(Math.abs(handed.startAt() - 1200) < 15, `where it was handed over: start=${handed.startAt()}`);
});

test('U6. a healthy open asks once and starts at once', async () => {
  const t = away();
  await t.open();
  await t.release();
  assert.equal(t.gets, 1);
  assert.equal(t.elapsed(), 0, 'no wait');
  assert.ok(Math.abs(t.startAt() - 2400) < 15, `start=${t.startAt()}`);
});
