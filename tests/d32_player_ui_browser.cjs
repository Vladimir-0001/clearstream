'use strict';
// Day 32 (user team P2-3, P2-4) in a real browser (headless Chrome at phone sizes with touch; tests/sheet_browser.js).
// The player's controls on a portrait phone, and the Fit / Fill choice across a reload. The film is a 2 s black WebM.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_player_ui_browser.cjs. Skipped without Chrome or Chromium.
// A1  Portrait phone: the Options popover opens clear of the time and the scrubber (it sat on top of both).
// A2  Sound's visible label and its accessible name are the same words, and both say Unmute while muted.
// F1  Sideways on a phone, Fill survives a reload (localStorage clearstream.player.fill); so does Fit.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 5844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
const WEBM = 'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAKIEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHGTbuMU6uEElTDZ1OsggEQTbuMU6uEHFO7a1OsggJy7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmoCrXsYMPQkBNgIRMYXZmV0GETGF2ZkSJiECfQAAAAAAAFlSua8WuAQAAAAAAADzXgQFzxYgAAAAAAAAAAZyBACK1nIN1bmSGhVZfVlA4g4EBI+ODhAvrwgDgAQAAAAAAAAmwgSC6gRKagQISVMNn33NzAQAAAAAAAFVjwItjxYgAAAAAAAAAAWfIAQAAAAAAABhFo4dFTkNPREVSRIeLTGF2YyBsaWJ2cHhnyKJFo4hEVVJBVElPTkSHlDAwOjAwOjAyLjAwMDAwMDAwMAAAH0O2dUD454EAo6SBAACAMAIAnQEqIAASAABHCIWFiIWEiAICAAeQ88nA/v+rUICjlYEAyACxAQABEBAAGAAYWC/0AAhwAKOVgQGQALEBAAEQEAAYABhYL/QACHAAo5WBAlgAsQEAARAQABgAGFgv9AAIcACjlYEDIACxAQABEBAAGAAYWC/0AAhwAKOVgQPoALEBAAEQEAAYABhYL/QACHAAo5WBBLAAsQEAARAQABgAGFgv9AAIcACjlYEFeACxAQABEBAUYABhYL/QACHAAKOVgQZAALEBAAEQEAAYABhYL/QACHAAo5WBBwgAsQEAARAQABgAGFgv9AAIcAAcU7trkbuPs4EAt4r3gQHxggF08IED';
const streamScript = webm => `(() => {
  const url = 'data:video/webm;base64,${webm}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
})();`;

async function phone(viewport, { touch = true, scenario, webm = WEBM, answers = {} } = {}) {
  const info = ['seek in flight', 'fast clock'].includes(scenario) ? { ...INFO, audio: [...INFO.audio, { codec: 'aac', language: 'fr' }] } : INFO;
  const b = await launch({ viewport, mobile: touch, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': info,
    // 'fast clock': the place answers without the server's clock, so the device's clock is unverified. (Not a 503: a
    // failed ask is an unknown place since #827, docs/PHONE-REOPEN.md "Unknown place", and the player says so.)
    '/api/playback/42': scenario === 'fast clock' ? { position: 0, duration: 0 } : () => ({ position: 0, duration: 0, server_time: Date.now() / 1000 }), ...answers } });
  try {
    if (touch) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: streamScript(webm) });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata' });
    await b.evaluate(() => localStorage.removeItem('clearstream.player.fill'));
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

// (each runs in the page as its own source, so none calls another)
const fillShown = () => {
  const x = [...document.querySelectorAll('.player-controls .icon-btn')].find((y) => /^(Fill screen|Fit to screen)$/.test(y.getAttribute('aria-label') ?? ''));
  return !!x && !x.hidden && x.getBoundingClientRect().width > 0;
};
const fillBtn = () => {
  const r = [...document.querySelectorAll('.player-controls .icon-btn')].find((y) => /^(Fill screen|Fit to screen)$/.test(y.getAttribute('aria-label') ?? '')).getBoundingClientRect();
  return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
};
const isFilled = () => document.querySelector('.player-stage').classList.contains('is-fill');
const tap = async (b, { x, y }) => {
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  await wait(50);
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await wait(400);
};
const reload = async (b) => {
  await b.send('Page.reload', {});
  await wait(300);
  await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata after the reload' });
};

test('A1. portrait phone: the Options popover sits clear of the time and the scrubber', { skip }, async () => {
  const b = await phone({ width: 390, height: 844 });
  try {
    await b.evaluate(() => document.querySelector('.player-controls [aria-haspopup="menu"]').click());
    await wait(300);
    const r = await b.evaluate(() => {
      const box = (s) => document.querySelector(s).getBoundingClientRect().toJSON();
      const menu = [...document.querySelectorAll('.player-menu')].find((m) => !m.hidden);
      return { menu: menu && menu.getBoundingClientRect().toJSON(), scrub: box('.player-scrub'), time: box('.player-time'), seek: box('.player-seek') };
    });
    assert.ok(r.menu, 'the popover opened');
    for (const part of ['scrub', 'time', 'seek'])
      assert.ok(r.menu.bottom <= r[part].top + 1, `popover bottom ${r.menu.bottom} is above the ${part} (top ${r[part].top})`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('A2. Sound: the visible label and the accessible name are the same words, and both follow muting', { skip }, async () => {
  const b = await phone({ width: 390, height: 844 });
  try {
    const names = () => b.evaluate(() => {
      const x = document.querySelector('.player-sound .icon-btn');
      return { name: x.getAttribute('aria-label'), shown: getComputedStyle(x, '::after').content.replace(/^"|"$/g, '') };
    });
    const before = await names();
    assert.equal(before.name, before.shown, 'label in name');
    assert.equal(before.name, 'Mute');
    await b.evaluate(() => document.querySelector('.player-sound .icon-btn').click());
    await wait(300);
    const after = await names();
    assert.deepEqual(after, { name: 'Unmute', shown: 'Unmute' });
  } finally {
    await b.close();
  }
});

test('F1. sideways on a phone, the Fit / Fill choice is still there after a reload', { skip }, async () => {
  const b = await phone({ width: 844, height: 390 });
  try {
    await b.waitFor(fillShown, { what: 'the Fill button', timeout: 3000 });
    await tap(b, await b.evaluate(fillBtn));
    assert.equal(await b.evaluate(isFilled), true, 'filled');
    await reload(b);
    await b.waitFor(fillShown, { what: 'the Fill button after the reload', timeout: 3000 });
    assert.equal(await b.evaluate(isFilled), true, 'Fill is still on after a reload');
    await tap(b, await b.evaluate(fillBtn));
    assert.equal(await b.evaluate(isFilled), false, 'fitted');
    await reload(b);
    await b.waitFor(fillShown, { what: 'the Fill button after the second reload', timeout: 3000 });
    assert.equal(await b.evaluate(isFilled), false, 'Fit is still on after a reload');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

const exitSaveTests = require('./exit_save_browser.js');
exitSaveTests({ screen: 'phone', open: scenario => phone({ width: 390, height: 844 }, { scenario }), skip });
exitSaveTests({ screen: 'desktop', open: scenario => phone({ width: 1440, height: 900 }, { touch: false, scenario }), skip });

for (const [width, height] of [[390, 844], [844, 390], [1440, 900]]) {
  test('Player at ' + width + ': legible transport and Up next clear of the seek target', { skip }, async () => {
    const b = await phone({ width, height }, { touch: width < 1000 });
    try {
      await b.evaluate(() => document.querySelector('.player-stage video').pause());
      const settled = () => !document.getAnimations().some(a => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity);
      await b.waitFor(settled);
      const buttons = await b.evaluate(() => [...document.querySelectorAll('.player-center button')].map(el => {
        const r = el.getBoundingClientRect(), style = getComputedStyle(el);
        return { face: style.backgroundColor, ink: style.color, width: r.width,
          hit: el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)) };
      }));
      await b.evaluate(() => {
        const card = document.querySelector('.player-upnext');
        card.querySelector('.upnext-title').textContent = 'S1 E2 · The next stop';
        card.hidden = false;
      });
      await b.waitFor(settled);
      const r = await b.evaluate(() => {
        const q = s => document.querySelector(s);
        const card = q('.player-upnext').getBoundingClientRect();
        const seek = q('.player-seek'), bar = seek.getBoundingClientRect();
        return { top: card.top, bottom: card.bottom, height: card.height,
          scrub: q('.player-scrub').getBoundingClientRect().top,
          hit: document.elementFromPoint(bar.x + bar.width * .95, bar.y + bar.height / 2) === seek };
      });
      assert.ok(r.height > 0 && r.top >= 0 && r.bottom <= r.scrub && r.hit, JSON.stringify(r));
      assert.equal(buttons.length, 3);
      assert.ok(buttons.every(x => x.hit && x.width >= 44), JSON.stringify(buttons));
      assert.equal(buttons[1].face, 'rgb(255, 249, 239)');
      assert.equal(buttons[1].ink, 'rgb(22, 21, 24)');
      for (const side of [buttons[0], buttons[2]]) assert.equal(side.face, 'rgba(9, 10, 13, 0.64)');
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

// Same data URL transport, with real keyframes at 0, 9, …, 162, 171 s so the player can seek to credits.
// ffmpeg -f lavfi -i color=black:s=32x32:r=1/9 -t 180 -an -c:v libvpx -threads 1 -g 1 -bitexact episode.webm
const EPISODE = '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';
const episodeInfo = { ...INFO, duration: 180 };
const tracks = [{ id: 'en', language: 'en', label: 'English' }, { id: 'fr', language: 'fr', label: 'French' }];
const episodes = {
  '/api/media/42/playback-info': episodeInfo,
  '/api/media/42/display': { title: 'Fixture', kind: 'series', season: 1, episode: 1, subtitle: 'S1 E1',
    next: { media_id: 43, season: 1, episode: 2, title: 'Fixture', episode_title: 'Next' } },
  '/api/media/42/credits': { start: 160, duration: 180 },
  '/api/media/42/subtitles': tracks,
  ...Object.fromEntries(tracks.map(t => ['/api/media/42/subtitles/' + t.id + '.vtt',
    text('WEBVTT\n\n00:02:40.000 --> 00:02:59.000\n' + t.label + '\n\n', 'text/vtt')])),
  '/api/library': { items: [] },
  '/api/media/43': { ...MEDIA, id: 43, title: 'Fixture.S01E02.mkv' },
  '/api/media/43/playback-info': episodeInfo,
  '/api/media/43/display': { title: 'Fixture', kind: 'series', season: 1, episode: 2, subtitle: 'S1 E2' },
  '/api/media/43/subtitles': [],
  '/api/playback/43': { position: 0, duration: 180 },
};

// Use the initial menu scroll position. Scrolling the row into view would mask the collision.
async function tapCentre(b, selector, index = 0) {
  const point = await b.evaluate((sel, i) => {
    const el = document.querySelectorAll(sel)[i], r = el.getBoundingClientRect();
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    return { x, y, hit: el.contains(document.elementFromPoint(x, y)), label: el.textContent.trim() };
  }, selector, index);
  assert.ok(point.hit, selector + ' ' + JSON.stringify(point));
  await tap(b, point);
  return point.label;
}

const cardVisible = () => {
  const card = document.querySelector('.player-upnext');
  return !document.querySelector('.player-menu:not([hidden])') && !card.hidden && !card.querySelector('.upnext-go').hidden
    && getComputedStyle(card).visibility === 'visible' && getComputedStyle(card).opacity === '1'
    && getComputedStyle(card).pointerEvents !== 'none';
};
// The controls resize after metadata. Wait for ResizeObserver and two tappable frames
// at the same centre so the scrubber cannot intercept the initial Play gesture.
async function playReady() {
  const sample = async () => {
    await new Promise(requestAnimationFrame);
    const controls = document.querySelector('.player-controls'), play = document.querySelector('.player-big');
    if (!controls || !play) return;
    if (getComputedStyle(controls).getPropertyValue('--player-controls-h').trim() !== controls.offsetHeight + 'px') return;
    const r = play.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
    if (play.contains(document.elementFromPoint(x, y))) return { x, y };
  };
  const first = await sample(), second = await sample();
  return !!first && first.x === second?.x && first.y === second?.y;
}

async function assertMenuClear(b, name) {
  // Wait only for the menu and its surroundings to settle. A visible card must fail
  // with the actual painted state, even if its pointer events are already disabled.
  await b.waitFor(label => {
    const menu = document.querySelector('.player-menu:not([hidden])');
    if (menu?.getAttribute('aria-label') !== label || !menu.getClientRects().length) return false;
    const card = document.querySelector('.player-upnext');
    const animations = [...menu.getAnimations({ subtree: true }), ...card.getAnimations()];
    return !animations.some(a =>
      (a.pending || a.playState === 'running') && a.effect?.getTiming().iterations !== Infinity);
  }, { what: name + ' open and settled' }, name);
  const card = await b.evaluate(() => {
    const el = document.querySelector('.player-upnext');
    const { visibility, opacity, pointerEvents } = getComputedStyle(el);
    return { ready: !el.hidden && !el.querySelector('.upnext-go').hidden, visibility, opacity, pointerEvents };
  });
  assert.deepEqual(card, { ready: true, visibility: 'hidden', opacity: '0', pointerEvents: 'none' }, name + ' should suppress Up next');
}

async function pauseAtCredits(b) {
  await b.waitFor(() => !!document.querySelector('button[aria-label="Subtitles: Off"]:not([hidden])')
    && document.querySelector('.player-stage video').currentTime > 0, { what: 'playing with two tracks' });
  await b.evaluate(() => {
    const video = document.querySelector('.player-stage video');
    video.pause();
    video.currentTime = 162;
  });
  await b.waitFor(cardVisible);
}

async function openSpeed(b) {
  await tapCentre(b, '.player-options .player-action:last-child');
  await assertMenuClear(b, 'Options');
  await tapCentre(b, '.player-advanced [aria-label^="Playback speed"]');
  await assertMenuClear(b, 'Playback speed');
}

for (const [width, height, row, action] of [[390, 844, 2, 'stay'], [320, 568, 2, 'go'], [844, 390, 2, 'stay'], [568, 320, 1, 'go']]) {
  test('Up next yields to Subtitles and Options at ' + width + '×' + height, { skip }, async () => {
    const b = await phone({ width, height }, { webm: EPISODE, answers: episodes });
    try {
      await b.waitFor(playReady, { what: 'stable Play above measured controls' });
      await tapCentre(b, '.player-big');
      await pauseAtCredits(b);
      await tapCentre(b, 'button[aria-label="Subtitles: Off"]');
      await assertMenuClear(b, 'Subtitles');
      const label = await tapCentre(b, '[aria-label="Subtitles"] [role="menuitemradio"]', row);
      assert.ok(tracks.some(t => t.label === label));
      await b.waitFor(cardVisible);
      await b.waitFor(lang => document.querySelector('.player-action.is-on')?.getAttribute('aria-label') === 'Subtitles: ' + lang,
        { what: 'selected subtitle language' }, label);

      await openSpeed(b);
      // Pick a visible rate without scrolling the shorter landscape menu.
      const rate = height < 500 ? 0.75 : 1.25;
      const speed = await tapCentre(b, '[aria-label="Playback speed"] [role="menuitemradio"]', height < 500 ? 1 : 3);
      assert.equal(speed, rate + 'x');
      await b.waitFor(cardVisible);
      assert.equal(await b.evaluate(() => document.querySelector('.player-stage video').playbackRate), rate);

      await openSpeed(b);
      await b.key('Escape');
      await assertMenuClear(b, 'Options');
      await b.key('Escape');
      await b.waitFor(cardVisible);
      await tapCentre(b, '.upnext-' + action);
      if (action === 'stay') {
        assert.ok(await b.evaluate(() => document.querySelector('.player-upnext').hidden
          && document.querySelector('.player-stage video').currentTime === 162));
      } else {
        await b.waitFor(() => document.querySelector('#player-sub').textContent.includes('E2')
          && document.querySelector('.player-stage video').currentTime > 0
          && document.querySelector('.player-stage video').currentTime < 162, { what: 'next episode playing' });
      }
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('Shift+Tab from Subtitles skips both Up next actions until the menu closes', { skip }, async () => {
  const b = await phone({ width: 1440, height: 900 }, { touch: false, webm: EPISODE, answers: episodes });
  try {
    await b.click('.player-big');
    await pauseAtCredits(b);
    await b.evaluate(() => document.querySelector('button[aria-label="Subtitles: Off"]').focus());
    await b.key('Enter');
    await assertMenuClear(b, 'Subtitles');
    const onOff = () => document.activeElement.matches('[aria-label="Subtitles"] [role="menuitemradio"]')
      && document.activeElement.textContent.trim() === 'Off';
    assert.ok(await b.evaluate(onOff));
    await b.key('Tab', { shift: true });
    assert.ok(await b.evaluate(() => document.activeElement.matches('.player-back')
      && getComputedStyle(document.activeElement).visibility === 'visible'), 'Shift+Tab should reach Back');
    await b.key('Tab');
    assert.ok(await b.evaluate(onOff), 'Tab from Back should skip both hidden actions');
    await b.key('Escape');
    await b.waitFor(cardVisible);
    await b.evaluate(() => document.querySelector('.player-back').focus());
    for (const action of ['.upnext-stay', '.upnext-go']) {
      await b.key('Tab');
      assert.ok(await b.evaluate(sel => document.activeElement.matches(sel), action), action + ' should be reachable again');
    }
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// 12-23 (docs/EPISODES.md "12-23: no Up next over the story"): with no credits found the card covered the last 20 s
// (or from the server's guess) of a cartoon whose credits roll over colour. #103 (no Up next card on a show without
// credits marks): since then nothing said what came next, so the card now shows for the last 10 s only (never at the
// guess, never earlier), and the real end plays the next episode.
test('#103 no credits found: Up next only in the last 10 s, and the real end plays the next episode', { skip }, async () => {
  const b = await phone({ width: 1440, height: 900 }, { touch: false, webm: EPISODE,
    answers: { ...episodes, '/api/media/42/credits': { start: null, duration: 180, guess: 102 } } });
  try {
    await b.click('.player-big');
    await b.waitFor(() => document.querySelector('.player-stage video').currentTime > 0, { what: 'playing' });
    await b.evaluate(() => {
      const card = document.querySelector('.player-upnext');
      window.cardShown = [];
      window.cardSaid = [];
      new MutationObserver(() => {
        if (card.hidden) return;
        window.cardShown.push(document.querySelector('.player-stage video').currentTime);
        window.cardSaid.push(document.querySelector('.player-upnext-said')?.textContent);
      })
        .observe(card, { attributes: true, attributeFilter: ['hidden'] });
      document.querySelector('.player-stage video').currentTime = 162; // the last 18 s
    });
    await b.waitFor(() => document.querySelector('#player-sub').textContent.includes('E2'), { what: 'the next episode at the real end', timeout: 40000 });
    const shown = await b.evaluate(() => window.cardShown);
    assert.ok(shown.length > 0, 'before (c2112332): no card at all before the next episode started');
    assert.ok(shown.every(t => t >= 170), 'the card came over the story before the last 10 s: ' + JSON.stringify(shown));
    // The desk's #103 review: a screen reader hears the card once it shows (a status line outside the hidden card).
    assert.match(String((await b.evaluate(() => window.cardSaid))[0]), /^Up next/, 'before: nothing said the card came');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// #103: the last 10 s card sits where the words do on a phone (it spans the width there). The words step up above it,
// with the controls shown and hidden, on small iPhones both ways round. (Skip Intro only shows inside the intro.)
const wordsClear = () => {
  const card = document.querySelector('.player-upnext'), words = [...document.querySelectorAll('.player-subs span')];
  const c = card.getBoundingClientRect(), stage = document.querySelector('.player-stage').getBoundingClientRect();
  const rects = words.map(w => w.getBoundingClientRect()).filter(r => r.height > 0);
  return { card: !card.hidden && c.height > 0, words: words.map(w => w.textContent).join('|'),
    clear: rects.length > 0 && rects.every(r => r.bottom <= c.top || r.top >= c.bottom || r.right <= c.left || r.left >= c.right),
    inside: rects.every(r => r.top >= stage.top && r.bottom <= stage.bottom),
    rects: rects.map(r => [r.top, r.bottom, r.left, r.right].map(Math.round)), at: [c.top, c.bottom, c.left, c.right].map(Math.round) };
};
for (const [width, height] of [[375, 667], [667, 375], [320, 568]]) {
  test('#103 the last 10 s card leaves the subtitles readable at ' + width + '×' + height, { skip }, async () => {
    const b = await phone({ width, height }, { webm: EPISODE,
      answers: { ...episodes, '/api/media/42/credits': { start: null, duration: 180, guess: 102 } } });
    try {
      await b.waitFor(playReady, { what: 'stable Play above measured controls' });
      await tapCentre(b, '.player-big');
      await b.waitFor(() => !!document.querySelector('button[aria-label="Subtitles: Off"]:not([hidden])')
        && document.querySelector('.player-stage video').currentTime > 0, { what: 'playing with two tracks' });
      await b.evaluate(() => { const v = document.querySelector('.player-stage video'); v.pause(); v.currentTime = 171; });
      await b.waitFor(cardVisible);
      await tapCentre(b, 'button[aria-label="Subtitles: Off"]');
      await tapCentre(b, '[aria-label="Subtitles"] [role="menuitemradio"]', 1);
      await b.waitFor(() => document.querySelector('.player-subs span')?.textContent === 'English' && !document.querySelector('.player-menu:not([hidden])'),
        { what: 'English words on screen' });
      await wait(400);
      const shownControls = await b.evaluate(wordsClear);
      assert.ok(shownControls.card && shownControls.clear && shownControls.inside, 'controls shown: ' + JSON.stringify(shownControls));
      // A tap on the picture puts the controls away; the card drops to the bottom, the words must still clear it.
      const spot = await b.evaluate(() => { const r = document.querySelector('.player-stage video').getBoundingClientRect();
        return { x: r.x + r.width * 0.2, y: r.y + r.height * 0.3 }; });
      await tap(b, spot);
      await b.waitFor(() => document.querySelector('.player-stage').matches('.is-dismissed'), { what: 'controls put away' });
      await wait(400);
      const hidden = await b.evaluate(wordsClear);
      assert.ok(hidden.card && hidden.clear && hidden.inside, 'controls hidden: ' + JSON.stringify(hidden));
      // And back: a second tap shows them again, the card rises, the words follow.
      await tap(b, spot);
      await wait(400);
      const back = await b.evaluate(wordsClear);
      assert.ok(back.card && back.clear && back.inside, 'controls back: ' + JSON.stringify(back));
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}
