'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
// Browser suite using sheet_browser through the shared, bounded fixture.
const { viewingFixture, motion, openBrowser, required, received } = require('./viewing_fixture.cjs');

function assertResumeRequests(requests) {
  // At 170 s the 175 s credits are close enough to warm the ready next episode.
  // getAll distinguishes an absent play parameter from an empty or repeated one.
  const plans = requests.filter(r => r.path.endsWith('/playback-info'));
  assert.deepEqual(plans.map(r => [r.method, r.path, new URLSearchParams(r.query).getAll('play')]), [
    ['GET', '/api/media/510/playback-info', ['1']],
    ['GET', '/api/media/511/playback-info', []],
  ]);
  const streams = requests.filter(r => r.path.endsWith('/stream'));
  assert.deepEqual([...new Set(streams.map(r => r.path))], ['/api/media/510/stream']);
  assert.deepEqual(requests.filter(r => r.path === '/api/playback/511' && r.method !== 'GET'), []);
}

function checkRequestControls() {
  const start = { method: 'GET', path: '/api/media/510/playback-info', query: '?hevc=true&play=1' };
  const warm = { method: 'GET', path: '/api/media/511/playback-info', query: '?hevc=true' };
  const stream = { method: 'GET', path: '/api/media/510/stream' };
  const normal = [start, stream, warm, stream]; // two ranges of the same episode
  assertResumeRequests(normal);
  const invalid = {
    'active E11': [start, stream, { ...warm, query: '?play=1' }],
    'duplicate E10': [start, ...normal],
    'E11 stream': [...normal, { method: 'GET', path: '/api/media/511/stream' }],
    'E11 save': [...normal, { method: 'PUT', path: '/api/playback/511' }],
  };
  for (const [reason, requests] of Object.entries(invalid)) {
    assert.throws(() => assertResumeRequests(requests), assert.AssertionError, reason);
  }
  console.log('rejected controls', Object.keys(invalid));
}

test('one Resume press survives the empty library answer between down and up', required, async t => {
  checkRequestControls();
  const fixture = viewingFixture({ holdLibrary: true });
  const b = await openBrowser(t, fixture.answers);
  try {
    await received(fixture.libraryPending, 'Home library request');
    const button = '#continue-shelf button[aria-label="Resume Sandbox Harbour, S5 E10 · Part 10"]';
    const point = await b.waitFor(async sel => {
      const el = document.querySelector(sel);
      // The page enters from 8 px below its resting position. Its animation
      // can still be pending even when two consecutive boxes match.
      if (!el || el.closest('.view').getAnimations().some(a => a.pending || a.playState === 'running')) return false;
      const box = el.getBoundingClientRect();
      const x = box.x + box.width / 2, y = box.y + box.height / 2;
      for (let i = 0; i < 2; i++) {
        await new Promise(requestAnimationFrame);
        const r = el.getBoundingClientRect();
        if (r.x !== box.x || r.y !== box.y || r.width !== box.width || r.height !== box.height ||
            !el.contains(document.elementFromPoint(x, y))) return false;
      }
      window.eventsSeen = [];
      for (const type of ['pointerdown', 'pointerup', 'click', 'loadstart']) {
        addEventListener(type, e => {
          if (type === 'loadstart' && !e.target.matches('#player-dialog video')) return;
          window.eventsSeen.push({ type, trusted: e.isTrusted, resume: el.contains(e.target),
            x: e.clientX, y: e.clientY, top: el.getBoundingClientRect().top, ms: e.timeStamp });
        }, true);
      }
      return { x, y };
    }, { what: 'stable, exposed E10 Resume before the library answer' }, button);
    const mouse = type => b.send('Input.dispatchMouseEvent', {
      type, ...point, button: 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: 1,
    });
    await mouse('mousePressed');
    const [down] = await b.evaluate(async (sel, { x, y }) => {
      await new Promise(requestAnimationFrame);
      const el = document.querySelector(sel);
      return el?.contains(document.elementFromPoint(x, y)) ? window.eventsSeen : [];
    }, button, point);
    assert.ok(down?.trusted && down.type === 'pointerdown' && down.resume, 'press landed on Resume');
    assert.ok(fixture.libraryPending(), 'library must still be loading under the pointer');
    fixture.releaseLibrary();
    // Observe network completion and give the page a paint. A fix may defer the
    // layout change until release, so never wait for the banner to change.
    const responseEnd = await b.waitFor(async url => {
      const [answer] = performance.getEntriesByName(new URL(url, location.href).href, 'resource');
      if (!answer) return false;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      return answer.responseEnd;
    }, { what: 'empty library response before release' }, fixture.libraryUrl);
    await mouse('mouseReleased');
    const { events, open } = await b.evaluate(() => ({
      events: window.eventsSeen, open: document.querySelector('#player-dialog').open,
    }));
    console.log('Resume input', events, 'library response at', responseEnd);
    const up = events.find(e => e.type === 'pointerup');
    assert.ok(up?.trusted && up.resume && up.x === down.x && up.y === down.y, 'release landed on Resume');
    assert.ok(down.ms < responseEnd && responseEnd < up.ms, 'library answered during the press');
    assert.ok(open, 'one press at the original position must open the player');
    assert.ok(events.some(e => e.type === 'click' && e.trusted && e.resume), 'trusted click landed on Resume');
    const frames = await motion(b, 510, 170);
    assert.ok(Math.abs(frames.from - 170) < 2);
    const eventsSeen = await b.evaluate(() => window.eventsSeen.map(e => e.type));
    assert.deepEqual(eventsSeen.filter(type => type !== 'loadstart'), ['pointerdown', 'pointerup', 'click']);
    assert.equal(eventsSeen.filter(type => type === 'loadstart').length, 1);
    const trace = b.requests.filter(r => r.path.endsWith('/playback-info') ||
      r.path.endsWith('/stream') || r.path === '/api/playback/511');
    console.log('Resume requests', trace.map(r => r.method + ' ' + r.path + r.query),
      'errors', await b.errors(), 'unanswered', b.unanswered);
    assertResumeRequests(b.requests);
    assert.equal(fixture.saves.has(511), false);
    assert.deepEqual(await b.errors(), []);
    assert.deepEqual(b.unanswered, []);
  } finally { fixture.releaseLibrary(); await b.close(); }
});
