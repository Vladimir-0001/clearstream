'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
// Browser suite using sheet_browser through the shared, bounded fixture.
const { viewingFixture, show, stream, add, availability, duration, missing, required,
  openBrowser, video, received, motion, checkResumeFrames } = require('./viewing_fixture.cjs');

// A CSS entrance or smooth scroll can put another element under a real click.
async function click(b, selector) {
  await b.waitFor(async sel => {
    const el = document.querySelector(sel);
    if (!el) return false;
    el.scrollIntoView({ block: 'center', behavior: 'instant' });
    const box = el.getBoundingClientRect();
    await new Promise(requestAnimationFrame);
    const now = el.getBoundingClientRect();
    return el.isConnected && now.top === box.top && now.left === box.left &&
      el.contains(document.elementFromPoint(now.left + now.width / 2, now.top + now.height / 2));
  }, { what: 'clickable ' + selector }, selector);
  await b.click(selector);
}

async function resumeFromHome(b, id, position) {
  // Continue can render while the banner above it is still changing height.
  // Let Home finish choosing its banner before aiming the single real click.
  const episode = id - 500;
  await b.waitFor(() => document.querySelector('#home-hero[aria-busy=false]'), { what: 'Home banner ready' });
  await click(b, `#continue-shelf button[aria-label="Resume Sandbox Harbour, S5 E${episode} · Part ${episode}"]`);
  assert.equal(await b.evaluate(() => document.querySelector('#player-dialog').open), true,
    'Resume must open the player on the first click');
  const resumed = await motion(b, id, position);
  assert.ok(Math.abs(resumed.from - position) < 2, 'Continue must resume the saved position');
}

test('search → stalled copy → exact episode → Next → fresh Continue → cancel autoplay', required, async t => {
  checkResumeFrames();
  assert.equal(missing, null);
  const fixture = viewingFixture();
  let b = await openBrowser(t, fixture.answers);
  const streams = () => [...new Set(b.requests.filter(r => r.path.endsWith('/stream')).map(r => r.path))];
  const writes = () => b.requests.filter(r => r.path.startsWith('/api/torrents') && r.path !== '/api/torrents/warm' && r.method !== 'GET');
  try {
    await click(b, '#global-q');
    await b.send('Input.insertText', { text: show.title });
    await b.key('Enter');
    await click(b, '#search-results button.card[aria-label="Sandbox Harbour, 2024"]');
    await click(b, '#title-dialog[open] .aside-block button.btn-quiet');
    await click(b, '.choice-row button[aria-label="Download 720p"]');
    assert.match(await b.evaluate(() => document.querySelector('#release-heading').innerText), /Sandbox Harbour.*S5 E10.*Part 10/);
    assert.deepEqual(writes(), []);
    await click(b, '#release-attest');
    await click(b, '#release-form button[type=submit]');
    const play = '#title-dialog button[aria-label="Play S5 E10"]';
    await b.waitFor(sel => document.querySelector(sel), {}, play);
    assert.deepEqual(streams(), []);
    await b.evaluate(sel => document.querySelector(sel).addEventListener('click', () => {
      window.playAt = performance.now();
    }, { once: true }), play);
    await click(b, play);
    // #309: the wait shows its status at once, and offers "Choose a different version" only after
    // PLAY_EMPTY_AFTER (8 s) with nothing arrived, so the way out is checked on both sides of that.
    const shown = await b.waitFor(async () => {
      await new Promise(requestAnimationFrame);
      const caption = document.querySelector('#player-dialog[open] .prep-body [role=status]');
      return caption?.getClientRects().length && { caption: caption.innerText, ms: Math.round(performance.now() - window.playAt) };
    }, { timeout: 1000, what: 'the wait status within 1 s of Play' });
    assert.ok(shown.ms <= 1000, 'wait status at ' + shown.ms + ' ms');
    // Every change to the page until 7 s after Play is looked at (no polling): a visible enabled button is a fail.
    const early = await b.evaluate(() => new Promise(resolve => {
      const seen = () => {
        const action = document.querySelector('#player-dialog[open] .prep-body button:enabled');
        if (action?.getClientRects().length) done({ action: action.innerText, ms: Math.round(performance.now() - window.playAt) });
      };
      const watch = new MutationObserver(seen);
      const until = setTimeout(() => done(null), Math.max(0, 7000 - (performance.now() - window.playAt)));
      function done(value) { watch.disconnect(); clearTimeout(until); resolve(value); }
      watch.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
      seen();
    }));
    assert.equal(early, null, 'no way out in the first 7 s');
    const first = await b.waitFor(async () => {
      await new Promise(requestAnimationFrame);
      const body = document.querySelector('#player-dialog[open] .prep-body');
      const caption = body?.querySelector('[role=status]'), action = body?.querySelector('button:enabled');
      return caption?.getClientRects().length && action?.getClientRects().length &&
        { caption: caption.innerText, action: action.innerText, ms: Math.round(performance.now() - window.playAt) };
    }, { timeout: 4000, what: 'visible wait feedback with a way out by 10 s' });
    assert.ok(first.ms <= 10000, 'way out at ' + first.ms + ' ms');
    console.log('first feedback', first);
    assert.ok(first.caption && first.ms >= 0);
    assert.match(first.action, /different version/i);
    await b.waitFor(() => document.querySelector('.prep-caption')?.innerText.includes('Looking for people'));
    assert.deepEqual(streams(), []);
    assert.deepEqual(writes().map(r => r.body.torrent_url), ['fixture-720']);
    fixture.stall();
    await motion(b, 510);
    assert.deepEqual(streams(), [stream(510)]);
    assert.deepEqual(writes().map(r => [r.method, r.path, r.body.torrent_url, r.body.play]), [
      ['POST', add, 'fixture-720', undefined], ['POST', add, 'fixture-1080', true],
    ]);
    assert.ok(b.requests.some(r => r.path === availability && new URLSearchParams(r.query).has('plan')));
    await b.key('9');
    await click(b, '.player-upnext:not([hidden]) .upnext-go[aria-label*="S5 E11"]');
    await motion(b, 511);
    await b.key('4');
    await b.waitFor(sel => document.querySelector(sel).currentTime >= 80, {}, video);
    await motion(b, 511, 80);
    await click(b, '.player-back');
    await b.waitFor(() => !document.querySelector('#player-dialog[open]'));
    await received(() => fixture.saves.get(511)?.position >= 80, 'E11 save');
    const saved = fixture.saves.get(511)?.position;
    console.log('saved E11', saved, 'errors', await b.errors(), b.unanswered);
    assert.ok(saved >= 80 && saved < 85);
    assert.deepEqual(streams(), [stream(510), stream(511)]);
    assert.equal(writes().length, 2, 'Next must not add or remove a transfer');
    assert.deepEqual(await b.errors(), []);
    assert.deepEqual(b.unanswered, []);
    await b.close();
    b = null;

    // Fresh storage rules out local checkpoints or a stale player carrying the seek.
    b = await openBrowser(t, fixture.answers);
    await resumeFromHome(b, 511, saved);
    await b.key('9');
    await b.waitFor(() => document.querySelector('.player-upnext:not([hidden]) .upnext-title')?.innerText.includes('S5 E12'));
    await b.waitFor(() => document.querySelector('.upnext-go[aria-busy=true]'), { what: 'autoplay started', timeout: 20000 });
    await received(fixture.waitingNext, 'E12 availability request');
    await click(b, '.upnext-stay');
    await b.waitFor(() => document.querySelector('.player-upnext').hidden);
    fixture.releaseNext();
    await b.waitFor(sel => document.querySelector(sel)?.ended, { what: 'E11 reaches its real end', timeout: 15000 }, video);
    assert.equal(await b.evaluate(sel => document.querySelector(sel).duration, video), duration);
    assert.equal(await b.evaluate(() => document.querySelector('#player-sub').innerText), 'S5 E11 · Part 11');
    assert.deepEqual(streams(), [stream(511)]);
    assert.deepEqual(writes(), []);
    console.log('cancelled E12', streams(), 'errors', await b.errors(), b.unanswered);
    assert.deepEqual(await b.errors(), []);
    assert.deepEqual(b.unanswered, []);
  } catch (e) {
    if (!b) throw e;
    console.log(b.requests.map(r => r.path + r.query), 'failed', await b.errors(), b.unanswered, streams(), await b.evaluate(() => [
      location.hash, (document.querySelector('#player-dialog[open], #release-dialog[open]') ||
        document.querySelector('dialog[open]') || document.body).innerText.slice(-700),
    ]));
    throw e;
  } finally { fixture.releaseNext(); await b?.close(); }
});

async function pressWhileChecking(t, run) {
  const fixture = viewingFixture({ partial: true });
  const b = await openBrowser(t, fixture.answers, '#/title/series/' + show.id);
  try {
    await click(b, '.primary-slot button[aria-label="Get and play S5 E10"]');
    await b.waitFor(() => document.querySelector('.primary-slot [aria-busy=true]'));
    // Keep the actual button as a completion signal even if Close detaches the sheet.
    await b.evaluate(() => { window.startedPlay = document.querySelector('.primary-slot [aria-busy=true]'); });
    await received(() => fixture.checks.length === 2, 'sheet and Play availability checks');
    await run(b, fixture);
    assert.deepEqual(await b.errors(), []);
    assert.deepEqual(b.unanswered, []);
  } catch (e) {
    console.log('race', fixture.checks.length, b.unanswered, await b.errors(), await b.evaluate(() =>
      (document.querySelector('#player-dialog[open]') || document.querySelector('#title-dialog[open]') || document.body).innerText));
    throw e;
  } finally { for (const answer of fixture.checks) answer(null); await b.close(); }
}

test('a late E10 availability answer cannot take over a newer E9 press', required, t =>
  pressWhileChecking(t, async (b, fixture) => {
    await click(b, '[data-ep="5:9"] button[aria-label^="Play S5 E9"]');
    fixture.checks[0](9);
    await motion(b, 509);
    fixture.checks[1](10);
    await b.waitFor(() => !window.startedPlay.hasAttribute('aria-busy'));
    await motion(b, 509);
    await click(b, '.player-back');
    await b.waitFor(() => !document.querySelector('#player-dialog[open]'));
    await received(() => fixture.saves.get(509)?.position >= 2, 'E9 exit save');
    console.log('saved E9', fixture.saves.get(509).position);
    assert.deepEqual([...fixture.saves.keys()], [509]);
    assert.deepEqual([...new Set(b.requests.filter(r => r.path.endsWith('/stream')).map(r => r.path))], [stream(509)]);
  }));

test('a closed title sheet stays quiet when the library check fails', required, t =>
  pressWhileChecking(t, async (b, fixture) => {
    await click(b, '#title-dialog .dialog-close');
    await b.waitFor(() => !document.querySelector('#title-dialog[open]'));
    fixture.checks.forEach(answer => answer(null));
    await b.waitFor(() => !window.startedPlay.hasAttribute('aria-busy'));
    assert.deepEqual((await b.announcements()).filter(a => a.region === '#toasts' && a.text), []);
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog').open), false);
  }));

test('unattended Next with an unreadable file waits for the viewer without asking for rights', required, async t => {
  const fixture = viewingFixture({ brokenNext: true });
  const b = await openBrowser(t, fixture.answers);
  try {
    await resumeFromHome(b, 510, fixture.saves.get(510).position);
    await b.key('9');
    const prompt = await b.waitFor(() => document.querySelector('dialog.modal[open] h2, .player-error h3')?.innerText,
      { what: 'automatic Next reaches the unreadable E11', timeout: 22000 });
    console.log('autoplay fallback', prompt);
    assert.equal(prompt, 'Can’t play this file');
    assert.equal(await b.evaluate(() => !!document.querySelector('dialog.modal[open]')), false);
    assert.ok(b.requests.some(r => r.path === '/api/media/511/display'));
    assert.ok(!b.requests.some(r => r.path === add));
    assert.deepEqual(await b.errors(), []);
    assert.deepEqual(b.unanswered, []);
  } catch (e) {
    console.log('unattended Next', b.requests.map(r => r.path), await b.errors(), b.unanswered,
      await b.evaluate(() => {
        const v = document.querySelector('#player-dialog[open] video');
        return { route: location.hash, src: v?.currentSrc, time: v?.currentTime, paused: v?.paused,
          seeking: v?.seeking, ready: v?.readyState, error: v?.error?.message };
      }));
    throw e;
  } finally { await b.close(); }
});
