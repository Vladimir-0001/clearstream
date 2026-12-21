'use strict';
// Real Chrome and real player controls. A locally painted canvas supplies a live stream with no external media.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');
const skip = !chrome() && 'no Chrome or Chromium';
const shots = process.env.CS_EP_SHOTS;
const episodes = ['Arrival', 'The crossing', 'Beyond the ridge', 'Home', 'The river'].map((title, i) => ({
  title, season: i === 4 ? 2 : 1, episode: i === 4 ? 1 : i + 1, status: ['ready', 'ready', 'missing', 'upcoming', 'ready'][i],
  media_ids: [[11], [12], [], [], [15]][i], released: i === 3 ? '2099-01-01' : '2025-01-01',
}));
const show = { kind: 'series', id: 'tt0000002', title: 'Northbound', episodes };
const inventory = '/api/library/series/' + show.id + '/episodes';
const source = `(() => {
  const d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get: d.get, set(v) {
    if (!String(v).includes('/stream')) return d.set.call(this, v);
    const c = document.createElement('canvas'), ctx = c.getContext('2d');
    c.width = 640; c.height = 360;
    const gradient = ctx.createLinearGradient(0, 0, 100, 360);
    gradient.addColorStop(0, '#194261'); gradient.addColorStop(.63, '#eba477'); gradient.addColorStop(1, '#152637');
    this.srcObject = c.captureStream(12);
    const frame = () => {
      ctx.fillStyle = gradient; ctx.fillRect(0, 0, 640, 360);
      ctx.fillStyle = '#ffd895'; ctx.beginPath(); ctx.arc(460, 196, 27, 0, 7); ctx.fill();
      for (let i = 0; i < 4; i++) {
        ctx.fillStyle = ['#775564','#554859','#29394a','#102634'][i];
        for (let x = 0; x < 640; x++) ctx.fillRect(x, 202 + i*31 + 25*Math.sin(x/70+i) + 8*Math.sin(x/19+i), 1, 360);
      }
      if (this.isConnected && this.srcObject) requestAnimationFrame(frame);
    };
    frame();
  } });
})();`;
async function player(width, height, film = false, extra = {}) {
  const mobile = width < 1000;
  const answers = { ["/api/entertainment/availability/series/" + show.id]: { local: [], downloads: [], episodes }, [inventory]: { title: show, episodes }, ['/api/entertainment/title/series/' + show.id]: show };
  for (const id of [11, 12, 15]) {
    const ep = episodes[id - 11];
    answers['/api/media/' + id] = { id, title: show.title, kind: 'video', mime: 'video/mp4', rel_path: 'show.mp4' };
    answers['/api/media/' + id + '/display'] = film ? { kind: 'movie', title: 'Film' } :
      { kind: 'series', title_id: show.id, title: show.title, season: ep.season, episode: ep.episode, subtitle: 'S1 E1 · Arrival' };
    answers['/api/media/' + id + '/playback-info'] = { mode: 'direct', duration: 1300, audio: [], convertible: false };
    answers['/api/media/' + id + '/subtitles'] = [{ id: 'sub', language: 'eng', title: 'English' }];
    answers['/api/playback/' + id] = () => ({ position: 0, duration: 0, server_time: Date.now() / 1000 });
  }
  const b = await launch({ viewport: { width, height }, mobile, answers: { ...answers, ...extra } });
  try {
    if (mobile) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source });
    await b.open('#/watch/11');
    await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
    await b.click('.player-center .player-big');
    await b.waitFor(() => document.querySelector('.player-stage video')?.currentTime > .2);
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 24, y: 120 });
    return b;
  } catch (e) { await b.close(); throw e; }
}
async function shot(b, name) {
  if (!shots) return;
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(shots, name + '.png'), Buffer.from(data, 'base64'));
}
const geometry = () => [...document.querySelectorAll('.player-head button,.player-center button,.player-buttons button,.player-scrub button')]
  .filter(x => x.offsetWidth).map(x => [x.getAttribute('aria-label') || x.textContent.trim(),
    ...['x','y','width','height'].map(k => Math.round(x.getBoundingClientRect()[k]))]);
// Compare the same loaded, playing frame with and without Episodes. Include fractional
// pixels, the real heading and the scrubber, not just the rounded button tap targets.
const playerLayout = async () => {
  await document.fonts.ready;
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  const control = document.querySelector('.player-head [aria-haspopup="dialog"]');
  const title = document.querySelector('#player-title');
  const existing = [...document.querySelectorAll('.player-head button,.player-heading,#player-title,.player-center button,.player-buttons button,.player-scrub button,.player-seek')]
    .filter(el => el !== control && el.offsetWidth);
  const measure = () => existing.map(el => el.getBoundingClientRect().toJSON());
  const actual = measure();
  const clipped = title.scrollWidth > title.clientWidth;
  const icon = !!control.querySelector('svg') && !control.textContent.trim();
  const label = control.getAttribute('aria-label');
  const gap = control.getBoundingClientRect().left - title.getBoundingClientRect().right;
  const lock = document.querySelector('.player-lock'), heading = title.parentElement;
  const rect = el => el.getBoundingClientRect().toJSON();
  const range = document.createRange();
  range.selectNodeContents(title);
  const current = { lock: rect(lock), episodes: rect(control), heading: rect(heading), textWidth: range.getBoundingClientRect().width };
  // Restore the pre-Episodes flex layout for the reference measurement. Merely hiding the
  // new control misses regressions caused by making the old lock non-shrinkable.
  const lockStyle = lock.style.cssText, headingStyle = heading.style.cssText;
  control.hidden = true;
  lock.style.cssText = 'flex:0 1 auto; margin-left:auto';
  heading.style.marginRight = '0';
  const base = measure(), baseWidth = rect(title).width;
  lock.style.cssText = lockStyle;
  heading.style.cssText = headingStyle;
  control.hidden = false;
  return { base, actual, clipped, icon, label, gap, baseWidth, ...current };
};
for (const [width, height] of [[320,568], [375,812], [390,844], [768,1024], [844,390], [1440,900]]) {
  test('Episodes at ' + width, { skip }, async () => {
    const b = await player(width, height);
    try {
      const layout = await b.evaluate(playerLayout);
      assert.deepEqual(layout.actual, layout.base, 'all controls and the heading keep their original rectangles');
      assert.equal(layout.clipped, false, 'Northbound fits without ellipsis');
      assert.equal(layout.label, 'Episodes');
      assert.ok(layout.gap >= 7, 'Episodes clears the title');
      const boxes = await b.evaluate(geometry);
      if (width === 320) {
        assert.ok(layout.icon, 'use the compact icon on the narrow phone');
        assert.deepEqual(boxes.find(([name]) => name === 'Episodes').slice(3), [44, 44]);
      }
      if (shots) fs.writeFileSync(path.join(shots, width + '.json'), JSON.stringify(boxes));
      await shot(b, width + '-controls');
      const button = '.player-head [aria-haspopup="dialog"]';
      assert.equal(b.requests.some(r => r.path === inventory), false);
      if (width < 1000) {
        for (const [name, x, y, w, h] of boxes) {
          assert.ok(w >= 44 && h >= 44, name);
          for (const [other, a, b, c, d] of boxes) {
            if (other !== name) assert.ok(x+w < a || a+c < x || y+h < b || b+d < y, name + ' clears ' + other);
          }
        }
      }
      const before = await b.evaluate(() => {
        window.firstVideo = document.querySelector('.player-stage video');
        return window.firstVideo.currentTime;
      });
      if (width === 1440) {
        await b.evaluate(sel => document.querySelector(sel).focus(), button);
        await b.key('Enter');
      } else {
        const [, x, y, w, h] = boxes.find(([name]) => name === 'Episodes');
        await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: x + w/2, y: y + h/2 }] });
        await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      }
      await b.waitFor(() => document.activeElement.matches('dialog[open] .player-menu-item[aria-current]'));
      await b.waitFor(t => document.querySelector('.player-stage video').currentTime > t + .4, {}, before);
      await shot(b, width + '-episodes');
      const words = await b.evaluate(() => document.querySelector('#player-dialog dialog').innerText);
      for (const label of ['Season 1', 'Now playing', 'Ready', 'Get & play', 'Not aired yet']) assert.ok(words.includes(label), words);
      await b.key('ArrowUp');
      await b.key('Enter');
      await b.key('ArrowDown');
      await b.key('Enter');
      assert.ok(await b.evaluate(() => document.querySelector('#player-dialog dialog').innerText.includes('S2 E1')));
      if (width === 390) {
        await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: 5, y: 200 }] });
        await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      } else await b.key('Escape');
      await b.waitFor(sel => document.activeElement.matches(sel), {}, button);
      assert.equal(await b.evaluate(() => document.querySelector('.player-stage video').paused), false);
      await b.key('Enter');
      await b.waitFor(() => document.activeElement.matches('.player-menu-item[aria-current]'));
      await b.key('ArrowDown');
      await b.key('Enter');
      await b.waitFor(() => {
        const next = document.querySelector('.player-stage video');
        return location.hash.includes('12') && next && next !== window.firstVideo && !next.paused && next.currentTime > .35;
      }, { what: 'E2 has its own video and its clock has advanced' });
      await b.click('.player-back');
      await b.waitFor(() => !document.querySelector('dialog[open]'));
      assert.equal(await b.evaluate(() => document.querySelectorAll('#toasts').length), 1);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('A title that fits beside the original lock still fits with a long subtitle at 320 px', { skip }, async () => {
  const title = 'W'.repeat(11) + 'iii', subtitle = 'S1 E1 · ' + 'A'.repeat(44);
  const b = await player(320, 568, false, {
    '/api/media/11/display': { kind: 'series', title_id: show.id, season: 1, episode: 1, title, subtitle },
  });
  try {
    await b.waitFor(t => document.querySelector('#player-title').textContent === t, {}, title);
    const layout = await b.evaluate(playerLayout);
    assert.ok(layout.textWidth <= layout.baseWidth, 'the title fits on the pre-Episodes layout');
    assert.ok(layout.heading.width >= layout.baseWidth, 'the heading keeps at least its old width');
    assert.equal(layout.clipped, false);
    for (const rect of [layout.lock, layout.episodes]) {
      assert.deepEqual([rect.width, rect.height], [44, 44]);
      assert.ok(rect.top >= layout.heading.bottom + 7, 'the target clears both lines of text');
    }
    assert.ok(layout.episodes.right + 8 <= layout.lock.left, 'the two targets have separate hit areas');
    await shot(b, '320-long-subtitle');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('Windowed Episodes clears changing Windows caption buttons and reclaims fullscreen space', { skip }, async () => {
  const { PAGE_CSS, HEIGHT } = require('../apps/desktop/src/lib/titlebar.js');
  const b = await player(1440, 900);
  try {
    await b.evaluate(css => {
      const style = document.createElement('style');
      style.textContent = css;
      document.head.prepend(style);
    }, PAGE_CSS);
    const measure = width => b.evaluate(async w => {
      document.documentElement.style.setProperty('--cs-caption-w', w + 'px');
      await document.fonts.ready;
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      return document.querySelector('.player-head [aria-haspopup="dialog"]').getBoundingClientRect().toJSON();
    }, width);
    const plain = await measure(0);
    for (const w of [138, 184, 138]) {
      const button = await measure(w);
      assert.ok(button.right <= 1440 - w || button.top >= HEIGHT, 'Episodes clears the caption rectangle ' + w + ' × ' + HEIGHT);
    }
    await shot(b, '1440-windowed');
    await b.click('.player-controls [aria-label="Full screen"]');
    await b.waitFor(() => document.fullscreenElement === document.querySelector('.player-frame'));
    assert.equal((await measure(138)).right, plain.right, 'fullscreen ignores stale overlay geometry');
    await b.evaluate(() => document.exitFullscreen());
    await b.waitFor(() => !document.fullscreenElement);
    assert.ok((await measure(138)).right <= 1440 - 138, 'windowed again');
    assert.equal((await measure(0)).right, plain.right, 'no space reserved after the overlay goes away');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('Choosing the playing unmatched episode range closes Episodes without a new video', { skip }, async () => {
  const files = [[1, 2], [3]].map((episodes, i) => ({
    season: 1, episodes, media: { id: 11 + i, rel_path: 'Northbound/' + ['S01E01-E02.mp4', 'S01E03.mp4'][i] },
  }));
  const b = await player(390, 844, false, {
    '/api/media/11/display': { kind: 'series', title: show.title, season: 1, episode: 2, subtitle: 'S1 E1–2' },
    '/api/library': { items: [{ kind: 'series', name: show.title, title: null, files }], total: 1 },
  });
  try {
    const button = '.player-head [aria-haspopup="dialog"]';
    await b.waitFor(sel => document.querySelector(sel)?.offsetWidth > 0, {}, button);
    const time = await b.evaluate(() => {
      window.firstVideo = document.querySelector('.player-stage video');
      return window.firstVideo.currentTime;
    });
    await b.click(button);
    await b.waitFor(() => document.activeElement.matches('.player-menu-item[aria-current]'));
    const labels = await b.evaluate(() => [...document.querySelectorAll('#player-dialog dialog button')]
      .map(row => [row.textContent, row.getAttribute('aria-current')]));
    assert.deepEqual(labels, [['S1 E1–2Now playing', 'true'], ['S1 E3Ready', null]]);
    await b.key('Enter');
    await b.waitFor(sel => document.activeElement.matches(sel), {}, button);
    await b.waitFor(t => window.firstVideo.currentTime > t + .4, {}, time);
    assert.ok(await b.evaluate(() => window.firstVideo === document.querySelector('.player-stage video') && !window.firstVideo.paused));
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('Films leave the player header unchanged', { skip }, async () => {
  const b = await player(390, 844, true);
  try {
    assert.ok(!(await b.evaluate(geometry)).some(([name]) => name === 'Episodes'));
    assert.ok(!b.requests.some(r => r.path === inventory));
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('Get & play uses the existing first-title confirmation, with unaired rows disabled', { skip }, async () => {
  const b = await player(1440, 900);
  try {
    await b.click('.player-head [aria-haspopup="dialog"]');
    await b.waitFor(() => document.activeElement.matches('.player-menu-item[aria-current]'));
    assert.match(await b.evaluate(() => document.querySelector('#player-dialog dialog button:disabled').textContent), /Not aired yet/);
    await b.key('ArrowDown');
    await b.key('ArrowDown');
    await b.key('Enter');
    await b.waitFor(() => [...document.querySelectorAll('dialog[open] h2')].some(el => el.textContent === 'Before your first new title'));
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
