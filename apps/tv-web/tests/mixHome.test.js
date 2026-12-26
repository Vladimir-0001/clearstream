// Exercise the shipped TV document with remote keys, including Chrome's real clipping and font metrics.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { launch, chrome, text } = require('../../../tests/sheet_browser.js');

const skip = !chrome() && 'Chrome unavailable';
const user = 'sbx-member';
const url = 'http://clearstream.test/static/index.html';

async function open(t, count, width = 1920, extra = {}) {
  const people = Array.from({ length: count }, (_, i) => ({
    id: i + 1, name: i || count === 8 ? 'viewer-with-a-long-name-' + i : user, current: count < 8 && i === 0,
  }));
  const b = await launch({
    staticDir: path.join(__dirname, '..', 'www'), viewport: { width, height: width * 9 / 16 },
    answers: {
      '/api/auth/tv/people': { people },
      '/api/playback': [{ media: { id: 1, title: 'North', kind: 'video', rel_path: 'North.mp4' },
        position: 1038, duration: 3350, played_at: 1000, display: { title: 'North', subtitle: 'S1 · E1 · 12345678901234567890123', backdrop: '/static/img/wordmark.svg' } }],
      '/api/entertainment/watchlist': [
        { id: 'tt1234567', title: 'The long way around the world and back again', kind: 'movie',
          tint: 'be4242-ffffff-000000-123456', poster: '/static/img/wordmark.svg' },
        { id: 'tt1234568', title: 'No artwork', kind: 'movie' },
      ],
      ...extra,
    },
  });
  t.after(async () => { try { assert.deepEqual(await b.errors(), []); } finally { await b.close(); } });
  await b.send('Page.navigate', { url });
  await b.waitFor(() => document.querySelector('.whos.active .person.is-focus'));
  return b;
}

test('Choose a viewer, resume, then browse a long title, poster only and no artwork', { skip }, async (t) => {
  const b = await open(t, 3);
  assert.ok(await b.evaluate(() => document.querySelector('.person.is-focus .avatar').offsetWidth >= 260));
  await b.waitFor(() => [...document.fonts].some(f => /^"?Inter"?$/.test(f.family) && f.status === 'loaded'));
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('.hero-bg.show') && document.querySelector('.resume-point').textContent);
  assert.equal(await b.evaluate(() => document.querySelector('.resume-point').textContent), 'Resume at 17:18');
  assert.ok(await b.evaluate(() => {
    const row = document.querySelector('.home .card.is-focus .timed');
    const [episode, remaining] = row.children;
    return episode.scrollWidth > episode.clientWidth && getComputedStyle(episode).textOverflow === 'ellipsis' &&
      remaining.textContent === ' · 39 min left' && remaining.scrollWidth === remaining.clientWidth &&
      row.offsetHeight < 30 && row.scrollWidth <= row.clientWidth;
  }));
  // The player is a sibling screen, so its menu keeps its existing focus colour.
  assert.equal(await b.evaluate(() => getComputedStyle(document.querySelector('.screen.player'))
    .getPropertyValue('--text').trim()), '#f4f4f7');
  await b.key('ArrowDown');
  await b.waitFor(() => document.querySelector('.hero-bg.show .portrait'));
  await b.evaluate(async () => { await document.fonts.ready; });
  assert.deepEqual(await b.evaluate(() => {
    const title = document.querySelector('.hero-title');
    const info = document.querySelector('.hero-info');
    const focus = document.querySelector('.home .card.is-focus');
    return [document.querySelector('.resume-point').textContent, getComputedStyle(document.querySelector('.hero-shade')).color,
      /^"?Inter"?,/.test(getComputedStyle(title).fontFamily), title.scrollHeight <= title.clientHeight + 1,
      info.getBoundingClientRect().bottom < document.querySelector('.rows-viewport').getBoundingClientRect().top,
      getComputedStyle(focus).boxShadow.includes('12px')];
  }), ['', 'rgb(190, 66, 66)', true, true, true, true]);
  await assertRing(b, '.home .card.is-focus');
  await b.key('ArrowRight');
  await b.waitFor(() => document.querySelector('.hero-title').textContent === 'No artwork');
  assert.deepEqual(await b.evaluate(() => [document.querySelector('.hero-bg img') === null,
    document.querySelector('.hero-shade').style.color]), [true, '']);
});

test('Eight linked profiles plus separate login and Add stay inside the screen at 720p', { skip }, async (t) => {
  const b = await open(t, 8, 1280);
  await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
  await b.key('ArrowRight');
  await b.waitFor(() => document.querySelector('.person.add.is-focus'));
  assert.ok(await b.evaluate(() => {
    const tiles = Array.from(document.querySelectorAll('.person .avatar'), el => el.getBoundingClientRect());
    return tiles.length === 10 && tiles[0].left >= 64 && tiles[9].right <= 1216 &&
      tiles.every((r, i) => !i || r.left - tiles[i - 1].right >= 16) &&
      getComputedStyle(document.querySelector('.person.add')).transform === 'none';
  }));
});

// Read Chrome's actual composited screenshot, including outline pixels outside the element.
async function pixels(b, selector, ring) {
  const clip = await b.evaluate((sel, edge) => {
    const r = document.querySelector(sel).getBoundingClientRect();
    return edge ? { x: Math.round(r.left) - 14, y: Math.round(r.top + r.height / 2), width: 14, height: 1 }
      : { x: Math.floor(r.left), y: Math.floor(r.top), width: Math.floor(r.width), height: Math.floor(r.height) };
  }, selector, ring);
  const { data } = await b.send('Page.captureScreenshot', { format: 'png', clip: { ...clip, scale: 1 } });
  return b.evaluate(async (png, edge) => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + png;
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width = img.width;
    canvas.height = img.height;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(img, 0, 0);
    const rgba = ctx.getImageData(0, 0, img.width, img.height).data;
    let bright = 0;
    for (let i = 0; i < rgba.length; i += 4) if (Math.min(rgba[i], rgba[i + 1], rgba[i + 2]) > 205) bright++;
    return edge ? [rgba[5 * 4], rgba[11 * 4]] : bright;
  }, data, ring);
}
async function assertRing(b, selector) {
  await b.waitFor(() => !document.getAnimations().some(a => a.playState === 'running' && a.effect.getTiming().iterations !== Infinity));
  const [outer, inner] = await pixels(b, selector, true);
  assert.ok(outer >= 240 && inner <= 35, 'white outer and dark inner ring at 9 and 3 px: ' + [outer, inner]);
}

test('Cold TV with no font-display paints the picker at 300 ms and adopts the face only on Home', { skip }, async (t) => {
  const www = path.join(__dirname, '..', 'www');
  let release;
  const held = new Promise(resolve => { release = resolve; });
  t.after(() => release());
  const b = await open(t, 2, 1920, {
    '/static/css/tv.css': text(fs.readFileSync(path.join(www, 'css/tv.css'), 'utf8').replace('font-display: swap;', ''), 'text/css'),
    '/static/fonts/InterLatin.woff2': async () => {
      await held;
      return text(fs.readFileSync(path.join(www, 'fonts/InterLatin.woff2')), 'font/woff2');
    },
  });
  await b.waitFor(() => [...document.fonts].some(f => /^"?Inter"?$/.test(f.family) && f.status === 'loading'));
  await new Promise(resolve => setTimeout(resolve, 300));
  const bright = await pixels(b, '.whos-wrap h1', false);
  assert.ok(bright > 2000, 'visible heading pixels while the face is held: ' + bright);
  await assertRing(b, '.person.is-focus .avatar');
  release();
  await b.waitFor(() => [...document.fonts].some(f => /^"?Inter"?$/.test(f.family) && f.status === 'loaded'));
  assert.equal(await b.evaluate(() => getComputedStyle(document.querySelector('.whos-wrap h1')).fontFamily), 'sans-serif');
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('.home.active .resume-point')?.textContent);
  assert.match(await b.evaluate(() => getComputedStyle(document.querySelector('.hero-title')).fontFamily), /^"?Inter"?,/);
  assert.ok(await pixels(b, '.hero-title', false) > 1000);
});

test('Back after a My List refresh restores the same film even when another shares its name', { skip }, async (t) => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  t.after(release);
  const movies = Array.from({ length: 12 }, (_, i) => ({
    id: 'tt30000' + String(i).padStart(2, '0'), title: [1, 9].includes(i) ? 'North' : 'Picture ' + i,
    kind: 'movie', year: String(2000 + i),
  }));
  // Bug 161: a card that shows the same thing keeps its node, so the refresh gives this film a poster: its card is
  // really drawn again, and the focus must find it, not the other film of the same name.
  let refreshed = false;
  const after = movies.map((m, i) => (i === 1 ? { ...m, poster: '/static/img/wordmark.svg' } : m));
  const b = await open(t, 2, 1920, {
    '/api/entertainment/watchlist': () => (refreshed ? after : movies),
    ['/api/entertainment/title/movie/' + movies[1].id]: async () => { await pending; return movies[1]; },
  });
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('.home.active .card.is-focus'));
  await b.key('ArrowDown');
  await b.key('ArrowRight');
  const selected = () => document.querySelector('.home.active .card.is-focus')?._entry.title?.id;
  assert.equal(await b.evaluate(selected), movies[1].id);
  await b.evaluate(() => { window.oldCard = document.querySelector('.home .card.is-focus'); });
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('.title.active .pending'));
  refreshed = true;
  await b.key('Escape');
  await b.waitFor(() => !window.oldCard.isConnected && document.querySelector('.home.active .card.is-focus'));
  assert.equal(await b.evaluate(selected), movies[1].id);
  release();
  await b.waitFor(() => !document.querySelector('.title .pending'));
  assert.equal(await b.evaluate(selected), movies[1].id);
});

function hold(t) {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  t.after(release);
  return { pending, release };
}

const film = (id, name, matched = false, ids = [id]) => ({
  name, kind: 'movie', key: 'movie:' + (matched ? 'tt50000' + id : id),
  title: matched ? { id: 'tt50000' + id, kind: 'movie', title: name } : null,
  files: ids.map(n => ({ media: { id: n, kind: 'video', title: name, rel_path: name + n + '.mp4' } })),
});
const library = (...items) => ({ items, total: items.length, page: 1, page_size: 100 });
const selectedKey = () => document.querySelector('.home.active .card.is-focus')?._entry.lib?.key;

for (const multiple of [false, true]) {
  test('Back keeps media 25 when the catalog matches during refresh' + (multiple ? ' beyond the first file' : ''), { skip }, async t => {
    const second = hold(t);
    const other = film(24, 'Other');
    const before = film(25, 'North', false, multiple ? [26, 25] : [25]);
    const after = film(25, 'North', true, multiple ? [27, 25] : [25]);
    let reads = 0;
    const b = await open(t, 2, 1920, {
      '/api/playback': [], '/api/entertainment/watchlist': [],
      '/api/library': async () => {
        if (++reads === 1) return library(other, before);
        await second.pending;
        return library(other, after);
      },
    });
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('[data-row="new"] .card.is-focus'));
    await b.key('ArrowRight');
    assert.equal(await b.evaluate(selectedKey), before.key);
    await b.evaluate(() => { window.oldCard = document.querySelector('.home .card.is-focus'); });
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('.title.active .btn.primary:not(.pending)'));
    await b.key('Escape');
    // Bug 161: back on Home the unchanged card is the same node, not drawn again (no blink); the match redraws it below.
    await b.waitFor(() => document.querySelector('.home.active .card.is-focus') === window.oldCard);
    assert.equal(await b.evaluate(selectedKey), before.key);
    second.release();
    await b.waitFor(() => [...document.querySelectorAll('[data-row="new"] .card')].some(c => c._entry.lib.key === 'movie:tt5000025'));
    assert.equal(await b.evaluate(selectedKey), after.key);
    assert.equal(reads, 2);
  });
}

test('Back cancels Play queued while local details were pending', { skip }, async t => {
  const details = hold(t);
  const north = film(25, 'North', true);
  const b = await open(t, 2, 1920, {
    '/api/playback': [], '/api/entertainment/watchlist': [], '/api/library': library(north),
    '/api/entertainment/title/movie/tt5000025': async () => { await details.pending; return north.title; },
  });
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('[data-row="new"] .card.is-focus'));
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('.title.active .pending.is-focus'));
  await b.key('Enter');
  await b.key('Escape');
  await b.waitFor(() => document.querySelector('.home.active .card.is-focus'));
  details.release();
  await b.waitFor(() => !document.querySelector('.title .pending'));
  assert.equal(await b.evaluate(selectedKey), north.key);
  assert.equal(await b.evaluate(() => !!document.querySelector('.player.active')), false);
});

test('Back restores My List when late recommendations replaced the rail behind details', { skip }, async t => {
  const recs = hold(t);
  const north = film(25, 'North', true).title;
  const b = await open(t, 2, 1920, {
    '/api/playback': [], '/api/entertainment/watchlist': [film(24, 'Other', true).title, north],
    '/api/entertainment/recommendations': async () => { await recs.pending; return { for_you: [north] }; },
    '/api/entertainment/title/movie/tt5000025': north,
  });
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('[data-row="mylist"] .card.is-focus'));
  await b.key('ArrowRight');
  await b.evaluate(() => { window.oldCard = document.querySelector('.home .card.is-focus'); });
  await b.key('Enter');
  await b.waitFor(() => document.querySelector('.title.active .t-head'));
  recs.release();
  await b.waitFor(() => document.querySelector('[data-row="foryou"] .card') && document.querySelector('.title.active .is-focus'));
  // Bug 161: the late row joins Home behind details; My List shows the same films, so its cards keep their nodes.
  assert.equal(await b.evaluate(() => window.oldCard.isConnected), true);
  await b.key('Escape');
  await b.waitFor(() => document.querySelector('.home.active .is-focus'));
  assert.equal(await b.evaluate(() => document.querySelector('[data-row="mylist"] .is-focus')?._entry.title.id), north.id);
});
