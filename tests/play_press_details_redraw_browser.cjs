'use strict';
// A press on the title sheet's waiting Play ("Get & play") held while the title's details arrive (docs/UI.md "Play
// held across the details' redraw"). A sheet opened from a card first draws from the card (the preview), then redraws
// from the details. That redraw built a new row and moved Play into it before the row was in the page, so Play left the
// page under the held press: no click, the press not kept, nothing played once the library answered.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/play_press_details_redraw_browser.cjs
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: 'A test film.', poster: null, backdrop: null,
  genres: [], cast: [], directors: [], episodes: [], runtime: '112 min' };
const MEDIA = { id: 42, title: 'Sandbox.Film.2024.1080p.mkv', rel_path: 'Films/Sandbox.Film.2024.1080p.mkv', kind: 'video', size: 2e9,
  browser_playable: true, mime: 'video/mp4' };
const OWN = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const CARD = { ...FILM, episodes: undefined, cast: undefined, directors: undefined };
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';
const SPACE = { key: ' ', code: 'Space', windowsVirtualKeyCode: 32 };

const held = () => { let answer; const p = new Promise((r) => { answer = r; }); return [() => p, answer]; };
const answers = (title, avail) => ({ '/api/entertainment/recommendations': { hero: null, for_you: [CARD], explore: [] },
  [`/api/entertainment/title/movie/${FILM.id}`]: title, [`/api/entertainment/availability/movie/${FILM.id}`]: avail,
  [`/api/playback/${MEDIA.id}`]: { position: 0, duration: 0, updated_at: 0, server_time: Date.now() / 1000 } });
const redrawn = () => document.querySelector('#title-dialog .hero-actions') !== window.__row;

// Home, a card, and its sheet's Play still waiting ("Get & play"), drawn from the card with the details held back.
async function waiting(b) {
  // Headless Chrome's window loses focus by itself 2 to 4 s into a held press (seen with no input and no answer), and a
  // lost window is one of the ways a press ends: the page keeps focus here as the viewer's window would.
  await b.send('Emulation.setFocusEmulationEnabled', { enabled: true });
  await b.open('#/home');
  // Home's row first draws below where it settles (one frame), then slides up into place: a click aimed at the card
  // before that lands on the rail or the shelf (1 run in 3 here), so the click waits for the card to stand still.
  const card = await b.waitFor(() => new Promise((done) => {
    const box = () => { const r = document.querySelector('.shelf .card')?.getBoundingClientRect(); return r?.width ? [r.x + r.width / 2, r.y + r.height / 2] : null; };
    const a = box();
    requestAnimationFrame(() => requestAnimationFrame(() => { const z = box(); done(a && z && a[0] === z[0] && a[1] === z[1]
      && !document.querySelector('#view-home').getAnimations({ subtree: true }).some((x) => x.playState === 'running'
        && x.effect.getComputedTiming().iterations !== Infinity) ? { x: z[0], y: z[1] } : null); }));
  }), { what: 'Home\'s card standing still' });
  for (const type of ['mousePressed', 'mouseReleased']) await b.send('Input.dispatchMouseEvent', { type, ...card, button: 'left', clickCount: 1 });
  return await b.waitFor((sel) => {
    const play = document.querySelector(sel);
    if (!play?.matches('.is-pending') || document.querySelector('#title-dialog').getAnimations({ subtree: true })
      .some((a) => a.playState === 'running' && a.effect.getComputedTiming().iterations !== Infinity)) return null;
    // The row drawn from the card, and Play in it: the details' redraw replaces the one and must keep the other.
    window.__row = document.querySelector('#title-dialog .hero-actions');
    window.__play = play;
    window.playerOpens = 0;
    new MutationObserver(() => { if (document.querySelector('#player-dialog').open) window.playerOpens += 1; })
      .observe(document.querySelector('#player-dialog'), { attributes: true, attributeFilter: ['open'] });
    const r = play.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2, word: play.textContent.trim() };
  }, { what: 'Play waiting, drawn from the card' }, PRIMARY);
}

// `how`: mouse, touch or Space (Enter clicks on keydown, before any redraw can land in the press).
for (const how of ['mouse', 'touch', 'space']) {
  test(`a ${how} press on the waiting Play, held across the details' redraw, plays exactly once`, { skip, timeout: 60000 }, async () => {
    const [title, sendTitle] = held(), [avail, sendAvail] = held();
    const b = await launch({ answers: answers(title, avail) });
    try {
      const at = await waiting(b);
      assert.equal(at.word, 'Get & play', 'the press starts on the waiting button');
      if (how === 'mouse') await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: at.x, y: at.y, button: 'left', clickCount: 1 });
      if (how === 'touch') {
        await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
        await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: at.x, y: at.y }] });
      }
      if (how === 'space') {
        await b.evaluate(() => window.__play.focus());
        await b.send('Input.dispatchKeyEvent', { type: 'keyDown', ...SPACE, text: ' ' });
      }
      sendTitle(FILM);
      // The details really reached the page inside the press (else this tests nothing), then two frames for the
      // redraw they bring. Before the fix it landed here, under the press; the sheet now keeps it for the release.
      await b.waitFor((id) => performance.getEntriesByType('resource').some((e) => e.name.includes(`/title/movie/${id}`) && e.responseEnd > 0),
        { what: 'the details\' answer in the page' }, FILM.id);
      await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      const during = await b.evaluate(() => ({ redrawn: document.querySelector('#title-dialog .hero-actions') !== window.__row,
        inPage: window.__play.isConnected, opens: window.playerOpens }));
      assert.equal(during.opens, 0, 'nothing plays while the press is held');
      if (how === 'mouse') await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: at.x, y: at.y, button: 'left', clickCount: 1 });
      if (how === 'touch') await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      if (how === 'space') await b.send('Input.dispatchKeyEvent', { type: 'keyUp', ...SPACE });
      // The details still arrive: drawn once the press ends.
      await b.waitFor(redrawn, { what: 'the details\' redraw' });
      sendAvail(OWN);
      await b.waitFor(() => window.playerOpens > 0, { what: `the player (during the press: ${JSON.stringify(during)}; before the fix the redraw moved Play out of the page under the press, so no click)` });
      await new Promise((r) => setTimeout(r, 1500)); // nothing presses it a second time meanwhile
      assert.equal(await b.evaluate(() => window.playerOpens), 1, 'exactly one press');
      assert.equal(await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary') === window.__play), true,
        'the same Play, redrawn in place');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

// The press that holds the details back must never keep them: each way a press ends without a click lets them in while
// the button is still down (or the finger still on the glass), and a press nobody lets go of gives way after 5 s.
const ENDS = {
  'dragged off the button': async (b) => b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 4, y: 4, button: 'left', buttons: 1 }),
  'touch cancelled': async (b) => b.send('Input.dispatchTouchEvent', { type: 'touchCancel', touchPoints: [] }),
  'focus lost': async (b) => b.evaluate(() => document.activeElement.blur()),
  'another key let go': async (b) => b.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Shift', code: 'ShiftLeft', windowsVirtualKeyCode: 16 }),
  'never let go': async () => {},
};
for (const [end, act] of Object.entries(ENDS)) {
  test(`a press on the waiting Play that ends without a click (${end}) never keeps the details out`, { skip, timeout: 60000 }, async () => {
    const [title, sendTitle] = held();
    const b = await launch({ answers: answers(title, held()[0]) });
    try {
      const at = await waiting(b);
      const pressed = Date.now();
      if (end === 'touch cancelled') {
        await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
        await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: at.x, y: at.y }] });
      } else if (end === 'focus lost' || end === 'another key let go') {
        await b.evaluate(() => window.__play.focus());
        await b.send('Input.dispatchKeyEvent', { type: 'keyDown', ...SPACE, text: ' ' });
      } else {
        await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: at.x, y: at.y, button: 'left', clickCount: 1 });
      }
      sendTitle(FILM);
      await b.waitFor((id) => performance.getEntriesByType('resource').some((e) => e.name.includes(`/title/movie/${id}`) && e.responseEnd > 0),
        { what: 'the details\' answer in the page' }, FILM.id);
      await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      assert.equal(await b.evaluate(redrawn), false, 'the press keeps the details for its release');
      await act(b);
      // Well inside the 5 s cap, so only the press's own end can have let the details in (not the cap behind it).
      await b.waitFor(redrawn, { what: `the details' redraw once the press ${end}`, timeout: end === 'never let go' ? 10000 : 3000 });
      if (end === 'never let go') assert.ok(Date.now() - pressed >= 4500, 'kept until the 5 s cap, counted from the press');
      // The library never answers here, so the player can't open either way: what shows a click is a kept press.
      assert.deepEqual(await b.evaluate((sel) => ({ kept: document.querySelector('#title-dialog')._press ?? null,
        busy: document.querySelector(sel)?.getAttribute('aria-busy') ?? null }), PRIMARY), { kept: null, busy: null },
        'no press kept: the press never clicked');
      assert.equal(await b.evaluate(() => window.playerOpens), 0, 'nothing played');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}
