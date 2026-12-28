'use strict';
// Day 49 (#203, bugfinder; docs/PLAY-NOW.md "#203: words above the controls"): whenever the player's controls show, the
// subtitle words stand fully above the progress bar and off the centre buttons; when the controls hide they go back to
// where they stood. Real Chrome, the real player, measured boxes (no source regex).
// Before: the words rose only for "playing" and "paused". In every other state that shows the controls (loading,
// preparing, and a control with keyboard focus: a closed Subtitles menu leaves its button focused) they stayed down on
// the progress bar and the button row ("Zoom to fill"), and neither could be read.
// Each phone, tablet and desktop size: 1- and 2-line cues, Small/Medium/Large and the Box look, each state that shows the
// controls (with Zoom to fill on too), the words lifted for Up next, the screen lock, and the web player's full screen.
// Also: the lift never rewraps the words (no jump inside a line) and never moves a button (no layout shift).
// And the status pill ("Preparing playback…", shown exactly while someone waits) stays off the lifted words, the centre
// buttons, the controls and the title row (a long title ends before it), on the screen.
// #1062 R1: during a stall (a stopped clock) the wait message stays on the screen with Up next or Skip Intro due: the
// card steps aside, the words come back down, and the pill sits clear of them. Before, the card stayed up and the
// pill hid for as long as the stall lasted.
// D49_STATIC=<another app/static> runs the same cases on another tree (the fail-before run on the base).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d49_subs_above_controls_browser.cjs
const { test, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const SRC = process.env.D49_STATIC || null;
let staticDir = null;
const tree = () => {
  if (!SRC) return undefined;
  if (!staticDir) { staticDir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-d49-')); fs.cpSync(SRC, staticDir, { recursive: true }); }
  return staticDir;
};
after(() => staticDir && fs.rmSync(staticDir, { recursive: true, force: true }));

const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film With A Long Name That Runs Past The Middle Of The Row', year: '2024', description: '', poster: null, backdrop: null, genres: [], cast: [], directors: [], episodes: [], runtime: '112 min' };
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, browser_playable: true, mime: 'video/mp4' };
const OWNED = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const vtt = (words) => `WEBVTT\n\n00:00:00.000 --> 00:00:09.000\n${words}\n`;
const ANSWERS = {
  [`/api/entertainment/title/movie/${FILM.id}`]: FILM, [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
  '/api/media/42/playback-info': { audio: [], language: 'en', subtitle_streams: [{ index: 2, language: 'eng' }, { index: 3, language: 'eng' }], downloading: false },
  '/api/media/42/subtitles': [{ id: 's0', label: 'One line', language: 'eng' }, { id: 's1', label: 'Two lines', language: 'eng' }],
  '/api/media/42/subtitles/s0.vtt': text(vtt('Where were you?'), 'text/vtt'),
  '/api/media/42/subtitles/s1.vtt': text(vtt('Where were you?\nAt the station.'), 'text/vtt'),
  '/api/media/42/hls': () => new Promise(() => {}), // never answers: the stage keeps its classes while the test sets them
  '/api/playback/42': { position: 0, duration: 0 },
};
const TRACKS = [['One line', 'Where', 1], ['Two lines', 'station', 2]];
// Medium is the empty look; the rest as Settings stores them on <html data-sub>.
const LOOKS = ['s', '', 'l', 'l-box'];
// Each state that shows the controls (the controls' own show rule in styles.css), as stage classes; 'focus' = the stage
// idle with keyboard focus left on the Subtitles button (the owner's picture: controls up, Subtitles ringed). Not
// is-error: the error card hides the words (styles.css ".player-stage.is-error :is(... .player-subs)") and dims the controls.
const SHOWN = ['is-active', 'is-paused', 'is-loading', 'is-preparing', 'focus', 'is-active is-fill', 'focus is-fill'];

const subsBtn = () => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles');
const pick = (label) => [...document.querySelectorAll('#player-dialog .player-menu[aria-label="Subtitles"] > *')].find((n) => n.textContent.trim() === label).click();

// The words' box and drawn lines, the progress bar, the controls, the centre buttons and the Up next card.
function measure() {
  const box = (n) => { if (!n || n.hidden) return null; const x = n.getBoundingClientRect(); return x.width && x.height ? { left: x.left, top: x.top, right: x.right, bottom: x.bottom } : null; };
  const q = (s) => document.querySelector(`#player-dialog ${s}`);
  const subs = q('.player-subs');
  const walk = document.createTreeWalker(subs, NodeFilter.SHOW_TEXT);
  const rects = [];
  for (let t; (t = walk.nextNode());) { const range = document.createRange(); range.selectNodeContents(t); rects.push(...[...range.getClientRects()].filter((r) => r.width > 1)); }
  const tops = [...new Set(rects.map((r) => Math.round(r.top - subs.getBoundingClientRect().top)))];
  return { subs: box(subs), lines: tops.length, widths: rects.map((r) => Math.round(r.width)).join(','), at: tops.join(','),
    scrub: box(q('.player-scrub')), controls: box(q('.player-controls')), shown: q('.player-controls').getClientRects().length > 0 && getComputedStyle(q('.player-controls')).opacity === '1',
    centre: [...document.querySelectorAll('#player-dialog .player-center button')].map(box).filter(Boolean),
    upnext: box(q('.player-upnext')), full: !!document.fullscreenElement,
    cards: [q('.player-upnext'), q('.player-skipintro')].filter((n) => n && !n.hidden && getComputedStyle(n).visibility === 'visible').map((n) => n.className),
    note: (() => { const n = document.querySelector('#player-note'), s = getComputedStyle(n); return n.textContent.trim() && s.opacity === '1' && s.visibility === 'visible' ? box(n) : null; })(),
    head: [...document.querySelectorAll('#player-dialog .player-head button, #player-title, #player-sub')].map(box).filter(Boolean), vw: innerWidth };
}
// Wait until no transition or one-shot animation in the player runs (the words glide on bottom, the controls fade, the
// Up next card rises in), then measure: a measure during the card's rise saw the words not yet where they come to rest.
// Looping animations (the loading ring) never end and move no box, so they don't count.
const still = (b) => b.waitFor(() => new Promise((resolve) => {
  const d = document.querySelector('#player-dialog');
  const y = () => JSON.stringify(d.querySelector('.player-subs').getBoundingClientRect());
  const y0 = y();
  const moving = () => d.getAnimations({ subtree: true }).some((a) => a.playState === 'running' && (a instanceof CSSTransition || a.effect?.getComputedTiming().iterations !== Infinity));
  requestAnimationFrame(() => requestAnimationFrame(() => resolve(!moving() && y() === y0)));
}), { what: 'the player at rest', timeout: 4000 });
const overlap = (a, b) => a && b && !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);
const r1 = (x) => x && JSON.stringify(Object.fromEntries(Object.entries(x).map(([k, v]) => [k, Math.round(v)])));

async function setState(b, state, { locked = false, upnext = false, skip = false } = {}) {
  const classes = state.split(' ').filter((c) => c.startsWith('is-'));
  await b.evaluate((cls, lock, up, sk) => {
    const d = document.querySelector('#player-dialog');
    document.activeElement?.blur?.();
    d.querySelector('.player-stage').className = ['player-stage', ...cls].join(' ');
    d.classList.toggle('is-locked', lock);
    d.querySelector('.player-upnext').hidden = !up;
    d.querySelector('.player-skipintro').hidden = !sk;
    return true;
  }, classes, locked, upnext, skip);
  if (state.split(' ').includes('focus')) {
    // A key press first, so the focus that follows is keyboard focus (:focus-visible), as after a menu pick.
    await b.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Shift', code: 'ShiftLeft', windowsVirtualKeyCode: 16 });
    await b.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Shift', code: 'ShiftLeft', windowsVirtualKeyCode: 16 });
    await b.evaluate((f) => (eval(`(${f})`)().focus(), document.querySelector('#player-dialog :focus-visible') !== null), `${subsBtn}`);
  }
  await still(b);
  return b.evaluate((f) => eval(`(${f})`)(), `${measure}`);
}

// Words clear of the progress bar and the centre buttons, the lines drawn as at rest (no rewrap), the buttons unmoved.
// With Up next showing the card takes the centre buttons' place (styles.css ".player-stage:has(.player-upnext:not([hidden]))
// .player-center"): none are drawn then.
function clear(m, rest, what, { upnext = false } = {}) {
  assert.ok(m.shown, `${what}: the controls show`);
  assert.ok(m.subs.bottom <= m.scrub.top + 0.5, `${what}: the words' foot (${Math.round(m.subs.bottom)}) stands above the progress bar (top ${Math.round(m.scrub.top)})`);
  assert.ok(m.subs.bottom <= m.controls.top + 0.5 || m.subs.top >= m.controls.bottom, `${what}: the words stay off the button row (${r1(m.subs)} vs controls ${r1(m.controls)})`);
  for (const c of m.centre) assert.ok(!overlap(m.subs, c), `${what}: the words stay off a centre button (${r1(m.subs)} vs ${r1(c)})`);
  assert.ok(m.subs.top >= 0, `${what}: the words stay on the screen (top ${Math.round(m.subs.top)})`);
  assert.equal(`${m.lines} ${m.widths}`, `${rest.lines} ${rest.widths}`, `${what}: the same lines as at rest (no rewrap when they rise)`);
  assert.equal(r1(m.scrub), r1(rest.scrub), `${what}: the progress bar did not move`);
  assert.deepEqual(m.centre.map(r1), upnext ? [] : rest.centre.map(r1), `${what}: the centre buttons did not move`);
  if (!m.note) return false;
  assert.ok(!overlap(m.note, m.subs), `${what}: the status pill stays off the words (${r1(m.note)} vs ${r1(m.subs)})`);
  for (const c of [...m.centre, m.controls, ...m.head]) assert.ok(!overlap(m.note, c), `${what}: the status pill stays off the buttons and the title (${r1(m.note)} vs ${r1(c)})`);
  assert.ok(m.note.top >= 0 && m.note.left >= 0 && m.note.right <= m.vw, `${what}: the status pill stays on the screen (${r1(m.note)})`);
  return true;
}

const SIZES = [['phone portrait', 390, 844, true], ['phone landscape', 844, 390, true], ['small phone landscape', 568, 320, true], ['big phone landscape', 932, 430, true],
  ['iPad portrait', 820, 1180, true], ['iPad landscape', 1180, 820, true], ['desktop', 1280, 800, false]];
for (const [name, width, height, touch] of SIZES) {
  test(`${name} ${width}x${height}: with the controls showing the words stand above the progress bar and off the centre buttons; hidden, they go back`, { skip }, async () => {
    const b = await launch({ answers: ANSWERS, viewport: { width, height }, mobile: touch && width < 1000, staticDir: tree(), timeout: 30000 });
    try {
      if (touch) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
      // A fresh player for each look: the HLS ask never answers (the stage keeps the classes the test sets), and after
      // 20 s the player stops waiting for it and recovers (app.js ASK_LIMIT_MS), which takes the focus and the cards
      // away from the test. One player for every look ran past that, and the cases after 20 s measured the recovery.
      // Only the first look loads the page. A later b.open would be a hash change in the same page, which fires no
      // load event, and b.open waits for one with no deadline (the first try of this test hung there). So later
      // looks go through the app's router: Home, then the title.
      let started = false;
      const play = async (label, word) => {
        if (!started) {
          await b.open(`#/title/movie/${FILM.id}`);
          started = true;
        } else if (!(await b.evaluate(() => !!document.querySelector('#title-dialog[open]')))) {
          await b.evaluate(() => { location.hash = '#/home'; return true; });
          await b.waitFor(() => !document.querySelector('#view-home')?.hidden && !document.querySelector('#title-dialog[open]'), { what: 'Home' });
          await b.evaluate((id) => { location.hash = `#/title/movie/${id}`; return true; }, FILM.id);
        }
        await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .btn-primary:not(.is-pending)'), { what: 'Play' });
        await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').click());
        await b.waitFor((f) => { const n = eval(`(${f})`)(); return n && !n.hidden; }, { what: 'the Subtitles button' }, `${subsBtn}`);
        await b.evaluate((f) => eval(`(${f})`)().click(), `${subsBtn}`);
        await b.evaluate((f, l) => eval(`(${f})`)(l), `${pick}`, label);
        await b.waitFor((w) => document.querySelector('#player-dialog .player-subs')?.textContent.includes(w), { what: `the ${label} cue` }, word);
      };
      const stop = async () => {
        await b.key('Escape');
        // Closed, and its history entry gone: Esc leaves the player's entry with history.back() (app.js dropOverlay),
        // which lands later. A route change made before it lands is the entry that Back then leaves, so the next look's
        // Home never showed (base, phone portrait: "timed out ... waiting for Home").
        await b.waitFor(() => !document.querySelector('#player-dialog').open && !/[?&]watch=/.test(location.hash), { what: 'the player closed' });
      };
      for (const [label, word, lines] of TRACKS) {
        for (const look of LOOKS) {
          await play(label, word);
          await b.evaluate((l) => { document.documentElement.dataset.sub = l; return true; }, look);
          const tag = `${label}, ${look || 'm'}`;
          const rest = await setState(b, 'idle');
          assert.ok(!rest.shown, `${tag}: the controls hide at rest`);
          assert.equal(rest.lines, lines, `${tag}: the cue draws on ${lines} line(s) at rest`);
          let pill = 0;
          for (const state of SHOWN) {
            pill += clear(await setState(b, state), rest, `${tag}, ${state}`);
            // Hidden again: back where they stood, not left up.
            assert.equal(r1((await setState(b, 'idle')).subs), r1(rest.subs), `${tag}, after ${state}: the words go back to where they stood`);
          }
          assert.ok(pill > 0, `${tag}: the status pill was measured (it shows while the player prepares)`);
          // Moved: lifted further for the Up next card. Above the progress bar and off the centre buttons still; the
          // card itself may cover the words' foot only where the lift ran out of room (#881's one allowance).
          const up = await setState(b, 'is-active', { upnext: true });
          clear(up, rest, `${tag}, Up next`, { upnext: true });
          if (overlap(up.subs, up.upnext)) assert.ok(up.subs.top <= 9, `${tag}, Up next: the card covers the words with room to rise (${r1(up.subs)} vs ${r1(up.upnext)})`);
          // A stall with Up next or Skip Intro due: the wait message shows (the pill, opacity 1), the card steps aside,
          // and the words stand where they do in a stall without a card.
          const load = await setState(b, 'is-loading');
          for (const card of ['upnext', 'skip']) {
            const stall = await setState(b, 'is-loading', { [card]: true });
            assert.ok(stall.note, `${tag}, stall with ${card}: the wait message shows`);
            assert.deepEqual(stall.cards, [], `${tag}, stall with ${card}: the card steps aside`);
            assert.equal(r1(stall.subs), r1(load.subs), `${tag}, stall with ${card}: the words are not lifted`);
            clear(stall, rest, `${tag}, stall with ${card}`, { upnext: card === 'upnext' });
          }
          const down = await setState(b, 'idle', { upnext: true });
          assert.ok(!overlap(down.subs, down.upnext), `${tag}, Up next with the controls hidden: the card stays off the words`);
          // The screen lock hides the controls: the words stay where they stood.
          const lock = await setState(b, 'is-active', { locked: true });
          assert.ok(!lock.shown, `${tag}, locked: the controls hide`);
          assert.equal(r1(lock.subs), r1(rest.subs), `${tag}, locked: the words stay where they stood`);
          await setState(b, 'idle');
          await stop();
        }
      }
      await play(...TRACKS[0]);
      // The web player's own full screen (the whole player, top bar and controls included), from a real click.
      const fb = await b.evaluate(() => {
        const n = document.querySelector('#player-dialog .player-controls button[aria-label="Full screen"]');
        if (!n || n.hidden) return null;
        const r = n.getBoundingClientRect();
        return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
      });
      if (!fb) console.log(`# ${name}: no Full screen button (this browser offers none)`);
      if (fb) {
        await setState(b, 'is-active');
        for (const type of ['mousePressed', 'mouseReleased']) await b.send('Input.dispatchMouseEvent', { type, ...fb, button: 'left', clickCount: 1 });
        await b.waitFor(() => !!document.fullscreenElement, { what: 'full screen' });
        const rest = await setState(b, 'idle');
        for (const state of ['is-active', 'is-loading', 'focus']) {
          const m = await setState(b, state);
          assert.ok(m.full, 'still full screen');
          clear(m, rest, `full screen, ${state}`);
        }
      }
      assert.deepEqual(await b.errors(), [], 'no console error');
    } finally {
      await b.close();
    }
  });
}
